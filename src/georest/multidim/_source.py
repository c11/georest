"""ArraySource: gridded variables from Zarr, NetCDF, HDF5 or xarray, read in
place, as a georest source.

A variable is a band; one step of the other dimensions (a time, a level)
is one source, and ``open_multidim`` makes a ``Collection`` of the steps.
Reads take only the cells they need, through xarray's lazy indexing, so a
Zarr store reads only the chunks under a view. Zoomed out, a GeoZarr
store's coarser levels are used when it has them; otherwise a read is held
to ``MAX_READ_CHUNKS`` chunks by taking every so many cells, and the result
says it was read coarsely (a tile's ``X-Georest-Note`` header, a
statistic's "note" column).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json
import math
import sys

import numpy as np
import pandas as pd
import rasterio.warp
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.transform import Affine, from_bounds
from rasterio.warp import transform, transform_bounds, transform_geom

from ..cog._source import (
    TILE_SIZE,
    _bbox,
    _geometry_mask,
    _pixel_areas,
    _plain,
    _reaches,
    _tile_lonlat,
    finish_render,
    tile_png,
)
from ..sources import Source, SourceInfo, Window, geometry_of
from ..sources._viz import colorize, plan_for

#: Web Mercator's half width, in meters
_HALF = 20037508.342789244
#: dimension names read as x and y
_X_NAMES = ("x", "lon", "longitude", "long", "easting", "rlon", "xc", "nav_lon")
_Y_NAMES = ("y", "lat", "latitude", "northing", "rlat", "yc", "nav_lat")
_X_STANDARD = ("projection_x_coordinate", "longitude", "grid_longitude")
_Y_STANDARD = ("projection_y_coordinate", "latitude", "grid_latitude")
#: class colors for CF flag_values without flag_colors
_FALLBACK = ["#1b9e77", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#e6ab02", "#a6761d", "#666666",
             "#1f78b4", "#b2df8a", "#fb9a99", "#cab2d6"]


#: the most values (steps x variables x cells) one read of several steps
#: takes; more steps are read in groups of that size
STEPS_READ_CELLS = 16_000_000


def _budget() -> int:
    return sys.modules["georest.multidim"].MAX_READ_CHUNKS


def _max_pixels() -> int:
    from ..cog import MAX_READ_PIXELS
    return MAX_READ_PIXELS


# ---- where the grid is ----

def _axis_dims(var):
    """(y dimension, x dimension) of a variable."""
    xdim = ydim = None
    for d in var.dims:
        coord = var.coords.get(d)
        attrs = coord.attrs if coord is not None else {}
        name = str(d).lower()
        if xdim is None and (name in _X_NAMES or attrs.get("axis") == "X"
                             or attrs.get("standard_name") in _X_STANDARD):
            xdim = d
        elif ydim is None and (name in _Y_NAMES or attrs.get("axis") == "Y"
                               or attrs.get("standard_name") in _Y_STANDARD):
            ydim = d
    if xdim is None or ydim is None:
        return None
    return ydim, xdim


def _crs_value(key, v):
    if key in ("proj:epsg",) or (isinstance(v, (int, np.integer)) and not isinstance(v, bool)):
        return CRS.from_epsg(int(v))
    if key == "proj:projjson" or isinstance(v, dict):
        return CRS.from_user_input(json.dumps(v) if isinstance(v, dict) else v)
    return CRS.from_user_input(str(v))


def _crs_of(ds, var, given, ydim, xdim, name):
    """The variable's coordinate system: given, its CF grid mapping, a
    GeoZarr or STAC proj: attribute, or degrees for lat/lon dimensions."""
    if given is not None:
        return CRS.from_user_input(given)
    candidates = []
    gm = var.encoding.get("grid_mapping") or var.attrs.get("grid_mapping")
    if gm:
        gm = str(gm).split()[0].rstrip(":")
        if gm in ds.variables:
            candidates.append(ds[gm].attrs)
    candidates += [var.attrs, ds.attrs]
    candidates += [v.attrs for v in ds.variables.values()
                   if any(k in v.attrs for k in ("crs_wkt", "spatial_ref", "grid_mapping_name"))]
    for attrs in candidates:
        for key in ("proj:code", "proj:epsg", "proj:wkt2", "proj:projjson", "crs_wkt", "spatial_ref", "crs"):
            v = attrs.get(key)
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            try:
                return _crs_value(key, v)
            except Exception:  # noqa: BLE001 - not a CRS: try the next attribute
                continue
        if "grid_mapping_name" in attrs:
            try:
                from pyproj import CRS as ProjCRS
                return CRS.from_wkt(ProjCRS.from_cf(dict(attrs)).to_wkt())
            except Exception:  # noqa: BLE001
                continue
    xu = str(ds[xdim].attrs.get("units", "")).lower() if xdim in ds.variables else ""
    if str(xdim).lower() in ("lon", "longitude", "long", "nav_lon") or str(ydim).lower() in (
            "lat", "latitude", "nav_lat") or xu.startswith("degree"):
        return CRS.from_epsg(4326)
    raise ValueError(f"{name} does not say its coordinate system (no CF grid_mapping, crs_wkt or proj:code "
                     f"attribute, and its dimensions are {ydim} and {xdim}, not lat and lon). Give it: "
                     "open_multidim(..., crs='EPSG:5070'), or viz={'crs': ...} on the map.")


def _regular(values, dim, name) -> float:
    """The cell size along a sorted coordinate; ValueError when the cells
    are not all one size."""
    d = np.diff(values)
    if not len(d):
        raise ValueError(f"{name} has one cell along {dim}, so its cell size is unknown; georest draws grids of "
                         "two or more cells along each axis.")
    step = float(np.median(d))
    if step <= 0 or not np.allclose(d, step, rtol=1e-3, atol=abs(step) * 1e-3):
        raise ValueError(f"{name} is not on a regular grid along {dim} (its cells are not all one size); georest "
                         "draws regular grids. Put it on one first, for example with xarray's "
                         "interp onto evenly spaced coordinates.")
    return step


def _chunk_sizes(var, ydim, xdim):
    """(rows, cols) per chunk as stored; the whole axis when unchunked."""
    enc = var.encoding
    pref = enc.get("preferred_chunks") or {}
    sizes = dict(zip(var.dims, enc.get("chunks") or enc.get("chunksizes") or [None] * var.ndim))
    out = []
    for d in (ydim, xdim):
        c = pref.get(d) or sizes.get(d)
        out.append(int(c) if c else int(var.sizes[d]))
    return tuple(out)


class _Grid:
    """Variables of one dataset on one regular grid: where each cell is, how
    the cells are stored, and reading some of them."""

    def __init__(self, ds, variables, crs=None, name="the data"):
        self.ds = ds
        self.variables = list(variables)
        first = ds[self.variables[0]]
        dims = _axis_dims(first)
        if dims is None:
            raise ValueError(f"{name}: cannot tell which dimensions of {self.variables[0]} are x and y (its "
                             f"dimensions are {', '.join(map(str, first.dims))}). Name them x and y (or lon and "
                             "lat), or give their coordinates an axis attribute of X and Y.")
        self.ydim, self.xdim = dims
        for d in dims:
            if d not in ds.coords or ds[d].ndim != 1:
                raise ValueError(f"{name}: {d} has no one-dimensional coordinate, so its cells cannot be placed. "
                                 "georest draws grids with x and y coordinates (curvilinear grids need regridding "
                                 "first).")
        self.crs = _crs_of(ds, first, crs, self.ydim, self.xdim, name)
        xv = np.asarray(ds[self.xdim].values, dtype=float)
        yv = np.asarray(ds[self.ydim].values, dtype=float)
        if self.crs.is_geographic and xv.max() > 180:
            xv = np.where(xv > 180, xv - 360, xv)  # 0 to 360 longitudes, west of Greenwich negative
        self.xorder = np.argsort(xv, kind="stable")
        self.yorder = np.argsort(-yv, kind="stable")  # north first
        xs, ys = xv[self.xorder], yv[self.yorder]
        self.dx = _regular(xs, self.xdim, name)
        self.dy = _regular(-ys, self.ydim, name)
        self.left = float(xs[0] - self.dx / 2)
        self.top = float(ys[0] + self.dy / 2)
        self.nx, self.ny = len(xs), len(ys)
        self.right = self.left + self.nx * self.dx
        self.bottom = self.top - self.ny * self.dy
        self.cy, self.cx = _chunk_sizes(first, self.ydim, self.xdim)

    def chunks(self, rows, cols) -> int:
        """How many stored chunks cells (rows x cols, grid positions) touch."""
        ry = np.unique(self.yorder[rows] // self.cy)
        cx = np.unique(self.xorder[cols] // self.cx)
        return len(ry) * len(cx)

    def cells(self, rows, cols, variables, step) -> np.ndarray:
        """Values (variables, rows, cols) at grid positions, float with NaN for
        no data, read in as few requests as the positions allow."""
        ysrc, xsrc = self.yorder[rows], self.xorder[cols]
        yi, yu = _indexer(ysrc)
        xi, xu = _indexer(xsrc)
        ry, rx = np.searchsorted(yu, ysrc), np.searchsorted(xu, xsrc)
        out = np.full((len(variables), len(rows), len(cols)), np.nan)
        for k, v in enumerate(variables):
            da = self.ds[v]
            if step:
                da = da.isel({d: i for d, i in step.items() if d in da.dims})
            a = da.isel({self.ydim: yi, self.xdim: xi}).transpose(self.ydim, self.xdim).values
            out[k] = np.asarray(a, dtype=float)[np.ix_(ry, rx)]
        return out

    def cells_steps(self, rows, cols, variables, steps) -> np.ndarray:
        """Values (steps, variables, rows, cols) at grid positions for several
        steps, as ``cells`` gives each. Steps that differ along one dimension
        (the times of a series) are read in one request per variable, so a
        chunk holding several of them is read once, not once per step."""
        same_dims = all(set(s) == set(steps[0]) for s in steps)
        vary = [d for d in steps[0] if len({s[d] for s in steps}) > 1] if same_dims else []
        if len(steps) == 1 or len(vary) != 1:
            return np.stack([self.cells(rows, cols, variables, s) for s in steps])
        d = vary[0]
        fixed = {k: i for k, i in steps[0].items() if k != d}
        pos = np.array([s[d] for s in steps])
        ti, tu = _indexer(pos)
        rt = np.searchsorted(tu, pos)
        ysrc, xsrc = self.yorder[rows], self.xorder[cols]
        yi, yu = _indexer(ysrc)
        xi, xu = _indexer(xsrc)
        ry, rx = np.searchsorted(yu, ysrc), np.searchsorted(xu, xsrc)
        out = np.full((len(steps), len(variables), len(rows), len(cols)), np.nan)
        for k, v in enumerate(variables):
            da = self.ds[v]
            if d not in da.dims:
                out[:, k] = [self.cells(rows, cols, [v], s)[0] for s in steps]
                continue
            da = da.isel({dim: i for dim, i in fixed.items() if dim in da.dims})
            a = da.isel({d: ti, self.ydim: yi, self.xdim: xi}).transpose(d, self.ydim, self.xdim).values
            out[:, k] = np.asarray(a, dtype=float)[np.ix_(rt, ry, rx)]
        return out


def _indexer(positions):
    """A slice (or the sorted positions) covering positions, and the sorted
    unique positions it reads."""
    u = np.unique(positions)
    if len(u) == 1:
        return slice(int(u[0]), int(u[0]) + 1), u
    d = np.diff(u)
    if np.all(d == d[0]):
        return slice(int(u[0]), int(u[-1]) + 1, int(d[0])), u
    return u, u


def _positions(start, stop, stride):
    """Every stride-th position from start to stop, from the middle of each
    run of stride cells."""
    first = min(start + stride // 2, stop - 1)
    return np.arange(first, stop, stride)


def _class_info(var):
    """{value: (name, color)} from CF flag_values and flag_meanings."""
    values = var.attrs.get("flag_values")
    meanings = var.attrs.get("flag_meanings")
    if values is None or not meanings:
        return {}
    values = np.atleast_1d(values)
    names = str(meanings).split()
    if len(names) != len(values):
        return {}
    colors = var.attrs.get("flag_colors")
    colors = str(colors).split() if colors else []
    out = {}
    for i, (v, n) in enumerate(zip(values, names)):
        c = colors[i] if i < len(colors) else _FALLBACK[i % len(_FALLBACK)]
        out[_plain(v)] = (n.replace("_", " "), c if c.startswith("#") else "#" + c)
    return out


def _mercator_bounds(z, x, y):
    size = 2 * _HALF / 2 ** z
    left, top = -_HALF + x * size, _HALF - y * size
    return left, top - size, left + size, top


class ArraySource(Source):
    """Gridded variables at one step of a dataset's other dimensions, read in
    place: each variable is a band.

    ``data`` is an xarray Dataset or DataArray; ``variable`` names the
    variables to use (all those on the first one's grid by default);
    ``select`` picks one step of every dimension beyond x and y
    (``{"time": "2024-07-01"}``, by coordinate value or by position); ``crs``
    gives the coordinate system when the data does not say it. Stores and
    files open with ``georest.multidim.open_multidim``, which also makes a
    Collection of the steps.

        >>> src = ArraySource(ds, "temperature", select={"time": 0})
    """

    def __init__(self, data, variable=None, *, crs=None, select=None):
        from ._open import _as_dataset, _pick_variables, _step_of
        ds = _as_dataset(data)
        variables = _pick_variables(ds, variable, "the data")
        grid = _Grid(ds, variables, crs=crs)
        step, rest = _step_of(ds, ds[variables[0]], grid, select or {})
        if rest:
            d = rest[0]
            raise ValueError(f"{variables[0]} has {ds.sizes[d]} steps along {d}: pick one with select={{{d!r}: "
                             f"...}}, or open it with georest.multidim.open_multidim for a Collection of them.")
        self._setup([grid], step, "xarray data")

    #: set for a store opened from a URL (open_multidim)
    reads_remote = False

    @classmethod
    def _of(cls, grids, step, name):
        self = cls.__new__(cls)
        self._setup(grids, step, name)
        return self

    def _setup(self, grids, step, name):
        self.grids = sorted(grids, key=lambda g: g.dx)  # finest first
        self.step = dict(step or {})
        self.name = name
        self._info = None

    def __repr__(self):
        where = ", ".join(f"{d}={i}" for d, i in self.step.items())
        return f"ArraySource({self.name!r}, {self.grids[0].variables}{', ' + where if where else ''})"

    @property
    def grid(self) -> _Grid:
        return self.grids[0]

    def describe(self) -> SourceInfo:
        if self._info is None:
            g = self.grid
            var = g.ds[g.variables[0]]
            b = transform_bounds(g.crs, "EPSG:4326", g.left, g.bottom, g.right, g.top, densify_pts=21)
            if g.crs.is_geographic:
                b = (max(b[0], -180.0), max(b[1], -90.0), min(b[2], 180.0), min(b[3], 90.0))
            classes = {v: c for v in g.variables if (c := _class_info(g.ds[v]))}
            # values are read as floats with NaN where there is no data
            nodata = var.encoding.get("_FillValue", var.attrs.get("_FillValue"))
            nodata = None if nodata is None else float(np.asarray(nodata).ravel()[0])
            self._info = SourceInfo(
                bands=tuple(str(v) for v in g.variables), dtype=str(var.dtype),
                nodata=None if nodata is None or math.isnan(nodata) else nodata, classes=classes,
                bounds_4326=tuple(float(v) for v in b), crs=g.crs.to_string(), resolution=float(g.dx),
                kind="raster", resolution_m=self._resolution_m(g))
        return self._info

    @staticmethod
    def _resolution_m(g) -> float:
        if g.crs.is_geographic:
            lat = (g.bottom + g.top) / 2
            return g.dx * 111320.0 * max(math.cos(math.radians(lat)), 0.01)
        unit = g.crs.linear_units_factor[1] if g.crs.linear_units_factor else 1.0
        return g.dx * unit

    def _variables(self, bands):
        have = self.grid.variables
        if bands is None:
            return list(have)
        names = [str(v) for v in have]
        missing = [b for b in bands if b not in names]
        if missing:
            raise KeyError(f"No band {', '.join(missing)}; the bands are {', '.join(names)}.")
        return [have[names.index(b)] for b in bands]

    # ---- what a read takes ----
    def _plan(self, bounds, crs, width, height):
        """(grid, rows, cols, stride, needed stride) to draw ``bounds`` (in
        ``crs``) at width x height, or None when the grid does not reach it."""
        g0 = self.grid
        dst = CRS.from_user_input(crs)
        sb = tuple(bounds) if dst == g0.crs else transform_bounds(dst, g0.crs, *bounds, densify_pts=21)
        if not all(math.isfinite(v) for v in sb):
            return None
        tx = (sb[2] - sb[0]) / max(int(width), 1)
        target = min(tx, (sb[3] - sb[1]) / max(int(height), 1))
        g = g0
        for cand in self.grids:  # the coarsest level whose cells are no wider than the view's
            if cand.dx <= tx * 1.0001:
                g = cand
        need = max(1, int(target // g.dx))
        return self._window(g, sb, need)

    def _window(self, g, sb, need, max_pixels=None):
        c0 = max(0, math.floor((sb[0] - g.left) / g.dx + 1e-9))
        c1 = min(g.nx, math.ceil((sb[2] - g.left) / g.dx - 1e-9))
        r0 = max(0, math.floor((g.top - sb[3]) / g.dy + 1e-9))
        r1 = min(g.ny, math.ceil((g.top - sb[1]) / g.dy - 1e-9))
        if c0 >= c1 or r0 >= r1:
            return None
        budget = _budget()
        s = need
        while True:
            rows, cols = _positions(r0, r1, s), _positions(c0, c1, s)
            n = g.chunks(rows, cols)
            over = n / budget
            if max_pixels:
                over = max(over, len(rows) * len(cols) / max_pixels)
            if over <= 1 or (len(rows) == 1 and len(cols) == 1):
                return g, (r0, rows), (c0, cols), s, need
            s = max(s + 1, math.ceil(s * math.sqrt(over)))

    def _note(self, g, s, need):
        if s <= need:
            return None
        return (f"Read coarsely: one cell in {s} along each axis, to stay within "
                f"georest.multidim.MAX_READ_CHUNKS ({_budget()}) stored chunks per read. Zoom in, or draw a "
                "smaller area, for every cell; a GeoZarr store with coarser levels (multiscales) avoids this.")

    def _part(self, bounds, crs, width, height, bands, resampling):
        """(values masked where there is no data, note) over ``bounds``; the
        values are None when the grid does not reach it."""
        plan = self._plan(bounds, crs, width, height)
        if plan is None:
            return None, None
        g, (r0, rows), (c0, cols), s, need = plan
        data = g.cells(rows, cols, self._variables(bands), self.step)
        src_t = Affine(g.dx * s, 0, g.left + c0 * g.dx, 0, -g.dy * s, g.top - r0 * g.dy)
        dst_t = from_bounds(*bounds, int(width), int(height))
        out = np.full((data.shape[0], int(height), int(width)), np.nan)
        method = Resampling[resampling] if isinstance(resampling, str) else resampling
        for k in range(data.shape[0]):
            rasterio.warp.reproject(data[k], out[k], src_transform=src_t, src_crs=g.crs, dst_transform=dst_t,
                                    dst_crs=CRS.from_user_input(crs), src_nodata=np.nan, dst_nodata=np.nan,
                                    resampling=method)
        return np.ma.masked_invalid(out), self._note(g, s, need)

    # ---- raw values (what StackSource and MosaicSource combine) ----
    def tile_array(self, z, x, y, bands=None, resampling="nearest"):
        """The values of a 256 px Web Mercator tile, (bands, 256, 256), masked
        where there is no data; None outside the grid."""
        n = 2 ** int(z)
        if not (0 <= int(x) < n and 0 <= int(y) < n):
            return None
        if not _reaches(self.describe().bounds_4326, _tile_lonlat(int(z), int(x), int(y))):
            return None
        return self._part(_mercator_bounds(int(z), int(x), int(y)), "EPSG:3857", TILE_SIZE, TILE_SIZE, bands,
                          resampling)[0]

    def read_part(self, bounds, crs, width, height, bands=None, resampling="nearest"):
        """The values over ``bounds`` (in ``crs``) at ``width`` x ``height``,
        masked where there is no data; None when the grid does not reach it."""
        return self._part(bounds, crs, width, height, bands, resampling)[0]

    def tile_note(self, z, x, y):
        """What a tile's read says about itself: "Read coarsely ..." when the
        chunk budget took fewer cells than the tile shows, else None."""
        plan = self._plan(_mercator_bounds(int(z), int(x), int(y)), "EPSG:3857", TILE_SIZE, TILE_SIZE)
        if plan is None:
            return None
        g, _rows, _cols, s, need = plan
        return self._note(g, s, need)

    # ---- pictures ----
    def tile(self, z, x, y, plan) -> bytes:
        """A 256 px Web Mercator tile as PNG; outside the grid, transparent."""
        return tile_png(self.tile_array(z, x, y, plan.bands, resampling=plan.resampling), plan)

    def render(self, bounds, crs, width, height, viz, *, geometry=None, clip=False, outline=None, scale=None,
               transform=None) -> np.ndarray:
        plan = plan_for(viz, self.describe())
        data = self.read_part(bounds, crs, width, height, plan.bands, resampling=plan.resampling)
        rgba = colorize(data, plan) if data is not None else np.zeros((4, int(height), int(width)), np.uint8)
        return finish_render(rgba, bounds, crs, width, height, geometry, clip, outline)

    # ---- numbers ----
    def read(self, geometry, *, crs=None, bounds=None, shape=None, scale=None) -> Window:
        geom = geometry_of(geometry)
        g = self.grid
        dst = CRS.from_user_input(crs) if crs is not None else g.crs
        note = None
        if bounds is not None and shape is not None:
            rows_n, cols_n = int(shape[0]), int(shape[1])
            b = tuple(bounds)
            data, note = self._part(b, dst, cols_n, rows_n, None, "nearest")
        elif dst != g.crs:
            gb = transform_bounds("EPSG:4326", dst, *_bbox(geom), densify_pts=21)
            fb = transform_bounds(g.crs, dst, g.left, g.bottom, g.right, g.top, densify_pts=21)
            res = max((fb[2] - fb[0]) / g.nx, (fb[3] - fb[1]) / g.ny)
            cols_n = max(1, math.ceil((gb[2] - gb[0]) / res))
            rows_n = max(1, math.ceil((gb[3] - gb[1]) / res))
            k = max(1.0, math.sqrt(rows_n * cols_n / _max_pixels()))
            cols_n, rows_n = max(1, int(cols_n / k)), max(1, int(rows_n / k))
            b = (gb[0], gb[1], gb[0] + cols_n * res * k, gb[1] + rows_n * res * k)
            data, note = self._part(b, dst, cols_n, rows_n, None, "nearest")
        else:
            return self.read_many([self], geom, scale=scale)[0]
        if data is None:
            data = np.ma.masked_all((len(self.grid.variables), rows_n, cols_n))
        inside = ~_geometry_mask([transform_geom("EPSG:4326", dst, geom)], (rows_n, cols_n),
                                 from_bounds(*b, cols_n, rows_n))
        data = np.ma.MaskedArray(np.asarray(data.data), mask=np.ma.getmaskarray(data) | ~inside[None])
        areas = _pixel_areas(b, rows_n, cols_n, dst)
        return Window(data=data, bounds=b, crs=dst.to_string(), pixel_area_m2=areas,
                      scale_m=float(math.sqrt(areas.mean())), note=note)

    @staticmethod
    def _window_pixels_only(g, sb, need):
        """The stride MAX_READ_PIXELS alone asks for over sb."""
        cols = max(1, math.ceil((sb[2] - sb[0]) / g.dx))
        rows = max(1, math.ceil((sb[3] - sb[1]) / g.dy))
        s = need
        while math.ceil(rows / s) * math.ceil(cols / s) > _max_pixels():
            s += 1
        return s

    def sample_points(self, lon, lat) -> pd.DataFrame:
        return self.sample_points_many([self], lon, lat)[0]

    # ---- several steps of one dataset at once ----
    def batch_key(self):
        """Steps of one dataset (the same grids, picked by the same
        dimensions) read together: see ``sample_points_many``."""
        return ("multidim", tuple(id(g) for g in self.grids), tuple(sorted(self.step)))

    @staticmethod
    def _batch(sources):
        """True when the sources are steps of one dataset (one batch_key)."""
        return len({s.batch_key() for s in sources}) == 1

    @classmethod
    def sample_points_many(cls, sources, lon, lat) -> list:
        """``sample_points`` of each source, in order; steps of one dataset
        read each point's chunk once for all of them."""
        if not cls._batch(sources):
            return [s.sample_points(lon, lat) for s in sources]
        lons, lats = np.atleast_1d(lon).astype(float), np.atleast_1d(lat).astype(float)
        first = sources[0]
        g = first.grid
        bands = first.describe().bands
        steps = [s.step for s in sources]
        xs, ys = transform("EPSG:4326", g.crs, lons.tolist(), lats.tolist())
        rows = [[] for _ in sources]
        for i, (x, y) in enumerate(zip(xs, ys)):
            c = math.floor((x - g.left) / g.dx) if math.isfinite(x) else -1
            r = math.floor((g.top - y) / g.dy) if math.isfinite(y) else -1
            inside = 0 <= c < g.nx and 0 <= r < g.ny
            vals = g.cells_steps(np.array([r]), np.array([c]), g.variables, steps)[:, :, 0, 0] if inside else None
            for k in range(len(sources)):
                row = {"point": i}
                if inside:
                    for b, v in zip(bands, vals[k]):
                        row[b] = np.nan if not np.isfinite(v) else _plain(v)
                else:
                    row.update(dict.fromkeys(bands, np.nan))
                rows[k].append(row)
        return [pd.DataFrame(rs, columns=["point", *bands]) for rs in rows]

    @classmethod
    def read_many(cls, sources, geometry, *, scale=None) -> list:
        """``read`` of each source on its own grid, in order; steps of one
        dataset read the cells once for all of them (in groups that keep a
        read under ``STEPS_READ_CELLS`` values)."""
        if not cls._batch(sources):
            return [s.read(geometry, scale=scale) for s in sources]
        geom = geometry_of(geometry)
        first = sources[0]
        g = first.grid
        dst = g.crs
        note = None
        sb = transform_bounds("EPSG:4326", g.crs, *_bbox(geom), densify_pts=21)
        need = 1
        if scale:
            need = max(1, int(float(scale) // first._resolution_m(g)))
        win = first._window(g, sb, need, max_pixels=_max_pixels())
        nvar = len(first.grid.variables)
        if win is None:
            rows_n = cols_n = 1
            b = (sb[0], sb[1], sb[2], sb[3])
            values = [None] * len(sources)
        else:
            g, (r0, rows), (c0, cols), s, _need = win
            # pixels taken to stay under MAX_READ_PIXELS, as a COG read
            # would, are not "coarse"; only the chunk budget's are
            s_pixels = first._window_pixels_only(g, sb, need)
            note = first._note(g, s, max(need, s_pixels))
            variables = first._variables(None)
            per = max(1, STEPS_READ_CELLS // max(1, len(rows) * len(cols) * len(variables)))
            values = []
            for k in range(0, len(sources), per):
                part = g.cells_steps(rows, cols, variables, [src.step for src in sources[k:k + per]])
                values.extend(np.ma.masked_invalid(v) for v in part)
            rows_n, cols_n = len(rows), len(cols)
            left, top = g.left + c0 * g.dx, g.top - r0 * g.dy
            b = (left, top - rows_n * s * g.dy, left + cols_n * s * g.dx, top)
        inside = ~_geometry_mask([transform_geom("EPSG:4326", dst, geom)], (rows_n, cols_n),
                                 from_bounds(*b, cols_n, rows_n))
        areas = _pixel_areas(b, rows_n, cols_n, dst)
        out = []
        for data in values:
            if data is None:
                data = np.ma.masked_all((nvar, rows_n, cols_n))
            data = np.ma.MaskedArray(np.asarray(data.data), mask=np.ma.getmaskarray(data) | ~inside[None])
            out.append(Window(data=data, bounds=b, crs=dst.to_string(), pixel_area_m2=areas,
                              scale_m=float(math.sqrt(areas.mean())), note=note))
        return out

    @classmethod
    def reduce_many(cls, sources, geometry, stat="mean", *, scale=None) -> list:
        """``reduce`` of each source over one area, in order, read as
        ``read_many`` reads."""
        from ..sources._base import _check_stat, summarize
        _check_stat(stat)
        if not cls._batch(sources):
            return [s.reduce(geometry, stat, scale=scale) for s in sources]
        wins = cls.read_many(sources, geometry, scale=scale)
        return [summarize(w, stat, s.describe()) for s, w in zip(sources, wins)]
