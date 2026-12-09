"""COGSource: a Cloud Optimized GeoTIFF, local or remote, as a georest source.

Tiles, renders, points and statistics come from rio-tiler. Each call opens
its own reader, so the threaded view server can serve many tiles at once.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import math
import os
import threading
import time
import warnings

import numpy as np
import pandas as pd
import rasterio
from rasterio.crs import CRS
from rasterio.features import geometry_mask, rasterize
from rasterio.transform import from_bounds, from_origin
from rasterio.warp import transform, transform_bounds, transform_geom
from rio_tiler.errors import NoOverviewWarning, PointOutsideBounds, TileOutsideBounds, ZoomOutsideNativeRangeWarning
from rio_tiler.io import Reader
from rio_tiler.utils import render as _encode

from ..sources import Collection, Source, SourceInfo, Window, geometry_of
from ..sources._viz import colorize, parse_color, plan_for
from ._check import GDAL_DEFAULTS, checked_path, gdal_path, is_remote
from ._write import read_classes

# rio-tiler's note that a COG has no overviews, filtered once for the process
# (warnings.catch_warnings around the reader is not thread-safe, and series
# are read in threads): checked_path has judged every file, and a valid COG
# without overviews (Planetary Computer's MRMS rainfall) is still read. Scoped
# to the category and the module that raises it.
warnings.filterwarnings("ignore", category=NoOverviewWarning, module=r"rio_tiler\.")

#: The most pixels one read (a statistic, a transition) takes; larger areas
#: are read at a coarser scale, and the result says which.
MAX_READ_PIXELS = 4_000_000

#: The WGS84 authalic radius: a sphere with the ellipsoid's surface area.
AUTHALIC_RADIUS_M = 6371007.181

TILE_SIZE = 256

#: a signed link is renewed this many seconds before it expires
RENEW_BEFORE_S = 300
#: the clock signatures are checked against (tests replace it)
_now = time.time


_TINY = []


def warm_gdal_thread():
    """Make this thread's first GDAL open, which costs 30 to 50 ms whatever
    the file, on a 4 x 4 GeoTIFF in memory: the view server's frame threads
    do it as they start, before the map's first Query or chart."""
    from rasterio.io import MemoryFile
    try:
        if not _TINY:
            with MemoryFile() as mf:
                with mf.open(driver="GTiff", width=4, height=4, count=1, dtype="uint8", crs="EPSG:4326",
                             transform=from_origin(0, 4, 1, 1)) as ds:
                    ds.write(np.zeros((1, 4, 4), "uint8"))
                _TINY.append(mf.read())
        with MemoryFile(_TINY[0]) as mf, mf.open() as ds:
            ds.read(1)
    except Exception:  # noqa: BLE001 - a warm-up only: a real read reports any error
        pass


def _transparent_png(size=TILE_SIZE) -> bytes:
    return _encode(np.zeros((3, size, size), np.uint8), mask=np.zeros((size, size), np.uint8), img_format="PNG")


#: A fully transparent 256 px tile: what a request outside a file's extent gets
TRANSPARENT_PNG = _transparent_png()


def encode_png(rgba: np.ndarray) -> bytes:
    """PNG bytes for RGBA uint8 (4, rows, cols)."""
    return _encode(rgba[:3], mask=rgba[3], img_format="PNG")


def tile_png(data, plan) -> bytes:
    """A tile's PNG from its values (None or nothing visible: transparent)."""
    if data is None:
        return TRANSPARENT_PNG
    rgba = colorize(data, plan)
    if not rgba[3].any():
        return TRANSPARENT_PNG
    return encode_png(rgba)


