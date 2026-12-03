"""georest.lidar - lidar point clouds as rasters, like any other.

USGS 3DEP has flown lidar over most of the United States, and Planetary
Computer serves it as Cloud Optimized Point Clouds (COPC): LAZ files laid
out so a reader can fetch one area at one level of detail over HTTP. This
module turns them into rasters, so lidar goes on a georest map and into the
same analysis as any COG:

=========================  ===================================================
band                       what it is
=========================  ===================================================
``surface``                the highest return in each cell (trees, roofs, ground)
``ground``                 the mean of ground returns (class 2); small gaps filled
``height_above_ground``    surface minus ground: trees and buildings alike
                           (most 3DEP collections classify neither)
``intensity``              the mean return strength of first returns
``density``                returns per square meter
``ground_fraction``        the share of returns that are ground (openness)
=========================  ===================================================

::

    from georest import lidar
    from georest.view import Map

    files = lidar.rasters([-105.295, 40.000, -105.285, 40.008], resolution=1)
    Map.addLayer(files, {"bands": "height_above_ground", "min": 0, "max": 25})

Only the area asked for is read, at a level of detail fit for the cell size
(points about half a cell apart), so a coarse raster over a large area reads
far fewer points than a fine one. Each collection (a USGS project and year)
becomes its own raster, so years can be compared. Noise (classes 7 and 18)
is left out. Heights are meters (files in feet are converted).

The gridding (:func:`grid_points`) works on any points as numpy arrays.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import math
import os
import re
import tempfile
import threading
import time

#: The bands :func:`rasters` writes, in order.
PRODUCTS = ("surface", "ground", "height_above_ground", "intensity", "density", "ground_fraction")
UNITS = {"surface": "m", "ground": "m", "height_above_ground": "m", "intensity": "", "density": "1/m2",
         "ground_fraction": "fraction"}
#: Noise in the LAS 1.4 classes: low (7) and high (18) noise.
NOISE_CLASSES = (7, 18)
GROUND_CLASSES = (2,)
#: Where :func:`find` looks.
CATALOG, COLLECTION = "planetary-computer", "3dep-lidar-copc"
#: Bump to make every cached lidar raster stale.
CACHE_VERSION = "v2"
#: The largest raster, in cells; a bigger area or finer resolution is refused.
MAX_CELLS = 25_000_000
#: Ground gaps this many cells across or less are filled from around them.
FILL_CELLS = 10
#: A collection whose ground is further than this (meters, median) from
#: USGS's own elevation is dropped: data placed in the wrong place (3DEP's
#: catalog has some, such as Bay Area tiles labeled as Colorado).
MAX_GROUND_OFFSET = 50.0


# ---------------------------------------------------------------- points to a grid

def grid_points(points, transform, shape, noise_classes=NOISE_CLASSES, ground_classes=GROUND_CLASSES,
                fill_cells=FILL_CELLS):
    """The :data:`PRODUCTS` on a grid from points.

    Args:
        points: Arrays ``x``, ``y`` (the grid's CRS), ``z`` (meters),
            ``classification``, ``intensity`` and ``return_number``.
        transform, shape: The grid (a north-up affine transform, (rows, cols)).
        noise_classes, ground_classes: Classes left out, and taken as ground.
        fill_cells: Ground gaps up to this many cells across are filled.

    Returns:
        ``{product: float32 array}``; cells with no points are NaN (density 0).
    """
    import numpy as np
    from rasterio.fill import fillnodata

    h, w = shape
    x, y = np.asarray(points["x"], "float64"), np.asarray(points["y"], "float64")
    z = np.asarray(points["z"], "float64")
    cls = np.asarray(points["classification"])
    col = np.floor((x - transform.c) / transform.a).astype(np.int64)
    row = np.floor((y - transform.f) / transform.e).astype(np.int64)
    keep = (col >= 0) & (col < w) & (row >= 0) & (row < h) & ~np.isin(cls, noise_classes)
    idx = (row * w + col)[keep]
    z, cls = z[keep], cls[keep]
    inten = np.asarray(points["intensity"], "float64")[keep]
    first = np.asarray(points["return_number"])[keep] == 1
    n = h * w

    count = np.bincount(idx, minlength=n).astype("float64")
    surface = np.full(n, -np.inf)
    np.maximum.at(surface, idx, z)
    surface[count == 0] = np.nan
    is_ground = np.isin(cls, ground_classes)
    gcount = np.bincount(idx[is_ground], minlength=n).astype("float64")
    gsum = np.bincount(idx[is_ground], weights=z[is_ground], minlength=n)
    fcount = np.bincount(idx[first], minlength=n).astype("float64")
    fsum = np.bincount(idx[first], weights=inten[first], minlength=n)
    with np.errstate(invalid="ignore", divide="ignore"):
        ground = gsum / gcount
        intensity = fsum / fcount
        ground_fraction = np.where(count > 0, gcount / count, np.nan)
    ground = ground.reshape(h, w)
    valid = np.isfinite(ground)
    if valid.any() and not valid.all():
        ground = fillnodata(np.where(valid, ground, 0.0), mask=valid.astype("uint8"),
                            max_search_distance=fill_cells)
        ground[~valid & (ground == 0.0)] = np.nan  # beyond the fill distance
    surface = surface.reshape(h, w)
    with np.errstate(invalid="ignore"):
        above = np.clip(surface - ground, 0.0, None)
    out = {"surface": surface, "ground": ground, "height_above_ground": above,
           "intensity": intensity.reshape(h, w), "density": (count / abs(transform.a * transform.e)).reshape(h, w),
           "ground_fraction": ground_fraction.reshape(h, w)}
    return {k: out[k].astype("float32") for k in PRODUCTS}


# ---------------------------------------------------------------- finding and reading tiles

def _project_of(href):
    """The USGS project a 3DEP COPC file belongs to, from its path."""
    parts = str(href).split("?")[0].split("/")
    return parts[parts.index("copc") - 1] if "copc" in parts and parts.index("copc") > 0 else parts[-1]


def find(region, start=None, end=None):
    """3DEP COPC tiles over ``region`` (``[west, south, east, north]`` or a
    GeoJSON geometry or Feature), optionally between ``start`` and ``end``:
    a DataFrame with ``id``, ``datetime``, ``collection_label`` (the USGS
    project) and ``href`` (unsigned)."""
    import pandas as pd

    from .cloud import stac
    from .weather.hrrr import bounds_of
    bbox = list(bounds_of(region))
    when = f"{start or '..'}/{end or '..'}" if (start or end) else None
    df = stac.search(CATALOG, COLLECTION, bbox=bbox, datetime=when, max_items=200)
    if not len(df):
        return pd.DataFrame(columns=["id", "datetime", "collection_label", "href"])

    def href_of(item):
        a = stac.assets(CATALOG, COLLECTION, item)
        return a.loc[a["key"] == "data", "href"].iloc[0]

    hrefs = _map_tiles(href_of, df["id"], 8)
    out = pd.DataFrame({"id": df["id"], "datetime": df["datetime"], "href": hrefs})
    out.insert(2, "collection_label", [_project_of(h) for h in hrefs])
    return out.reset_index(drop=True)


def _vertical_factor(wkt):
    """Meters per vertical unit of a file's CRS (WKT); 1 when unknown."""
    if not wkt:
        return 1.0
    vert = re.split(r"VERT_?CS|VERTCRS", wkt, maxsplit=1)
    if len(vert) < 2:
        return 1.0
    m = re.search(r'UNIT\["([^"]*)",\s*([0-9.eE+-]+)', vert[1])
    return float(m.group(2)) if m and "f" in m.group(1).lower() else 1.0


def _wkt_of(header):
    for v in header.vlrs:
        s = getattr(v, "string", None)
        if s:
            return s if isinstance(s, str) else s.decode("utf-8", "replace")
    return None


#: Open tile readers are kept this long (seconds), then reopened: Planetary
#: Computer's signed links last under an hour.
READER_TTL_S = 1800
_READERS: dict = {}
_READERS_LOCK = threading.Lock()


def _open_copc(href):
    """A COPC reader for a tile, signed, decompressing only what is used."""
    import laspy
    from laspy import DecompressionSelection as D

    from .cloud import stac
    return laspy.CopcReader.open(stac.sign(href, COLLECTION),
                                 decompression_selection=D.XY_RETURNS_CHANNEL | D.Z | D.CLASSIFICATION | D.INTENSITY)


def _reader(href):
    """(reader, lock) for a tile, kept open between reads: opening one costs
    a couple of seconds of header and hierarchy requests."""
    with _READERS_LOCK:
        hit = _READERS.get(href)
        if hit is None or time.time() - hit[2] > READER_TTL_S:
            hit = (_open_copc(href), threading.Lock(), time.time())
            _READERS[href] = hit
    return hit[0], hit[1]


def _read_tile(href, bbox, crs, spacing):
    """One COPC file's points over ``bbox`` (degrees), points about
    ``spacing`` meters apart at most, in ``crs``; z in meters. Empty when the
    file does not reach the area (catalog footprints can be wrong)."""
    import laspy
    import numpy as np
    from rasterio.crs import CRS
    from rasterio.warp import transform, transform_bounds

    empty = {k: np.zeros(0) for k in ("x", "y", "z", "classification", "intensity", "return_number")}
    r, lock = _reader(href)
    with lock:
        h = r.header
        wkt = _wkt_of(h)
        src = CRS.from_wkt(wkt) if wkt else CRS.from_epsg(4326)
        w, s, e, n = transform_bounds("EPSG:4326", src, *bbox, densify_pts=21)
        if e < h.mins[0] or w > h.maxs[0] or n < h.mins[1] or s > h.maxs[1]:
            return empty
        pts = r.query(bounds=laspy.Bounds(mins=np.array([w, s]), maxs=np.array([e, n])), resolution=spacing)
    if not len(pts):
        return empty
    x, y = np.asarray(pts.x, "float64"), np.asarray(pts.y, "float64")
    if CRS.from_user_input(crs) != src:
        x, y = (np.asarray(a) for a in transform(src, crs, x, y))
    return {"x": x, "y": y, "z": np.asarray(pts.z, "float64") * _vertical_factor(wkt),
            "classification": np.asarray(pts.classification), "intensity": np.asarray(pts.intensity, "float64"),
            "return_number": np.asarray(pts.return_number)}


# ---------------------------------------------------------------- rasters

def _reference_elevations(points):
    """3DEP's elevation (meters) at (lon, lat) points, from USGS's service."""
    from .usgs import nationalmap
    return nationalmap.elevations(points)


def _ground_offset(ground, transform, crs, samples=5):
    """The median difference (meters) between a ground grid and 3DEP's
    elevation at a few cells that have ground; None when it cannot say."""
    import numpy as np
    from rasterio.warp import transform as warp
    rows, cols = np.nonzero(np.isfinite(ground))
    if not len(rows):
        return None
    pick = np.linspace(0, len(rows) - 1, min(samples, len(rows))).astype(int)
    xs, ys = transform * (cols[pick] + 0.5, rows[pick] + 0.5)
    lons, lats = warp(crs, "EPSG:4326", list(xs), list(ys))
    try:
        ref = _reference_elevations(list(zip(lons, lats)))["elevation"].to_numpy("float64")
    except Exception:  # the check is a safeguard; no answer is not a failure
        return None
    diff = ground[rows[pick], cols[pick]] - ref
    diff = diff[np.isfinite(diff)]
    return float(np.median(diff)) if len(diff) else None


class LidarFiles(dict):
    """``{collection: file}`` in time order (a time series the map, Query and
    the analysis helpers take as it is), with ``bands``, ``units`` and a
    ``table``: each collection's ``label``, ``datetime``, ``file``, ``name``,
    ``tiles`` and ``points``."""

    table = None
    bands: list = list(PRODUCTS)
    units: dict = dict(UNITS)


def _utm(bbox):
    lon, lat = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    zone = int((lon + 180) // 6) + 1
    return f"EPSG:{(32600 if lat >= 0 else 32700) + zone}"


def _grid(bbox, crs, resolution):
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    w, s, e, n = transform_bounds("EPSG:4326", crs, *bbox, densify_pts=21)
    x0, y1 = math.floor(w / resolution) * resolution, math.ceil(n / resolution) * resolution
    return (from_origin(x0, y1, resolution, resolution),
            (int(math.ceil((y1 - s) / resolution)), int(math.ceil((e - x0) / resolution))))


def rasters(region, resolution=1.0, start=None, end=None, out=None, workers=4, verbose=True,
            max_cells=MAX_CELLS) -> LidarFiles:
    """3DEP lidar over ``region`` as rasters: one COG per collection with
    the :data:`PRODUCTS` as bands, on a UTM grid of ``resolution`` meters.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds).
        resolution: Cell size in meters. Points are read about half a cell
            apart, so 10 m over a county reads far fewer than 1 m over a
            hillside.
        start, end: Only collections flown in this window.
        out: A folder or ``"gs://bucket/prefix"`` for the rasters (default
            ``$GEOREST_CACHE/lidar``). Made once, then read.
        workers: Tiles read at once.
        verbose: Print what is read.
        max_cells: Refuse rasters with more cells than this.

    Returns:
        :class:`LidarFiles`: ``{collection: COG}``; ``Map.addLayer`` /
        ``Map.addTimeLapse`` with ``{"bands": "height_above_ground", ...}``.
    """
    import numpy as np
    import pandas as pd
    import rasterio

    from .weather import hrrr
    t0 = time.time()
    bbox = hrrr.bounds_of(region)
    crs = _utm(bbox)
    tr, shape = _grid(bbox, crs, resolution)
    if shape[0] * shape[1] > max_cells:
        raise ValueError(f"{shape[1]} x {shape[0]} cells at {resolution} m is more than max_cells "
                         f"({max_cells:,}); use a coarser resolution (points are read to match it, so it is "
                         f"faster too) or a smaller area.")
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    store = hrrr.Store(root if out is None else out)
    tiles = find(bbox, start, end)
    if not len(tiles):
        raise ValueError(f"No 3DEP lidar over {tuple(round(v, 4) for v in bbox)} in Planetary Computer's "
                         f"{COLLECTION}.")
    sig = hashlib.sha1(",".join(f"{v:.5f}" for v in bbox).encode()).hexdigest()[:8]
    spacing = resolution / 2
    files, rows = LidarFiles(), []
    groups = sorted(tiles.groupby("collection_label"), key=lambda g: str(g[1]["datetime"].min()))
    if verbose:
        print(f"Lidar: {len(tiles)} tile(s) in {len(groups)} collection(s); {shape[1]} x {shape[0]} cells at "
              f"{resolution} m, points read about {spacing:g} m apart")
    for label, group in groups:
        name = f"lidar/{CACHE_VERSION}/{label}_{sig}_{resolution:g}m.tif"
        n_points = None
        if not store.exists(name):
            started = time.time()
            parts = _map_tiles(lambda h: _read_tile(h, bbox, crs, spacing), group["href"], workers)
            pts = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
            n_points = int(len(pts["x"]))
            if not n_points:
                if verbose:
                    print(f"  {label}: no points here (the catalog's footprint reaches the area, the data does not)")
                continue
            grids = grid_points(pts, tr, shape)
            offset = _ground_offset(grids["ground"], tr, crs)
            if offset is not None and abs(offset) > MAX_GROUND_OFFSET:
                import warnings
                warnings.warn(f"Left out {label}: its ground is {offset:+.0f} m from 3DEP's elevation here, so its "
                              f"points belong somewhere else (the catalog places them wrongly).", UserWarning,
                              stacklevel=2)
                continue
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "lidar.tif")
                with rasterio.open(path, "w", driver="COG", width=shape[1], height=shape[0], count=len(PRODUCTS),
                                   dtype="float32", crs=crs, transform=tr, nodata=float("nan"), compress="DEFLATE",
                                   predictor=3) as d:
                    d.write(np.stack([grids[k] for k in PRODUCTS]))
                    d.descriptions = PRODUCTS
                store.put(path, name)
            if verbose:
                print(f"  {label}: {len(group)} tile(s), {n_points:,} points, {time.time() - started:.1f} s")
        elif verbose:
            print(f"  {label}: already made")
        files[label] = store.path(name)
        rows.append({"label": label, "datetime": group["datetime"].min(), "file": files[label], "name": name,
                     "tiles": len(group), "points": n_points})
    files.table = pd.DataFrame(rows)
    if verbose:
        print(f"Done in {time.time() - t0:.1f} s.")
    return files


# ---------------------------------------------------------------- points for the map

#: The finest level of detail the map asks for, meters between points.
MIN_SPACING = 0.25
#: COPC's query resolution keeps every level down to it, so it returns about
#: four times the points its spacing suggests; the map reads this much coarser.
POINT_READ_FACTOR = 2.0
#: The most points one view sends, whatever is asked.
MAX_POINTS = 2_000_000
_POINT_CACHE: dict = {}
_POINT_CACHE_SIZE = 32


def _map_tiles(fn, hrefs, workers):
    """``fn`` over the tiles, several at once; one after another when Python
    refuses new threads (a script's Map.view() serves from an exit hook)."""
    hrefs = list(hrefs)
    try:
        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            return list(ex.map(fn, hrefs))
    except RuntimeError as e:
        if "shutdown" not in str(e):
            raise
        return [fn(h) for h in hrefs]


def _area_m2(bbox):
    """The area of a degree box, in square meters (good enough to pick a
    level of detail)."""
    w, s, e, n = bbox
    return abs(e - w) * 111_320 * math.cos(math.radians((s + n) / 2)) * abs(n - s) * 110_540


def _fill_gaps(grid, passes=None):
    """Empty (NaN) cells take the mean of their filled neighbors, pass after
    pass, until none is left (or nothing is filled at all), or for at most
    ``passes`` passes."""
    import numpy as np
    g = grid.copy()
    done = 0
    while np.isnan(g).any() and (~np.isnan(g)).any() and (passes is None or done < passes):
        done += 1
        p = np.pad(g, 1, constant_values=np.nan)
        stack = np.stack([p[1 + dy:p.shape[0] - 1 + dy, 1 + dx:p.shape[1] - 1 + dx]
                          for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx])
        have = ~np.isnan(stack)
        n = have.sum(0)
        mean = np.where(n > 0, np.nansum(np.where(have, stack, 0), 0) / np.maximum(n, 1), np.nan)
        g = np.where(np.isnan(g), mean, g)
    return g


def _height_above_ground(lon, lat, z, cls, cell_m):
    """Each point's height over the ground under it: the ground is the mean
    of the ground returns (class 2) in cells ``cell_m`` across, gaps filled
    from their neighbors; without ground returns, the lowest point of each
    cell. Returns ``(heights, what the ground was)``."""
    import numpy as np
    if not len(z):
        return np.zeros(0, "float32"), "ground returns"
    lat0 = float(np.mean(lat))
    dy = cell_m / 110_540
    dx = cell_m / (111_320 * max(math.cos(math.radians(lat0)), 1e-6))
    col = ((lon - lon.min()) / dx).astype(int)
    row = ((lat - lat.min()) / dy).astype(int)
    shape = (row.max() + 1, col.max() + 1)
    flat = row * shape[1] + col
    ground = cls == 2
    grid = np.full(shape[0] * shape[1], np.nan)
    if ground.any():
        total = np.bincount(flat[ground], z[ground], minlength=grid.size)
        count = np.bincount(flat[ground], minlength=grid.size)
        grid = np.where(count > 0, total / np.maximum(count, 1), np.nan)
        what = "ground returns"
    else:
        lows = np.full(grid.size, np.inf)
        np.minimum.at(lows, flat, z)
        grid = np.where(np.isfinite(lows), lows, np.nan)
        what = "lowest points"
    grid = _fill_gaps(grid.reshape(shape)).ravel()
    return (z - grid[flat]).astype("float32"), what


class LidarPoints:
    """One lidar collection's points over an area, for the map: the view
    server reads the points of each view the map asks for (:meth:`read`),
    at a level of detail that keeps to a point budget.

    Args:
        region: The area (``[west, south, east, north]`` or GeoJSON).
        start, end: Only collections flown in this window.
        collection: Which collection (a ``collection_label`` of
            :func:`find`); default the newest.
    """

    def __init__(self, region, start=None, end=None, collection=None):
        from .weather.hrrr import bounds_of
        self.bbox = tuple(bounds_of(region))
        tiles = find(self.bbox, start, end)
        if not len(tiles):
            raise ValueError(f"No 3DEP lidar over {tuple(round(v, 4) for v in self.bbox)}.")
        labels = list(tiles.sort_values("datetime")["collection_label"].unique())
        if collection is None:
            collection = labels[-1]
        elif collection not in labels:
            raise ValueError(f"No collection {collection!r} here; there are {', '.join(labels)}.")
        self.collection = collection
        self.tiles = tiles[tiles["collection_label"] == collection].reset_index(drop=True)

    def read(self, view, max_points=300_000, workers=4):
        """The points within ``view`` (a degree box) and this area, at most
        ``max_points`` (thinned evenly past it): ``(points, header)`` with
        ``lon``, ``lat``, ``z`` (m), ``hag`` (height above ground, m),
        ``intensity`` and ``classification`` arrays, noise left out."""
        import numpy as np
        max_points = int(min(max(max_points, 1), MAX_POINTS))
        w, s = max(view[0], self.bbox[0]), max(view[1], self.bbox[1])
        e, n = min(view[2], self.bbox[2]), min(view[3], self.bbox[3])
        empty = {"lon": np.zeros(0), "lat": np.zeros(0), "z": np.zeros(0, "float32"), "hag": np.zeros(0, "float32"),
                 "intensity": np.zeros(0, "uint16"), "classification": np.zeros(0, "uint8")}
        if e <= w or n <= s:
            return empty, {"n": 0, "spacing": None, "thinned": False}
        box = (w, s, e, n)
        spacing = max(MIN_SPACING, (_area_m2(box) / max_points) ** 0.5)
        key = (tuple(round(v, 6) for v in box), max_points)
        if key in _POINT_CACHE:
            return _POINT_CACHE[key]
        read_at = spacing * POINT_READ_FACTOR
        parts = _map_tiles(lambda h: _read_tile(h, box, "EPSG:4326", read_at), self.tiles["href"], workers)
        pts = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
        keep = (~np.isin(pts["classification"], NOISE_CLASSES) & (pts["x"] >= w) & (pts["x"] <= e)
                & (pts["y"] >= s) & (pts["y"] <= n))
        idx = np.nonzero(keep)[0]
        thinned = len(idx) > max_points
        if thinned:
            idx = np.sort(np.random.default_rng(0).choice(idx, max_points, replace=False))
        # height above ground from every point read (the ground returns before
        # thinning), on a grid a few read spacings across
        hag, ground = _height_above_ground(pts["x"][keep], pts["y"][keep], pts["z"][keep].astype("float64"),
                                           pts["classification"][keep], max(2.0, 3 * read_at))
        hag = hag[np.searchsorted(np.nonzero(keep)[0], idx)]
        out = {"lon": pts["x"][idx].astype("float64"), "lat": pts["y"][idx].astype("float64"),
               "z": pts["z"][idx].astype("float32"), "hag": hag,
               "intensity": np.clip(pts["intensity"][idx], 0, 65535).astype("uint16"),
               "classification": pts["classification"][idx].astype("uint8")}
        head = {"n": int(len(idx)), "spacing": spacing, "thinned": bool(thinned), "ground": ground}
        if len(idx):
            # colors span the 2nd to 98th percentile: a stray return (a bird, a
            # wire) would otherwise stretch the range and flatten everything else
            head["z"] = [float(v) for v in np.percentile(out["z"], [2, 98])]
            head["intensity"] = [float(v) for v in np.percentile(out["intensity"], [2, 98])]
            head["height_above_ground"] = [float(v) for v in np.percentile(out["hag"], [2, 98])]
            head["classes"] = sorted(int(c) for c in np.unique(out["classification"]))
        if len(_POINT_CACHE) >= _POINT_CACHE_SIZE:
            _POINT_CACHE.pop(next(iter(_POINT_CACHE)))
        _POINT_CACHE[key] = (out, head)
        return out, head


_SURFACE_COGS: dict = {}
#: below any ground: where a surface tile has no lidar, the 3D view's own
#: terrain shows instead
BURIED_M = -1000.0


def _tile_bounds(z, x, y):
    """A web map tile's (west, south, east, north), in degrees."""
    n = 2 ** z
    lat = lambda t: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * t / n))))  # noqa: E731
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


