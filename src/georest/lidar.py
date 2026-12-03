"""georest.lidar - lidar point clouds as rasters, like any other.

USGS 3DEP has flown lidar over most of the United States, and Planetary
Computer serves it as Cloud Optimized Point Clouds (COPC): LAZ files laid
out so a reader can fetch one area at one level of detail over HTTP. This
module turns them into rasters, so lidar goes on a georest map and into the
same analysis as any COG:

==================  ==========================================================
band                what it is
==================  ==========================================================
``surface``         the highest return in each cell (trees, roofs, ground)
``ground``          the mean of ground returns (class 2); small gaps filled
``canopy_height``   surface minus ground: vegetation and building height
``intensity``       the mean return strength of first returns
``density``         returns per square meter
``ground_fraction`` the share of returns that are ground (openness)
==================  ==========================================================

::

    from georest import lidar
    from georest.view import Map

    files = lidar.rasters([-105.295, 40.000, -105.285, 40.008], resolution=1)
    Map.addLayer(files, {"bands": "canopy_height", "min": 0, "max": 25})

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
import time

#: The bands :func:`rasters` writes, in order.
PRODUCTS = ("surface", "ground", "canopy_height", "intensity", "density", "ground_fraction")
UNITS = {"surface": "m", "ground": "m", "canopy_height": "m", "intensity": "", "density": "1/m2",
         "ground_fraction": "fraction"}
#: Noise in the LAS 1.4 classes: low (7) and high (18) noise.
NOISE_CLASSES = (7, 18)
GROUND_CLASSES = (2,)
#: Where :func:`find` looks.
CATALOG, COLLECTION = "planetary-computer", "3dep-lidar-copc"
#: Bump to make every cached lidar raster stale.
CACHE_VERSION = "v1"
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
        canopy = np.clip(surface - ground, 0.0, None)
    out = {"surface": surface, "ground": ground, "canopy_height": canopy,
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

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        hrefs = list(ex.map(href_of, df["id"]))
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


def _read_tile(href, bbox, crs, spacing):
    """One COPC file's points over ``bbox`` (degrees), points about
    ``spacing`` meters apart at most, in ``crs``; z in meters. Empty when the
    file does not reach the area (catalog footprints can be wrong)."""
    import laspy
    import numpy as np
    from rasterio.crs import CRS
    from rasterio.warp import transform, transform_bounds

    from .cloud import stac
    empty = {k: np.zeros(0) for k in ("x", "y", "z", "classification", "intensity", "return_number")}
    with laspy.CopcReader.open(stac.sign(href, COLLECTION)) as r:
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
        ``Map.addTimeLapse`` with ``{"bands": "canopy_height", ...}``.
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
            with concurrent.futures.ThreadPoolExecutor(workers) as ex:
                parts = list(ex.map(lambda h: _read_tile(h, bbox, crs, spacing), group["href"]))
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