def finish_render(rgba, bounds, crs, width, height, geometry=None, clip=False, outline=None):
    """Clip a rendered image to ``geometry`` and draw its outline."""
    if geometry is None or not (clip or outline):
        return rgba
    t = from_bounds(*bounds, int(width), int(height))
    geom = transform_geom("EPSG:4326", crs, geometry_of(geometry))
    if clip:
        outside = _geometry_mask([geom], (int(height), int(width)), t)
        rgba[:, outside] = 0
    if outline:
        with _RASTERIZE_LOCK:
            edge = rasterize([(_boundary(geom), 1)], out_shape=(int(height), int(width)), transform=t,
                             all_touched=True, fill=0).astype(bool)
        r_, g_, b_ = parse_color(outline)
        rgba[0][edge], rgba[1][edge], rgba[2][edge], rgba[3][edge] = r_, g_, b_, 255
    return rgba


_EQUAL_AREA = ("equal_area", "equal area", "equal-area", "sinusoidal", "mollweide", "equal earth", "equal_earth",
               "eckert_iv", "eckert iv", "goode")
#: corners sampled across a window, at most, to measure ground area in a
#: projection that is not equal-area (Web Mercator, UTM, Lambert conformal)
_AREA_LATTICE = 64


def _equal_area(crs) -> bool:
    wkt = crs.to_wkt().lower()
    return any(k in wkt for k in _EQUAL_AREA)