#: the finest surface model a 3D view drapes on, in meters (coarser over
#: large areas, to keep under MAX_CELLS)
SURFACE_RESOLUTION = 1.0


def _surface_cog(points):
    """The lidar's surface model over its whole area, made once (by
    :func:`rasters`, cached on disk) and reused for every tile."""
    res = max(SURFACE_RESOLUTION, (_area_m2(points.bbox) / (MAX_CELLS * 0.9)) ** 0.5)
    key = (id(points), res)
    if key not in _SURFACE_COGS:
        files = rasters(points.bbox, resolution=res, verbose=False)
        _SURFACE_COGS[key] = files[points.collection] if points.collection in files else next(iter(files.values()))
    return _SURFACE_COGS[key]


def surface_tile(points, z, x, y, size=256):
    """The lidar's surface model (the highest return in each cell: tree
    tops, roofs, open ground) on web map tile ``z/x/y``, in meters, NaN
    where there is no lidar."""
    import numpy as np
    from rio_tiler.errors import TileOutsideBounds
    from rio_tiler.io import Reader
    w, s, e, n = _tile_bounds(z, x, y)
    bw, bs, be, bn = points.bbox
    if min(e, be) <= max(w, bw) or min(n, bn) <= max(s, bs):
        return np.full((size, size), np.nan)
    path = _surface_cog(points)
    try:
        with Reader(str(path)) as r:
            img = r.tile(x, y, z, tilesize=size, indexes=PRODUCTS.index("surface") + 1, resampling_method="bilinear")
    except TileOutsideBounds:
        return np.full((size, size), np.nan)
    h = img.data[0].astype("float64")
    return np.where(img.mask > 0, h, np.nan)


def terrarium_png(heights):
    """Heights in meters as a Terrarium PNG (red * 256 + green + blue / 256
    - 32768); NaN cells buried at BURIED_M."""
    import numpy as np
    from rio_tiler.utils import render
    v = np.where(np.isnan(heights), BURIED_M, heights) + 32768.0
    r = np.floor(v / 256)
    g = np.floor(v) - r * 256
    b = np.floor((v - np.floor(v)) * 256)
    import warnings

    from rasterio.errors import NotGeoreferencedWarning
    with warnings.catch_warnings():  # a map tile, placed by its z/x/y
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        return render(np.stack([r, g, b]).astype("uint8"), img_format="PNG")


def encode_points(points, head):
    """The map's binary form: a uint32 length, a JSON header, padding to 8
    bytes, then lon and lat (float64), z and height above ground (float32),
    intensity (uint16) and classification (uint8)."""
    import json
    import struct
    meta = json.dumps(head).encode()
    out = struct.pack("<I", len(meta)) + meta
    out += b"\0" * ((-len(out)) % 8)
    return out + b"".join(points[k].tobytes() for k in ("lon", "lat", "z", "hag", "intensity", "classification"))