def _pixel_areas(bounds, rows, cols, crs) -> np.ndarray:
    """Each pixel's ground area in square meters: (rows, 1) for a geographic or
    equal-area CRS, (rows, cols) for any other projection, where a pixel's
    ground area changes across the map (by sec squared of latitude in Web
    Mercator)."""
    left, bottom, right, top = bounds
    crs = CRS.from_user_input(crs)
    if crs.is_geographic:
        lats = np.radians(np.linspace(top, bottom, rows + 1))
        dlon = math.radians((right - left) / cols)
        band = np.abs(np.sin(lats[:-1]) - np.sin(lats[1:]))
        return (AUTHALIC_RADIUS_M ** 2 * dlon * band)[:, None]
    unit = crs.linear_units_factor[1] if crs.linear_units_factor else 1.0
    px = abs((right - left) / cols * unit) * abs((top - bottom) / rows * unit)
    if _equal_area(crs):
        return np.full((rows, 1), px)
    # measure on a lattice of corners: each cell's ground area (on the
    # authalic sphere, locally flat) over its map area gives the scale there
    nr, nc = min(rows, _AREA_LATTICE), min(cols, _AREA_LATTICE)
    xs = np.linspace(left, right, nc + 1)
    ys = np.linspace(top, bottom, nr + 1)
    gx, gy = np.meshgrid(xs, ys)
    lon, lat = transform(crs, "EPSG:4326", gx.ravel().tolist(), gy.ravel().tolist())
    lon = np.radians(np.asarray(lon).reshape(gx.shape))
    lat = np.radians(np.asarray(lat).reshape(gx.shape))
    lat0 = (lat[:-1, :-1] + lat[1:, 1:]) / 2
    X = AUTHALIC_RADIUS_M * lon
    Y = AUTHALIC_RADIUS_M * np.log(np.tan(np.pi / 4 + lat / 2))  # Mercator: conformal, then scale back
    # each lattice cell as a quadrilateral, shoelace in a local Mercator frame
    ax, ay = X[:-1, :-1], Y[:-1, :-1]
    bx, by = X[:-1, 1:], Y[:-1, 1:]
    cx, cy = X[1:, 1:], Y[1:, 1:]
    dx, dy = X[1:, :-1], Y[1:, :-1]
    merc = 0.5 * np.abs((ax * by - bx * ay) + (bx * cy - cx * by) + (cx * dy - dx * cy) + (dx * ay - ax * dy))
    ground = merc * np.cos(lat0) ** 2
    cell_map = abs((right - left) / nc * unit) * abs((top - bottom) / nr * unit)
    scale = ground / cell_map
    ri = np.minimum((np.arange(rows) * nr) // rows, nr - 1)
    ci = np.minimum((np.arange(cols) * nc) // cols, nc - 1)
    return px * scale[np.ix_(ri, ci)]


def _finite(data) -> np.ma.MaskedArray:
    """Mask NaN and infinite values too: float files often mean "no data" by
    NaN without declaring a nodata value."""
    data = np.ma.asarray(data)
    if np.issubdtype(data.dtype, np.floating):
        return np.ma.MaskedArray(data.data, mask=np.ma.getmaskarray(data) | ~np.isfinite(data.data))
    return data


def _resolution_m(ds) -> float:
    """The pixel size in meters (at the file's center for a geographic CRS)."""
    res = abs(float(ds.res[0]))
    if ds.crs.is_geographic:
        lat = (ds.bounds.bottom + ds.bounds.top) / 2
        return res * 111320.0 * max(math.cos(math.radians(lat)), 0.01)
    unit = ds.crs.linear_units_factor[1] if ds.crs.linear_units_factor else 1.0
    return res * unit


def _store_env(src: str) -> dict:
    from ..storage import gdal_env
    if src.startswith(("gs://", "s3://", "az://", "abfs://")):
        return gdal_env(src)
    if src.startswith("/vsigs/"):
        return gdal_env("gs://" + src[len("/vsigs/"):])
    return {}


class COGSource(Source):
    """A COG at ``src``: a local path, ``https://``, ``s3://``, ``gs://`` or a
    GDAL ``/vsi`` path. The file is checked once here (see
    ``georest.cog.checked_path``); ``gdal_env`` holds GDAL settings for this
    file only (credentials, endpoints, ``AWS_NO_SIGN_REQUEST``).

        >>> from georest.cloud import stac
        >>> from georest.cog import COGSource
        >>> area = [-105.3, 40.0, -105.0, 40.2]
        >>> tile = stac.search("earth-search", "cop-dem-glo-30", bbox=area).iloc[0]
        >>> files = stac.assets(tile["catalog"], tile["collection"], tile["id"])
        >>> dem = files.loc[files["key"] == "data", "href"].iloc[0]
        >>> src = COGSource(dem, gdal_env=stac.gdal_env_for(tile["catalog"], tile["collection"], dem))
        >>> src.reduce(area, "mean")

    ``scale`` and ``offset`` turn stored numbers into values (``value =
    stored * scale + offset``) when the file stores, say, hundredths of a
    degree as integers and says so only in its catalog (STAC's
    ``raster:bands``); ``georest.cloud.open_asset`` passes them. Every read
    (tiles, points, areas) then returns the values, as float32.
    """

    #: a read on the file's own grid and one asked for on that grid are the
    #: same rio-tiler read
    grid_reads_match = True

    @property
    def reads_remote(self):
        return is_remote(self.path)

    def __init__(self, src, gdal_env=None, signer=None, *, scale=None, offset=None):
        self.src = str(src)
        scale = None if scale is None else float(scale)
        offset = None if offset is None else float(offset)
        # (1, 0) is the file as it is
        self._linear = None if (scale in (None, 1.0) and offset in (None, 0.0)) else (
            1.0 if scale is None else scale, 0.0 if offset is None else offset)
        # a file in a store reads with the store's sign-in (georest.storage);
        # settings given for the file replace it
        self.gdal_env = dict(gdal_env) if gdal_env else _store_env(self.src)
        self._signer = signer
        self._expiry = None
        if signer is not None:
            href, self._expiry = signer()
            self.path = checked_path(href, gdal_env=self.gdal_env)
        else:
            self.path = checked_path(self.src, gdal_env=self.gdal_env)
        self._info = None

    def _fresh(self):
        """With a signer, a fresh signature when the current one is within
        five minutes of expiring (a map left open keeps drawing)."""
        if self._signer is not None and self._expiry is not None and self._expiry - RENEW_BEFORE_S <= _now():
            href, self._expiry = self._signer()
            self.path = gdal_path(href) if is_remote(href) else href

    def __repr__(self):
        return f"COGSource({self.src!r})"

    def _values(self, data) -> np.ma.MaskedArray:
        """Stored numbers as values: no data masked, the scale and offset applied."""
        data = _finite(data)
        if self._linear is None:
            return data
        scale, offset = self._linear
        vals = np.asarray(data.data, dtype="float32") * np.float32(scale) + np.float32(offset)
        return np.ma.MaskedArray(vals, mask=np.ma.getmaskarray(data))

    def _env(self):
        from ..storage import rasterio_env
        return rasterio_env({**GDAL_DEFAULTS, **self.gdal_env})

    def _reader(self):
        self._fresh()
        return Reader(self.path)

    def describe(self) -> SourceInfo:
        if self._info is None:
            self._fresh()
            with self._env(), rasterio.open(self.path) as ds:
                bands = tuple(d or f"b{i + 1}" for i, d in enumerate(ds.descriptions))
                self._info = SourceInfo(
                    bands=bands, dtype="float32" if self._linear else ds.dtypes[0], nodata=ds.nodata, classes=read_classes(ds),
                    bounds_4326=tuple(transform_bounds(ds.crs, "EPSG:4326", *ds.bounds, densify_pts=21)),
                    crs=ds.crs.to_string(), resolution=float(ds.res[0]), kind="raster",
                    resolution_m=_resolution_m(ds))
        return self._info

    def _indexes(self, bands):
        """1-based band indexes for band names (all bands for None)."""
        have = self.describe().bands
        if bands is None:
            return list(range(1, len(have) + 1))
        return [have.index(b) + 1 for b in bands]

    # ---- raw values (what StackSource and MosaicSource combine) ----
    def tile_array(self, z, x, y, bands=None, resampling="nearest"):
        """The values of a 256 px Web Mercator tile, (bands, 256, 256), masked
        where there is no data; None outside the file. ``resampling`` (GDAL's
        nearest, bilinear or cubic) is how values between cells are drawn."""
        n = 2 ** int(z)
        if not (0 <= int(x) < n and 0 <= int(y) < n):
            return None
        if not _reaches(self.describe().bounds_4326, _tile_lonlat(int(z), int(x), int(y))):
            return None  # without opening the file: a mosaic asks every file for every tile
        try:
            # a map zoomed out past the file's coarsest overview asks for just
            # such tiles: rio-tiler's warning about it is a hint, and printed
            # under a notebook cell (a saved map, a report) it reads as an error
            with self._env(), self._reader() as r, warnings.catch_warnings():
                warnings.simplefilter("ignore", ZoomOutsideNativeRangeWarning)
                # what Reader.tile reads, without its second check that the
                # tile reaches the file (made above from the described
                # extent): that check reprojects the tile's bounds into the
                # file's CRS on every tile, about 0.1 s for an Albers file
                bbox = r.tms.xy_bounds(int(x), int(y), int(z))
                img = r.part(tuple(bbox), dst_crs=r.tms.rasterio_crs, bounds_crs=r.tms.rasterio_crs,
                             height=TILE_SIZE, width=TILE_SIZE, max_size=None, indexes=self._indexes(bands),
                             resampling_method=resampling, reproject_method=resampling)
        except TileOutsideBounds:
            return None
        return self._values(img.array)

    def read_part(self, bounds, crs, width, height, bands=None, resampling="nearest"):
        """The values over ``bounds`` (in ``crs``) at ``width`` x ``height``,
        masked where there is no data; None when the file does not reach it."""
        try:
            with self._env(), self._reader() as r:
                img = r.part(tuple(bounds), dst_crs=CRS.from_user_input(crs), bounds_crs=CRS.from_user_input(crs),
                             width=int(width), height=int(height), indexes=self._indexes(bands),
                             resampling_method=resampling, reproject_method=resampling)
        except TileOutsideBounds:
            return None
        return self._values(img.array)

    # ---- pictures ----
    def tile(self, z, x, y, plan) -> bytes:
        """A 256 px Web Mercator tile as PNG; outside the file, transparent."""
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
        with self._env(), self._reader() as r:
            ds = r.dataset
            if crs is not None and bounds is not None and shape is not None:
                # on another window's grid exactly (transitions)
                dst = CRS.from_user_input(crs)
                rows, cols = int(shape[0]), int(shape[1])
                b = tuple(bounds)
            else:
                dst = CRS.from_user_input(crs) if crs is not None else ds.crs
                b, rows, cols = self._grid(ds, dst, geom, scale)
            img = r.part(b, dst_crs=dst, bounds_crs=dst, width=cols, height=rows)
        inside = ~_geometry_mask([transform_geom("EPSG:4326", dst, geom)], (rows, cols),
                                 from_bounds(*b, cols, rows))
        data = self._values(img.array)
        mask = np.ma.getmaskarray(data) | ~inside[None]
        data = np.ma.MaskedArray(np.asarray(data.data), mask=mask)
        areas = _pixel_areas(b, rows, cols, dst)
        return Window(data=data, bounds=b, crs=dst.to_string(), pixel_area_m2=areas,
                      scale_m=float(math.sqrt(areas.mean())))

    @staticmethod
    def _grid(ds, dst, geom, scale):
        """(bounds, rows, cols) covering geom in dst: the file's own pixel grid
        when dst is its CRS (so native pixels are read, not resampled),
        coarsened by whole steps until it fits MAX_READ_PIXELS."""
        gb = transform_bounds("EPSG:4326", dst, *_bbox(geom), densify_pts=21)
        if dst == ds.crs:
            x0, y0 = ds.transform.c, ds.transform.f
            rx, ry = abs(ds.transform.a), abs(ds.transform.e)
        else:
            x0, y0 = gb[0], gb[3]
            fb = transform_bounds(ds.crs, dst, *ds.bounds, densify_pts=21)
            rx = ry = max((fb[2] - fb[0]) / ds.width, (fb[3] - fb[1]) / ds.height)
        if scale:
            unit = dst.linear_units_factor[1] if (not dst.is_geographic and dst.linear_units_factor) else 1.0
            rx = ry = max(rx, float(scale) / unit) if not dst.is_geographic else rx
        step = 1
        while True:
            sx, sy = rx * step, ry * step
            left = x0 + math.floor((gb[0] - x0) / sx) * sx
            right = x0 + math.ceil((gb[2] - x0) / sx) * sx
            top = y0 - math.floor((y0 - gb[3]) / sy) * sy
            bottom = y0 - math.ceil((y0 - gb[1]) / sy) * sy
            cols = max(1, round((right - left) / sx))
            rows = max(1, round((top - bottom) / sy))
            if rows * cols <= MAX_READ_PIXELS:
                return (left, bottom, right, top), rows, cols
            step = max(step + 1, math.ceil(step * math.sqrt(rows * cols / MAX_READ_PIXELS)))

    def sample_points(self, lon, lat) -> pd.DataFrame:
        lons, lats = np.atleast_1d(lon).astype(float), np.atleast_1d(lat).astype(float)
        bands = self.describe().bands
        rows = []
        with self._env(), self._reader() as r:
            for i, (x, y) in enumerate(zip(lons, lats)):
                row = {"point": i}
                try:
                    pt = r.point(float(x), float(y))
                    vals = self._values(pt.array if hasattr(pt, "array") else pt.data)
                    for b, v, m in zip(bands, np.asarray(vals.data).ravel(), np.ma.getmaskarray(vals).ravel()):
                        row[b] = np.nan if m else _plain(v)
                except PointOutsideBounds:
                    row.update(dict.fromkeys(bands, np.nan))
                rows.append(row)
        return pd.DataFrame(rows, columns=["point", *bands])


def _tile_lonlat(z, x, y):
    """(west, south, east, north) in degrees of a Web Mercator tile."""
    n = 2.0 ** z

    def lat(row):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return (x / n * 360.0 - 180.0, lat(y + 1), (x + 1) / n * 360.0 - 180.0, lat(y))


def _reaches(a, b):
    """Two (west, south, east, north) boxes touch or overlap."""
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


#: rasterio's rasterize, when two calls overlap on threads (Collection.reduce
#: reads its items side by side), can warn NotGeoreferencedWarning about the
#: other call's in-memory dataset, though every call here has its transform:
#: masks are drawn one at a time (they take milliseconds)
_RASTERIZE_LOCK = threading.Lock()


def _geometry_mask(geoms, shape, transform):
    """True outside the geometries."""
    with _RASTERIZE_LOCK:
        return geometry_mask(geoms, out_shape=shape, transform=transform)


def _plain(v):
    f = float(v)
    return int(f) if f.is_integer() else f


def _bbox(geom) -> tuple:
    xs, ys = [], []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)

    if geom.get("type") == "GeometryCollection":
        for g in geom.get("geometries") or []:
            walk(g.get("coordinates"))
    else:
        walk(geom.get("coordinates"))
    if not xs:
        raise ValueError("The area has no coordinates.")
    return min(xs), min(ys), max(xs), max(ys)


def _boundary(geom) -> dict:
    """A polygon's rings as lines, for drawing its outline."""
    t = geom.get("type")
    if t == "Polygon":
        return {"type": "MultiLineString", "coordinates": geom["coordinates"]}
    if t == "MultiPolygon":
        return {"type": "MultiLineString", "coordinates": [ring for poly in geom["coordinates"] for ring in poly]}
    if t == "GeometryCollection":
        lines = []
        for g in geom.get("geometries") or []:
            lines.extend(_boundary(g)["coordinates"])
        return {"type": "MultiLineString", "coordinates": lines}
    return geom


def open_cog(cogs, gdal_env=None):
    """A COGSource for one COG, or a Collection for a list (labeled by file
    name) or a ``{label: cog}`` dict. COGSource and Collection pass through."""
    if isinstance(cogs, (Source, Collection)):
        return cogs
    if isinstance(cogs, dict):
        return Collection([(k, open_cog(v, gdal_env)) for k, v in cogs.items()])
    if isinstance(cogs, (list, tuple)):
        return Collection([(_stem(c), open_cog(c, gdal_env)) for c in cogs])
    return COGSource(cogs, gdal_env=gdal_env)


def _stem(c) -> str:
    s = getattr(c, "src", c)
    return os.path.splitext(os.path.basename(str(s).rstrip("/")))[0]


def point_values(cogs, lon, lat, gdal_env=None) -> pd.DataFrame:
    """Band values at points, from one COG or a series (a "label" column per
    COG). NaN where there is no data.

        >>> point_values(["lc2019.tif", "lc2020.tif"], -105.1, 40.5)
    """
    return open_cog(cogs, gdal_env).sample_points(lon, lat)


def zonal_stats(cogs, geometry, thematic=None, stat=None, label=None, gdal_env=None) -> pd.DataFrame:
    """Statistics inside an area, from one COG or a series.

    Thematic bands (bands with classes in the file, or ``thematic=True``) get
    class areas ("histogram"); others the mean, unless ``stat`` says
    otherwise. With ``label``, ``geometry`` is features and each gets rows.

        >>> zonal_stats("landcover.tif", [-105.3, 40.0, -105.0, 40.2])
    """
    src = open_cog(cogs, gdal_env)
    if stat is None:
        classed = bool(src.describe().classes) if thematic is None else bool(thematic)
        stat = "histogram" if classed else "mean"
    return src.reduce(geometry, stat, label=label)


__all__ = ["COGSource", "MAX_READ_PIXELS", "TRANSPARENT_PNG", "encode_png", "open_cog", "point_values",
           "zonal_stats"]
