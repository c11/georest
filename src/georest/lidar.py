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

class PointGrid:
    """The :data:`PRODUCTS` on a grid, from points added a batch at a time
    (a tile, a chunk of a file): only running sums and maxima per cell are
    kept, never the points, so a flight of any size grids in the memory of
    its grid.

    Args:
        transform, shape: The grid (a north-up affine transform, (rows, cols)).
        noise_classes, ground_classes: Classes left out, and taken as ground.

    ``add(points)`` with arrays ``x``, ``y`` (the grid's CRS), ``z``
    (meters), ``classification``, ``intensity`` and ``return_number``;
    ``points`` is how many were added; ``result()`` gives the products.
    """

    def __init__(self, transform, shape, noise_classes=NOISE_CLASSES, ground_classes=GROUND_CLASSES):
        import numpy as np
        self.transform, self.shape = transform, tuple(shape)
        self.noise_classes, self.ground_classes = noise_classes, ground_classes
        n = self.shape[0] * self.shape[1]
        self.points = 0
        self._count = np.zeros(n)
        self._surface = np.full(n, -np.inf)
        self._gcount, self._gsum = np.zeros(n), np.zeros(n)
        self._fcount, self._fsum = np.zeros(n), np.zeros(n)

    def add(self, points):
        import numpy as np
        h, w = self.shape
        n = h * w
        tr = self.transform
        x, y = np.asarray(points["x"], "float64"), np.asarray(points["y"], "float64")
        self.points += len(x)
        cls = np.asarray(points["classification"])
        col = np.floor((x - tr.c) / tr.a).astype(np.int64)
        row = np.floor((y - tr.f) / tr.e).astype(np.int64)
        keep = (col >= 0) & (col < w) & (row >= 0) & (row < h) & ~np.isin(cls, self.noise_classes)
        idx = (row * w + col)[keep]
        if not len(idx):
            return
        z, cls = np.asarray(points["z"], "float64")[keep], cls[keep]
        inten = np.asarray(points["intensity"], "float64")[keep]
        first = np.asarray(points["return_number"])[keep] == 1
        is_ground = np.isin(cls, self.ground_classes)
        self._count += np.bincount(idx, minlength=n)
        np.maximum.at(self._surface, idx, z)
        self._gcount += np.bincount(idx[is_ground], minlength=n)
        self._gsum += np.bincount(idx[is_ground], weights=z[is_ground], minlength=n)
        self._fcount += np.bincount(idx[first], minlength=n)
        self._fsum += np.bincount(idx[first], weights=inten[first], minlength=n)

    def result(self, fill_cells=FILL_CELLS):
        """``{product: float32 array}``; cells with no points are NaN (density 0)."""
        import numpy as np
        from rasterio.fill import fillnodata
        h, w = self.shape
        count = self._count
        surface = np.where(count > 0, self._surface, np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            ground = self._gsum / self._gcount
            intensity = self._fsum / self._fcount
            ground_fraction = np.where(count > 0, self._gcount / count, np.nan)
        ground = ground.reshape(h, w)
        valid = np.isfinite(ground)
        if valid.any() and not valid.all():
            ground = fillnodata(np.where(valid, ground, 0.0), mask=valid.astype("uint8"),
                                max_search_distance=fill_cells)
            ground[~valid & (ground == 0.0)] = np.nan  # beyond the fill distance
        surface = surface.reshape(h, w)
        with np.errstate(invalid="ignore"):
            above = np.clip(surface - ground, 0.0, None)
        tr = self.transform
        out = {"surface": surface, "ground": ground, "height_above_ground": above,
               "intensity": intensity.reshape(h, w), "density": (count / abs(tr.a * tr.e)).reshape(h, w),
               "ground_fraction": ground_fraction.reshape(h, w)}
        return {k: out[k].astype("float32") for k in PRODUCTS}


def grid_points(points, transform, shape, noise_classes=NOISE_CLASSES, ground_classes=GROUND_CLASSES,
                fill_cells=FILL_CELLS):
    """The :data:`PRODUCTS` on a grid from points, all at once (see
    :class:`PointGrid` to add them a batch at a time).

    Args:
        points: Arrays ``x``, ``y`` (the grid's CRS), ``z`` (meters),
            ``classification``, ``intensity`` and ``return_number``.
        transform, shape: The grid (a north-up affine transform, (rows, cols)).
        noise_classes, ground_classes: Classes left out, and taken as ground.
        fill_cells: Ground gaps up to this many cells across are filled.

    Returns:
        ``{product: float32 array}``; cells with no points are NaN (density 0).
    """
    grid = PointGrid(transform, shape, noise_classes, ground_classes)
    grid.add(points)
    return grid.result(fill_cells)


def _project_of(href):
    """The USGS project a 3DEP COPC file belongs to, from its path."""
    parts = str(href).split("?")[0].split("/")
    return parts[parts.index("copc") - 1] if "copc" in parts and parts.index("copc") > 0 else parts[-1]


#: lidar file names georest reads (COPC is a LAZ laid out for reading by area)
LIDAR_EXTENSIONS = (".copc.laz", ".laz", ".las")
#: store options (endpoint_url, ...) for lidar files in a store, by href
_STORE_OPTIONS: dict = {}


def is_lidar(src) -> bool:
    """Whether ``src`` (a path or URL) is a lidar file georest reads."""
    if not isinstance(src, (str, os.PathLike)):
        return False
    import urllib.parse
    path = urllib.parse.urlsplit(str(src)).path.lower() if "://" in str(src) else str(src).lower()
    return path.endswith(LIDAR_EXTENSIONS)


def _is_3dep(href) -> bool:
    """A 3DEP tile in Planetary Computer's storage (signed to read)."""
    h = str(href).lower()
    return h.startswith("https://usgslidareuwest.blob.core.windows.net/") or "/usgs-3dep-copc/" in h


def _label_of(href) -> str:
    import urllib.parse
    name = (urllib.parse.urlsplit(str(href)).path if "://" in str(href) else str(href)).replace("\\", "/")
    name = name.rsplit("/", 1)[-1]
    for ext in LIDAR_EXTENSIONS:
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def _open_stream(href):
    """A seekable binary file for a lidar file: local, or in a store (by
    range requests through fsspec)."""
    from . import storage
    s = str(href)
    if "://" not in s:
        return open(s, "rb")
    fs = storage.filesystem(s, _STORE_OPTIONS.get(s))
    return fs.open(s if s.startswith(("http://", "https://")) else s.split("://", 1)[1], "rb")


def _header(href):
    """A lidar file's header (read from its first bytes)."""
    import laspy
    if _is_3dep(href):
        from .cloud import stac
        href = stac.sign(href, COLLECTION)
    with _open_stream(href) as stream:
        with laspy.open(stream) as f:
            return f.header


def files_table(files, storage_options=None):
    """Lidar files as the table :func:`find` gives for 3DEP: ``id``,
    ``datetime``, ``collection_label`` and ``href``. ``files`` is one path
    or URL, a list (one collection per file, named by the file), or
    ``{label: path or [paths]}`` (one collection per label: tiles of one
    flight, or years to compare)."""
    import pandas as pd
    if isinstance(files, (str, os.PathLike)):
        files = [files]
    groups = files.items() if isinstance(files, dict) else [(_label_of(f), [f]) for f in files]
    rows = []
    for label, hrefs in groups:
        if isinstance(hrefs, (str, os.PathLike)):
            hrefs = [hrefs]
        for h in hrefs:
            h = str(h)
            if "://" not in h and not os.path.exists(h):
                raise FileNotFoundError(f"No lidar file at {h}.")
            if storage_options:
                _STORE_OPTIONS[h] = dict(storage_options)
            rows.append({"id": _label_of(h), "datetime": None, "collection_label": str(label), "href": h})
    if not rows:
        raise ValueError("files: give at least one lidar file (COPC, LAZ or LAS).")
    return pd.DataFrame(rows, columns=["id", "datetime", "collection_label", "href"])


def bounds_of_files(files, storage_options=None):
    """``(west, south, east, north)`` in degrees covering lidar files, from
    their headers."""
    from rasterio.crs import CRS
    from rasterio.warp import transform_bounds
    table = files_table(files, storage_options)
    boxes = []
    for h in table["href"]:
        head = _header(h)
        wkt = _wkt_of(head)
        src = CRS.from_wkt(wkt) if wkt else CRS.from_epsg(4326)
        boxes.append(transform_bounds(src, "EPSG:4326", head.mins[0], head.mins[1], head.maxs[0], head.maxs[1],
                                      densify_pts=21))
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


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
    """A COPC reader for a tile, decompressing only what is used: a 3DEP
    tile signed; any other COPC file local, over https, or in a store; a
    plain LAZ or LAS file (no COPC index) read whole, once, by
    :class:`_WholeFile`."""
    import laspy
    from laspy import DecompressionSelection as D
    sel = D.XY_RETURNS_CHANNEL | D.Z | D.CLASSIFICATION | D.INTENSITY
    if _is_3dep(href):
        from .cloud import stac
        return laspy.CopcReader.open(stac.sign(href, COLLECTION), decompression_selection=sel)
    s = str(href)
    try:
        if s.startswith(("http://", "https://")) and s not in _STORE_OPTIONS:
            return laspy.CopcReader.open(s, decompression_selection=sel)
        return laspy.CopcReader(_open_stream(s), decompression_selection=sel)
    except laspy.errors.LaspyException as e:
        if "copc" not in str(e).lower():
            raise
        return _WholeFile(s)


#: Points decompressed at a time from a LAZ or LAS file with no COPC index.
WHOLE_FILE_CHUNK = 2_000_000


class _Points:
    """The fields of points read by area, as numpy arrays (what a COPC
    reader's query gives, for the fields used)."""
    FIELDS = ("x", "y", "z", "classification", "intensity", "return_number")

    def __init__(self, arrays):
        for k in self.FIELDS:
            setattr(self, k, arrays[k])

    def __len__(self):
        return len(self.x)


class _WholeFile:
    """A LAZ or LAS file with no COPC index (fetched once when it is not
    local), answered by area as a COPC reader is: each query decompresses
    the file WHOLE_FILE_CHUNK points at a time and keeps only the points in
    the area, so no file is ever held in memory whole."""

    def __init__(self, href):
        import laspy
        local = href
        if "://" in href:
            import hashlib as _h

            from . import storage
            root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
            local = os.path.join(root, "lidar", "files", _h.sha1(href.encode()).hexdigest()[:16] + "_" +
                                 _label_of(href) + os.path.splitext(href.split("?")[0])[1])
            if not os.path.exists(local):
                parent, _, name = href.rpartition("/")
                print(f"Lidar: {href} has no COPC index, so it is read whole (copied once to {local}).", flush=True)
                storage.Store(parent, _STORE_OPTIONS.get(href)).fetch(name, local)
        self.path = local
        with laspy.open(local) as f:
            self.header = f.header

    def query(self, bounds, resolution=None):
        import laspy
        import numpy as np
        kept = {k: [] for k in _Points.FIELDS}
        with laspy.open(self.path) as f:
            for chunk in f.chunk_iterator(WHOLE_FILE_CHUNK):
                x, y = np.asarray(chunk.x), np.asarray(chunk.y)
                inside = (x >= bounds.mins[0]) & (x <= bounds.maxs[0]) & (y >= bounds.mins[1]) & (y <= bounds.maxs[1])
                if inside.any():
                    for k in _Points.FIELDS:
                        kept[k].append(x[inside] if k == "x" else y[inside] if k == "y"
                                       else np.asarray(getattr(chunk, k))[inside])
        return _Points({k: np.concatenate(v) if v else np.zeros(0) for k, v in kept.items()})


#: a reader is reopened this long (seconds) before its signing token expires
TOKEN_MARGIN_S = 120


def _token_left(href):
    """Seconds until the signing token a reader of ``href`` opens with now
    expires (tokens are reused until near their expiry, so a new reader can
    get an old one)."""
    from .cloud import stac
    try:
        expiry = stac._token(stac._container(href))[1]
    except Exception:
        return float("inf")
    return float("inf") if expiry is None else expiry - stac._now()


def _reader(href):
    """(reader, lock) for a tile, kept open between reads: opening one costs
    a couple of seconds of header and hierarchy requests. Reopened after
    READER_TTL_S, or before its signing token expires."""
    with _READERS_LOCK:
        hit = _READERS.get(href)
        now = time.time()
        if hit is None or now - hit[2] > READER_TTL_S or now > hit[3]:
            # hit[3]: when its signing token runs out
            left = _token_left(href) if _is_3dep(href) else float("inf")
            hit = (_open_copc(href), threading.Lock(), now, now + left - TOKEN_MARGIN_S)
            _READERS[href] = hit
    return hit[0], hit[1]


def _refused(e):
    """Whether an error is storage refusing a read for its signature (a
    token that expired under an open reader)."""
    text = str(e)
    return "403" in text or "authenticate" in text.lower() or "AuthenticationFailed" in text


def _read_tile(href, bbox, crs, spacing):
    """:func:`_read_tile_once`, reopened and retried once when storage
    refuses the reader's signature."""
    try:
        return _read_tile_once(href, bbox, crs, spacing)
    except Exception as e:
        if not _refused(e):
            raise
        with _READERS_LOCK:
            _READERS.pop(href, None)
        return _read_tile_once(href, bbox, crs, spacing)


def _read_tile_once(href, bbox, crs, spacing):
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


def rasters(region=None, resolution=1.0, start=None, end=None, out=None, workers=4, verbose=True,
            max_cells=MAX_CELLS, files=None, storage_options=None) -> LidarFiles:
    """Lidar over ``region`` as rasters: one COG per collection with the
    :data:`PRODUCTS` as bands, on a UTM grid of ``resolution`` meters. The
    points are USGS 3DEP's, or ``files``: any COPC, LAZ or LAS files, local
    or in a store.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). With ``files``, defaults to
            the files' own extent.
        resolution: Cell size in meters. Points are read about half a cell
            apart, so 10 m over a county reads far fewer than 1 m over a
            hillside.
        start, end: Only collections flown in this window.
        out: A folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) for the rasters (default
            ``$GEOREST_CACHE/lidar``). Made once, then read.
        workers: Tiles read at once.
        verbose: Print what is read.
        max_cells: Refuse rasters with more cells than this.
        files: Lidar files instead of 3DEP: a path or URL (local,
            ``https://``, ``gs://``, ``s3://``, ``az://``), a list (one
            collection per file), or ``{label: path or [paths]}`` (one per
            label: a flight's tiles, or years to compare). COPC files are read
            by area; LAZ and LAS files with no COPC index are read whole.
        storage_options: Options for the stores ``files`` and ``out`` are in
            (``endpoint_url``, ...; see ``georest.storage``).

    Returns:
        :class:`LidarFiles`: ``{collection: COG}``; ``Map.addLayer`` /
        ``Map.addTimeLapse`` with ``{"bands": "height_above_ground", ...}``.
    """
    import numpy as np
    import pandas as pd
    import rasterio

    from . import storage
    from .weather import hrrr
    t0 = time.time()
    own = files is not None  # your own files, not 3DEP's (files is reused for the result below)
    if own:
        given = files_table(files, storage_options)
        bbox = hrrr.bounds_of(region) if region is not None else bounds_of_files(list(given["href"]),
                                                                                  storage_options)
    elif region is None:
        raise ValueError("rasters needs a region (for 3DEP lidar) or files (your own lidar files).")
    else:
        bbox = hrrr.bounds_of(region)
    crs = _utm(bbox)
    tr, shape = _grid(bbox, crs, resolution)
    if shape[0] * shape[1] > max_cells:
        raise ValueError(f"{shape[1]} x {shape[0]} cells at {resolution} m is more than max_cells "
                         f"({max_cells:,}); use a coarser resolution (points are read to match it, so it is "
                         f"faster too) or a smaller area.")
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    store = storage.Store(root if out is None else out, storage_options)
    tiles = given if own else find(bbox, start, end)
    if not len(tiles):
        raise ValueError(f"No 3DEP lidar over {tuple(round(v, 4) for v in bbox)} in Planetary Computer's "
                         f"{COLLECTION}.")
    sig = hashlib.sha1(",".join(f"{v:.5f}" for v in bbox).encode()).hexdigest()[:8]
    spacing = resolution / 2
    files, rows = LidarFiles(), []
    groups = (list(tiles.groupby("collection_label", sort=False)) if own
              else sorted(tiles.groupby("collection_label"), key=lambda g: str(g[1]["datetime"].min())))
    if verbose:
        print(f"Lidar: {len(tiles)} tile(s) in {len(groups)} collection(s); {shape[1]} x {shape[0]} cells at "
              f"{resolution} m, points read about {spacing:g} m apart")
    for label, group in groups:
        if own:
            # your own files: the name follows them too, so changed files make new rasters
            fsig = hashlib.sha1(",".join(group["href"]).encode()).hexdigest()[:8]
            name = f"lidar/{CACHE_VERSION}/{label}_{fsig}_{sig}_{resolution:g}m.tif"
        else:
            name = f"lidar/{CACHE_VERSION}/{label}_{sig}_{resolution:g}m.tif"
        n_points = None
        if not store.exists(name):
            started = time.time()
            # each tile is gridded as it arrives and let go: a flight's points are never all in memory
            grid = PointGrid(tr, shape)
            for pts in _each_tile(lambda h: _read_tile(h, bbox, crs, spacing), group["href"], workers):
                grid.add(pts)
                del pts
            n_points = grid.points
            if not n_points:
                if verbose:
                    print(f"  {label}: no points here (the catalog's footprint reaches the area, the data does not)")
                continue
            grids = grid.result()
            del grid
            # 3DEP's catalog has placed collections wrongly; your own files are where they say
            offset = None if own else _ground_offset(grids["ground"], tr, crs)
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


def tree_window(height):
    """The default search radius for a tree top, in meters: a crown's
    radius grows with the tree's height, about a tenth of it plus half a
    meter, kept to 1 to 6 m (so a 25 m pine looks 3 m around, a 60 m Sitka
    spruce 6 m)."""
    import numpy as np
    return np.clip(0.5 + 0.1 * np.asarray(height, "float64"), 1.0, 6.0)


class Trees:
    """Tree tops and crowns found by :func:`trees`.

    Attributes:
        tops: A ``pandas.DataFrame``, one row per tree: ``lon``, ``lat``,
            ``height_m`` (the tallest return at its top), ``crown_area_m2``,
            ``crown_diameter_m`` (the diameter of a circle of that area) and,
            when the ground is known, ``ground_m`` (its elevation).
        crowns: The crowns, a GeoJSON FeatureCollection of polygons with the
            same properties, for ``Map.addLayer``; their outlines at the
            ground's elevation when it is known.
        points: The tops, a GeoJSON FeatureCollection of points; at the top
            of each tree (ground plus height) when the ground is known, so a
            3D view draws them there.
    """

    def __init__(self, tops, crowns, points):
        self.tops, self.crowns, self.points = tops, crowns, points

    def __repr__(self):
        return f"<Trees: {len(self.tops)} trees>"


def _canopy_grid(source):
    """(canopy heights, ground elevations or None, transform, crs) from a
    lidar.rasters COG (its height_above_ground and ground bands), rasters'
    dict of them (the newest), or a ``(array, transform, crs)`` tuple."""
    import numpy as np
    if isinstance(source, tuple) and len(source) == 3:
        chm, transform, crs = source
        return np.asarray(chm, "float32"), None, transform, crs
    if isinstance(source, dict):
        source = list(source.values())[-1]
    import rasterio

    from .storage import open_raster
    try:
        with open_raster(source) as d:
            names = list(d.descriptions or ())
            if "height_above_ground" not in names:
                raise ValueError("no height_above_ground band")
            band = d.read(names.index("height_above_ground") + 1, masked=True)
            ground = None
            if "ground" in names:
                ground = np.ma.filled(d.read(names.index("ground") + 1, masked=True).astype("float32"), np.nan)
                if not np.isfinite(ground).any():
                    ground = None
            return np.ma.filled(band.astype("float32"), np.nan), ground, d.transform, d.crs
    except (rasterio.errors.RasterioIOError, ValueError) as e:
        raise ValueError(f"trees: a COG from lidar.rasters (with a height_above_ground band), its dict, or an "
                         f"(array, transform, crs) tuple; {source!r} gave: {e}") from None


def _flood(height, canopy, rows, cols):
    """Crowns: each top's label flooded down the canopy (``height``), the
    highest unlabeled cell next to a crown first (a marker-controlled
    watershed), through ``canopy`` cells only. 0 where no crown."""
    import heapq

    import numpy as np
    h, w = height.shape
    labels = np.zeros((h, w), "int32")
    hv = height.ravel().tolist()
    ok = canopy.ravel().tolist()
    lab = labels.ravel()
    heap = []
    for i, (r, c) in enumerate(zip(rows.tolist(), cols.tolist())):
        lab[r * w + c] = i + 1
        heap.append((-hv[r * w + c], r * w + c))
    heapq.heapify(heap)
    steps = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    while heap:
        _, k = heapq.heappop(heap)
        r, c = divmod(k, w)
        v = lab[k]
        for dr, dc in steps:
            rr, cc = r + dr, c + dc
            if 0 <= rr < h and 0 <= cc < w:
                j = rr * w + cc
                if ok[j] and not lab[j]:
                    lab[j] = v
                    heapq.heappush(heap, (-hv[j], j))
    return labels


def _find_trees(chm, cell, min_height, window):
    """:func:`trees`' two steps on a canopy height grid (meters, no NaN) of
    ``cell`` meters: the tops' rows, columns and heights, and the crowns'
    labels (0 where no crown; top i's crown is i + 1)."""
    import numpy as np
    from scipy import ndimage
    k = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], "float32") / 16
    smooth = ndimage.convolve(chm, k, mode="nearest")
    # the radius each cell looks around, in half-meter steps, and the
    # highest smoothed canopy within each radius used
    radius = np.round(np.asarray(window(smooth), "float64") * 2) / 2
    if radius.ndim == 0:
        radius = np.full(chm.shape, float(radius))
    top = np.zeros(chm.shape, bool)
    canopy = smooth >= min_height
    for r in np.unique(radius[canopy]):
        n = max(1, int(np.ceil(r / cell)))
        yy, xx = np.mgrid[-n:n + 1, -n:n + 1]
        disk = np.hypot(xx, yy) * cell <= r
        here = canopy & (radius == r)
        top |= here & (smooth >= ndimage.maximum_filter(smooth, footprint=disk, mode="constant", cval=0) - 1e-6)
    # a flat top is several equal cells: one tree, at its middle
    groups, n_tops = ndimage.label(top, np.ones((3, 3)))
    if n_tops:
        rows, cols = np.array(ndimage.center_of_mass(top, groups, range(1, n_tops + 1))).round().astype(int).T
    else:
        rows = cols = np.zeros(0, int)
    # each top's height: the tallest return around it (the smoothing lowers a peak)
    tallest = ndimage.maximum_filter(chm, size=3)
    heights = tallest[rows, cols] if n_tops else np.zeros(0)
    keep = heights >= min_height
    rows, cols, heights = rows[keep], cols[keep], heights[keep]
    # crowns: flood down from the tops over the inverted canopy
    labels = _flood(smooth, chm >= min_height, rows, cols)
    return rows, cols, heights, labels


def trees(source, min_height=2.0, window=tree_window):
    """Tree tops and crowns from a canopy height model: the lidar's height
    above ground on a grid (``lidar.rasters``).

    The usual simple method, in two steps:

    - **Tops**: the canopy is smoothed (3x3, 1-2-1 each way, so a branch is
      not a tree), and a cell is a tree top when it is the highest within a
      circle of radius ``window(height)`` meters: a circular window that
      grows with the tree, since taller trees have wider crowns (Popescu and
      Wynne, 2004). Cells under ``min_height`` are not trees; a flat top
      counts once.
    - **Crowns**: each top's crown is the canopy that drains to it, flooding
      down from the tops (a marker-controlled watershed), stopping at
      ``min_height`` and where two crowns meet.

    It suits conifers with clear tops best; broad, interlocking crowns
    (big-leaf maples, oaks) are often split or merged, and trees under
    others' crowns are not seen at all. Check it against NAIP.

    Args:
        source: A COG from :func:`rasters` (its ``height_above_ground``
            band), the dict ``rasters`` returns (the newest collection), or
            ``(heights, transform, crs)``: a 2D array in meters, its affine
            transform and CRS (meters).
        min_height: Lowest tree, meters.
        window: The search radius in meters for a top of a given height (a
            function of an array of heights); :func:`tree_window` by default.

    Returns:
        :class:`Trees`: ``tops`` (a DataFrame), ``crowns`` and ``points``
        (GeoJSON).
    """
    import numpy as np
    import pandas as pd
    import rasterio.features
    import rasterio.warp
    from scipy import ndimage

    chm, ground, transform, crs = _canopy_grid(source)
    if ground is not None:  # every cell a ground elevation, for the 3D coordinates
        ground = np.where(np.isfinite(ground), ground, np.nanmedian(ground))
    chm = np.where(np.isfinite(chm), chm, 0).astype("float32")
    cell = abs(transform.a)
    rows, cols, heights, labels = _find_trees(chm, cell, min_height, window)
    areas = np.bincount(labels.ravel(), minlength=len(rows) + 1)[1:] * cell * cell
    xs, ys = rasterio.transform.xy(transform, rows, cols) if len(rows) else ([], [])
    lon, lat = rasterio.warp.transform(crs, "EPSG:4326", list(np.atleast_1d(xs)), list(np.atleast_1d(ys))) \
        if len(rows) else ([], [])
    tops = pd.DataFrame({"lon": np.round(lon, 7), "lat": np.round(lat, 7), "height_m": np.round(heights, 2),
                         "crown_area_m2": np.round(areas, 1),
                         "crown_diameter_m": np.round(2 * np.sqrt(areas / np.pi), 2)})
    if ground is not None:
        tops["ground_m"] = np.round(ground[rows, cols], 2) if len(rows) else []

    def ground_at(x, y):  # a CRS position's ground elevation (its cell's)
        c, r = ~transform * (x, y)
        return float(ground[min(max(int(r), 0), ground.shape[0] - 1), min(max(int(c), 0), ground.shape[1] - 1)])

    def on_ground(geom):  # the crown's outline at the ground's elevation, in degrees
        out = rasterio.warp.transform_geom(crs, "EPSG:4326", geom)
        if ground is None:
            return out
        def rings(src, dst):
            return [[[*d[:2], round(ground_at(*s_[:2]), 2)] for s_, d in zip(rs, rd)] for rs, rd in zip(src, dst)]
        if geom["type"] == "Polygon":
            out["coordinates"] = rings(geom["coordinates"], out["coordinates"])
        else:
            out["coordinates"] = [rings(ps, pd_) for ps, pd_ in zip(geom["coordinates"], out["coordinates"])]
        return out
    props = lambda i: {"tree": i + 1, "height_m": float(tops["height_m"][i]),  # noqa: E731
                       "crown_area_m2": float(tops["crown_area_m2"][i]),
                       "crown_diameter_m": float(tops["crown_diameter_m"][i])}
    shapes = {}
    for geom, v in rasterio.features.shapes(labels, mask=labels > 0, transform=transform):
        shapes.setdefault(int(v), []).append(geom["coordinates"])
    crowns = []
    for v, polys in sorted(shapes.items()):
        geom = {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
        crowns.append({"type": "Feature", "geometry": on_ground(geom), "properties": props(v - 1)})
    # a top's point at the top of its tree, when the ground is known
    top_z = (lambda i: [round(float(tops["ground_m"][i] + tops["height_m"][i]), 2)]) if ground is not None         else (lambda i: [])
    points = [{"type": "Feature", "geometry": {"type": "Point",
                                               "coordinates": [float(tops["lon"][i]), float(tops["lat"][i]), *top_z(i)]},
               "properties": props(i)} for i in range(len(tops))]
    return Trees(tops, {"type": "FeatureCollection", "features": crowns}, {"type": "FeatureCollection", "features": points})


#: the home ignition zones (NFPA's and CAL FIRE's): 0-5, 5-30 and 30-100 ft
#: from a structure, with their outer edges in meters
HOME_ZONES = (("0-5 ft", 1.524), ("5-30 ft", 9.144), ("30-100 ft", 30.48))


class Zones:
    """What :func:`home_ignition_zones` measured.

    Attributes:
        table: A ``pandas.DataFrame``, one row per structure: its own
            properties, ``nearest_tree_m``, and for each zone k (0, 1, 2):
            ``cover_k`` (the share of the zone under canopy), ``tallest_k``
            (meters) and, when points were given, ``ladder_k``.
        rings: The zones as GeoJSON polygons, one per structure and zone,
            with ``zone``, ``canopy_cover``, ``tallest_m`` and ``ladder``.
        structures: The structures as given, with ``nearest_tree_m`` and the
            zones' measures added to their properties.
    """

    def __init__(self, table, rings, structures):
        self.table, self.rings, self.structures = table, rings, structures

    def __repr__(self):
        return f"<Zones: {len(self.table)} structures>"


def home_ignition_zones(source, structures, points=None, min_height=2.0, ladder=(1.0, 4.0)):
    """The vegetation around each structure, zone by zone: what wildfire
    defensible-space guidance asks about, measured from lidar.

    For each structure and each home ignition zone (:data:`HOME_ZONES`: 0-5,
    5-30 and 30-100 ft from its walls):

    - **canopy cover**: the share of the zone under tree crowns at least
      ``min_height`` meters tall (found as :func:`trees` finds them), the
      roofs taken out: footprints, and eaves (within 2 m of a footprint, at
      its roof's height within 1.5 m);
    - **tallest**: the tallest vegetation in the zone, meters;
    - **ladder fuels** (with ``points``): of the returns over ``ladder[0]``
      meters, the share under ``ladder[1]``: shrubs and low branches that
      carry a ground fire up into the crowns;

    and the distance from its walls to the nearest tree. Structures are not
    vegetation: every footprint, to each cell it touches, is left out, so a
    neighbor's roof does not count as canopy. The measures are what
    they are; what counts as too much depends on the guidance followed.

    Args:
        source: A COG from :func:`rasters` (its ``height_above_ground``
            band), the dict ``rasters`` returns, or ``(heights, transform,
            crs)``.
        structures: GeoJSON polygons in degrees (a FeatureCollection), such
            as building footprints from FEMA's USA Structures.
        points: A :class:`LidarPoints` over the area, for ladder fuels.
        min_height: The lowest vegetation counted as canopy, meters.
        ladder: The ladder fuel layer's bottom and top, meters.

    Returns:
        :class:`Zones`: ``table`` (a DataFrame), ``rings`` and
        ``structures`` (GeoJSON).
    """
    import copy

    import numpy as np
    import pandas as pd
    import rasterio.features
    import rasterio.warp
    from rasterio.windows import Window, transform as window_transform
    from scipy import ndimage

    chm, _, transform, crs = _canopy_grid(source)
    chm = np.where(np.isfinite(chm), chm, 0).astype("float32")
    cell = abs(transform.a)
    feats = structures["features"] if structures.get("type") == "FeatureCollection" else [structures]
    geoms = [rasterio.warp.transform_geom("EPSG:4326", crs, f["geometry"]) for f in feats]
    built = rasterio.features.rasterize([(g, i + 1) for i, g in enumerate(geoms)], out_shape=chm.shape,
                                        transform=transform, fill=0, all_touched=True, dtype="int32") \
        if geoms else np.zeros(chm.shape, "int32")
    # vegetation: the crowns of trees (lidar.trees' method), with the roofs
    # taken out first: the footprints, and their eaves (cells within 2 m of a
    # footprint at its roof's height, within 1.5 m: eaves past the walls,
    # footprints drawn small). A tree beside a house stands over its roof;
    # its branches at roof height by the wall go with the eaves, so zone 0
    # errs low, not high.
    footprints = built > 0
    roofs = footprints
    ids = np.arange(1, len(geoms) + 1)
    roof_h = np.concatenate([[np.nan], ndimage.median(chm, built, ids) if len(ids) else []])
    near = ndimage.grey_dilation(built, size=(2 * int(np.ceil(2 / cell)) + 1,) * 2)
    eaves = (near > 0) & ~roofs & (np.abs(chm - roof_h[near]) <= 1.5)
    roofs = roofs | eaves
    rows_t, cols_t, _, crowns = _find_trees(np.where(roofs, 0, chm).astype("float32"), cell, min_height, tree_window)
    keep_ids = np.ones(len(rows_t) + 1, bool)
    keep_ids[0] = False
    tree = keep_ids[crowns] & ~roofs

    above = low = None
    if points is not None:  # returns per cell over the ladder's bottom, and within it
        w, s, e, n = rasterio.warp.transform_bounds(crs, "EPSG:4326", *rasterio.transform.array_bounds(*chm.shape, transform))
        pts = _points_in(points, (w, s, e, n), max(MIN_SPACING, cell / 2))
        xs, ys = rasterio.warp.transform("EPSG:4326", crs, list(np.asarray(pts["x"])), list(np.asarray(pts["y"])))
        c, r = ~transform * (np.asarray(xs), np.asarray(ys))
        c, r = np.floor(c).astype(int), np.floor(r).astype(int)
        hag = np.asarray(pts["hag"])
        inside = (r >= 0) & (r < chm.shape[0]) & (c >= 0) & (c < chm.shape[1]) & (hag > ladder[0])
        flat = r[inside] * chm.shape[1] + c[inside]
        above = np.bincount(flat, minlength=chm.size).reshape(chm.shape)
        low = np.bincount(flat[hag[inside] < ladder[1]], minlength=chm.size).reshape(chm.shape)

    pad = int(np.ceil(HOME_ZONES[-1][1] / cell)) + 1
    rows, rings = [], []
    out_structures = copy.deepcopy(structures if structures.get("type") == "FeatureCollection"
                                   else {"type": "FeatureCollection", "features": [structures]})
    for i, f in enumerate(feats):
        rr, cc = np.nonzero(built == i + 1)
        row = dict(f.get("properties") or {})
        if not len(rr):  # outside the grid
            rows.append(row)
            continue
        r0, r1 = max(rr.min() - pad, 0), min(rr.max() + pad + 1, chm.shape[0])
        c0, c1 = max(cc.min() - pad, 0), min(cc.max() + pad + 1, chm.shape[1])
        sl = (slice(r0, r1), slice(c0, c1))
        mine = built[sl] == i + 1
        dist = ndimage.distance_transform_edt(~mine, sampling=cell)  # from its walls, meters
        trees = tree[sl]
        row["nearest_tree_m"] = round(float(dist[trees].min()), 2) if trees.any() else float("nan")
        wt = window_transform(Window(c0, r0, c1 - c0, r1 - r0), transform)
        lo = 0.0
        for k, (name, hi) in enumerate(HOME_ZONES):
            zone = (dist > lo) & (dist <= hi) & ~footprints[sl]  # eaves are in it, as ground
            cover = float(trees[zone].mean()) if zone.any() else float("nan")
            tallest = float(chm[sl][zone & trees].max()) if (zone & trees).any() else 0.0
            lad = float("nan")
            if above is not None:
                a = int(above[sl][zone].sum())
                lad = float(low[sl][zone].sum()) / a if a else float("nan")
            row[f"cover_{k}"] = round(cover, 4)
            row[f"tallest_{k}"] = round(tallest, 2)
            if above is not None:
                row[f"ladder_{k}"] = round(lad, 4) if lad == lad else lad
            props = {**(f.get("properties") or {}), "zone": name, "canopy_cover": round(cover, 4),
                     "tallest_m": round(tallest, 2), **({"ladder": None if lad != lad else round(lad, 4)} if above is not None else {})}
            for geom, v in rasterio.features.shapes(zone.astype("uint8"), mask=zone, transform=wt):
                rings.append({"type": "Feature", "geometry": rasterio.warp.transform_geom(crs, "EPSG:4326", geom),
                              "properties": props})
            lo = hi
        out_structures["features"][i]["properties"] = {
            **(f.get("properties") or {}), **{k: (None if isinstance(v, float) and v != v else v)
                                               for k, v in row.items() if k not in (f.get("properties") or {})}}
        rows.append(row)
    table = pd.DataFrame(rows)
    return Zones(table, {"type": "FeatureCollection", "features": rings}, out_structures)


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


def _each_tile(fn, hrefs, workers):
    """``fn`` over the tiles, yielded as each is done, with at most
    ``workers`` read at once and none read ahead of what is used; one after
    another when Python refuses new threads."""
    hrefs = list(hrefs)
    try:
        ex = concurrent.futures.ThreadPoolExecutor(workers)
    except RuntimeError as e:
        if "shutdown" not in str(e):
            raise
        ex = None
    if ex is None:
        for h in hrefs:
            yield fn(h)
        return
    try:
        pending, todo = set(), iter(hrefs)
        try:
            for h in todo:
                pending.add(ex.submit(fn, h))
                if len(pending) >= workers:
                    break
        except RuntimeError as e:  # no new threads now: the rest one after another
            if "shutdown" not in str(e):
                raise
            for f in pending:
                yield f.result()
            for h in todo:
                yield fn(h)
            return
        while pending:
            done, pending = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
            f = done.pop()
            pending |= done  # the others are handed over one at a time too
            result = f.result()
            del f, done
            yield result  # used, then let go, before the next tile is read
            del result
            h = next(todo, None)
            if h is not None:
                pending.add(ex.submit(fn, h))
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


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
    cell. Under each point the ground is interpolated between the four
    nearest cells' centers (bilinear), so it follows a slope instead of
    stepping cell to cell. Returns ``(heights, what the ground was)``."""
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
        # where in its cell the ground returns fall, on average (cells from
        # the center: -0.5 to 0.5), to move each cell's mean to its center
        # along the slope; else a slope biases the cells
        ox = np.bincount(flat[ground], (lon[ground] - lon.min()) / dx - col[ground] - 0.5, minlength=grid.size)
        oy = np.bincount(flat[ground], (lat[ground] - lat.min()) / dy - row[ground] - 0.5, minlength=grid.size)
        ox, oy = ox / np.maximum(count, 1), oy / np.maximum(count, 1)
        what = "ground returns"
    else:
        lows = np.full(grid.size, np.inf)
        np.minimum.at(lows, flat, z)
        grid = np.where(np.isfinite(lows), lows, np.nan)
        ox = oy = np.zeros(grid.size)
        what = "lowest points"
    grid = _fill_gaps(grid.reshape(shape))
    if shape[0] > 1 and shape[1] > 1:
        gy, gx = np.gradient(grid)  # meters of rise per cell
        grid = grid - gx * ox.reshape(shape) - gy * oy.reshape(shape)
    # bilinear between cell centers, carried on along the slope past the
    # edge cells' centers
    fx = (lon - lon.min()) / dx - 0.5
    fy = (lat - lat.min()) / dy - 0.5
    x0 = np.clip(np.floor(fx).astype(int), 0, max(shape[1] - 2, 0))
    y0 = np.clip(np.floor(fy).astype(int), 0, max(shape[0] - 2, 0))
    x1 = np.minimum(x0 + 1, shape[1] - 1)
    y1 = np.minimum(y0 + 1, shape[0] - 1)
    tx, ty = fx - x0, fy - y0
    under = (grid[y0, x0] * (1 - tx) * (1 - ty) + grid[y0, x1] * tx * (1 - ty)
             + grid[y1, x0] * (1 - tx) * ty + grid[y1, x1] * tx * ty)
    return (z - under).astype("float32"), what


class LidarPoints:
    """One lidar collection's points over an area, for the map: the view
    server reads the points of each view the map asks for (:meth:`read`),
    at a level of detail that keeps to a point budget.

    Args:
        region: The area (``[west, south, east, north]`` or GeoJSON); with
            ``files``, defaults to their extent.
        start, end: Only collections flown in this window.
        collection: Which collection (a ``collection_label`` of
            :func:`find`); default the newest.
        files: Your own lidar files instead of 3DEP (see :func:`rasters`).
        storage_options: Options for the store they are in.
    """

    def __init__(self, region=None, start=None, end=None, collection=None, files=None, storage_options=None):
        from .weather.hrrr import bounds_of
        if files is not None:
            tiles = files_table(files, storage_options)
            self.bbox = tuple(bounds_of(region)) if region is not None else bounds_of_files(
                list(tiles["href"]), storage_options)
            labels = list(dict.fromkeys(tiles["collection_label"]))
            self.collection = collection if collection is not None else labels[-1]
            if self.collection not in labels:
                raise ValueError(f"No collection {collection!r} in these files; there are {', '.join(labels)}.")
            self.tiles = tiles[tiles["collection_label"] == self.collection].reset_index(drop=True)
            return
        if region is None:
            raise ValueError("LidarPoints needs a region (for 3DEP lidar) or files (your own lidar files).")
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

    def column(self, lon, lat, radius=5.0):
        """Every point within ``radius`` meters of (lon, lat), at full
        density: the Query tool's answer. A dict with the side view's points
        (``d``: meters east of the spot), the profile by height above
        ground, and a summary (heights, canopy cover, ground, classes)."""
        import numpy as np
        radius = float(radius)
        reach = radius + max(10.0, 2 * radius)  # ground around it, for heights above ground
        dlat = reach / 110_540
        dlon = reach / (111_320 * max(math.cos(math.radians(lat)), 1e-6))
        pts = _points_in(self, (lon - dlon, lat - dlat, lon + dlon, lat + dlat), MIN_SPACING)
        dx, dy = _meters(pts["x"], pts["y"], lon, lat)
        inside = dx ** 2 + dy ** 2 <= radius ** 2
        out = _profile({k: v[inside] for k, v in pts.items()}, np.asarray(dx)[inside],
                       (np.asarray(dx)[inside], np.asarray(dy)[inside]))
        return {**out, "lon": lon, "lat": lat, "radius_m": radius}

    def within(self, geometry, max_points=500_000):
        """The points inside a polygon (GeoJSON), thinned evenly to about
        ``max_points``: Chart area's answer. As :meth:`column`, with the side
        view along the polygon's longer side (``d`` from its west or south
        edge), the area, and a heatmap of point counts by distance and height
        above ground."""
        import numpy as np
        rings = _rings(geometry)
        xs = [x for r in rings for x, _ in r]
        ys = [y for r in rings for _, y in r]
        box = (max(min(xs), self.bbox[0]), max(min(ys), self.bbox[1]), min(max(xs), self.bbox[2]), min(max(ys), self.bbox[3]))
        lon0, lat0 = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        area = 0.0
        for ring in rings:
            mx, my = _meters([p[0] for p in ring], [p[1] for p in ring], lon0, lat0)
            area += abs(float(np.dot(mx, np.roll(my, -1)) - np.dot(my, np.roll(mx, -1)))) / 2
        spacing = max(MIN_SPACING, (area / max_points) ** 0.5)
        if box[2] <= box[0] or box[3] <= box[1]:
            pts = {k: np.zeros(0) for k in ("x", "y", "z", "hag", "classification", "intensity", "return_number")}
        else:
            pts = _points_in(self, box, spacing * POINT_READ_FACTOR)
            inside = _inside(pts["x"], pts["y"], rings)
            pts = {k: v[inside] for k, v in pts.items()}
        wide, tall = _meters([min(xs), max(xs)], [min(ys), max(ys)], min(xs), min(ys))
        ex, ny = _meters(pts["x"], pts["y"], min(xs), min(ys))
        d = np.asarray(ex if wide[1] >= tall[1] else ny, "float64")
        out = _profile(pts, d, (ex, ny))
        out["canopy"] = _canopy_heights(np.asarray(ex, "float64"), np.asarray(ny, "float64"), pts["hag"],
                                        max(1.0, 2 * spacing * POINT_READ_FACTOR))
        return {**out, "area_m2": round(area, 1), "axis": "east" if wide[1] >= tall[1] else "north"}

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
        # per source: two campaigns over one box are different points
        key = (tuple(self.tiles["href"]), tuple(round(v, 6) for v in box), max_points)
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
# ---------------------------------------------------------------- query and chart area

#: ASPRS class names, for query and chart summaries (the viewer's legend has the same)
CLASS_NAMES = {0: "Never classified", 1: "Unclassified", 2: "Ground", 3: "Low vegetation", 4: "Medium vegetation",
               5: "High vegetation", 6: "Building", 7: "Low noise", 9: "Water", 10: "Rail", 11: "Road surface",
               13: "Wire guard", 14: "Wire conductor", 15: "Transmission tower", 17: "Bridge deck", 18: "High noise"}
#: the most points a query or chart sends for its side view (the summaries use them all)
CHART_POINTS = 20_000
#: a first return this far above the ground counts as canopy (the usual 2 m)
CANOPY_M = 2.0


def _meters(lon, lat, lon0, lat0):
    """East and north offsets from (lon0, lat0), in meters."""
    import numpy as np
    return ((np.asarray(lon) - lon0) * 111_320 * math.cos(math.radians(lat0)),
            (np.asarray(lat) - lat0) * 110_540)


def _rings(geometry):
    """A GeoJSON Polygon's or MultiPolygon's rings (a Feature's geometry
    too, and every polygon of a FeatureCollection, as an uploaded area is)."""
    if isinstance(geometry, dict) and geometry.get("type") == "FeatureCollection":
        return [r for f in geometry.get("features") or [] for r in _rings(f)]
    g = geometry.get("geometry", geometry) if isinstance(geometry, dict) else geometry
    if not isinstance(g, dict) or g.get("type") not in ("Polygon", "MultiPolygon"):
        raise ValueError("geometry: a GeoJSON Polygon or MultiPolygon")
    polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
    return [[(float(x), float(y)) for x, y, *_ in ring] for poly in polys for ring in poly]


def _inside(x, y, rings):
    """Which points fall inside the rings (even-odd, so holes are left out)."""
    import numpy as np
    x, y = np.asarray(x), np.asarray(y)
    out = np.zeros(len(x), bool)
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            crosses = (y1 > y) != (y2 > y)
            with np.errstate(divide="ignore", invalid="ignore"):
                at = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            out ^= crosses & (x < at)
    return out


def _height_bins(hag):
    """Height above ground bins: half a meter for low cover, a meter above 10 m."""
    import numpy as np
    step = 0.5 if (len(hag) and np.nanmax(hag) <= 10) else 1.0
    lo = math.floor(np.nanmin(hag) / step) * step if len(hag) else 0.0
    hi = math.floor(np.nanmax(hag) / step) * step + step if len(hag) else step
    return np.arange(lo, hi + step / 2, step), step


def _profile(pts, d, en):
    """What query and chart area show for some points: the side view
    (distance ``d`` along it, elevation, height above ground, class,
    intensity, return number; ``en``, meters east and north, for a 3D view;
    lon and lat, for colors from another layer), counts by height above
    ground (per class), and summary numbers."""
    import numpy as np
    hag, z, cls = pts["hag"], pts["z"], pts["classification"]
    n = int(len(z))
    names = np.array([CLASS_NAMES.get(int(c), f"Class {int(c)}") for c in cls]) if n else np.array([], str)
    edges, step = _height_bins(hag)
    which = np.clip(((hag - edges[0]) / step).astype(int), 0, len(edges) - 2) if n else np.zeros(0, int)
    centers = edges[:-1] + step / 2
    by_class = {str(c): np.bincount(which[names == c], minlength=len(centers)).tolist() for c in sorted(set(names))}
    first = pts["return_number"] == 1
    canopy = first & (hag > CANOPY_M)
    high = hag[hag > CANOPY_M]
    ground = z[cls == 2] if (cls == 2).any() else z[hag <= np.percentile(hag, 5)] if n else z
    pick = np.sort(np.random.default_rng(0).choice(n, CHART_POINTS, replace=False)) if n > CHART_POINTS else slice(None)
    r2 = lambda a: [round(float(v), 2) for v in a]  # noqa: E731
    return {
        "n": n,
        "points": {"d": r2(d[pick]), "z": r2(z[pick]), "hag": r2(hag[pick]),
                   "classification": [int(c) for c in cls[pick]], "intensity": [int(v) for v in pts["intensity"][pick]],
                   "return_number": [int(v) for v in pts["return_number"][pick]],
                   "e": r2(np.asarray(en[0])[pick]), "n": r2(np.asarray(en[1])[pick]),
                   "lon": [round(float(v), 7) for v in pts["x"][pick]], "lat": [round(float(v), 7) for v in pts["y"][pick]]},
        "profile": {"height_m": r2(centers), "count": np.bincount(which, minlength=len(centers)).tolist(),
                    "by_class": by_class},
        "summary": {
            "points": n,
            "first_returns": int(first.sum()),
            "max_height_m": round(float(hag.max()), 2) if n else None,
            "mean_height_m": round(float(high.mean()), 2) if len(high) else None,
            "p95_height_m": round(float(np.percentile(high, 95)), 2) if len(high) else None,
            "canopy_cover": round(float(canopy.sum() / first.sum()), 4) if first.any() else None,
            "ground_elevation_m": round(float(np.median(ground)), 2) if len(ground) else None,
            "classes": {str(k): int(v) for k, v in zip(*np.unique(names, return_counts=True))} if n else {},
        },
    }


def _canopy_heights(x, y, hag, cell):
    """The percent of an area by canopy height: each ``cell`` (meters) of
    the points' x, y (meters) takes its tallest return above ground, as a
    canopy height model does; cells with no points are left out."""
    import numpy as np
    if not len(hag):
        return {"cell_m": cell, "height_m": [], "percent": []}
    ix = np.floor((x - x.min()) / cell).astype(np.int64)
    iy = np.floor((y - y.min()) / cell).astype(np.int64)
    flat = iy * (int(ix.max()) + 1) + ix
    tops = np.full(int(flat.max()) + 1, -np.inf)
    np.maximum.at(tops, flat, np.asarray(hag, "float64"))
    tops = np.clip(tops[np.isfinite(tops)], 0, None)
    edges, step = _height_bins(tops)
    counts = np.bincount(np.clip(((tops - edges[0]) / step).astype(int), 0, len(edges) - 2), minlength=len(edges) - 1)
    return {"cell_m": round(float(cell), 2), "height_m": [round(float(v), 2) for v in edges[:-1] + step / 2],
            "percent": [round(float(v), 3) for v in counts / len(tops) * 100]}


def _points_in(src, box, spacing):
    """``src``'s points in ``box`` (degrees), noise left out, each with its
    height above ground (from every point read, ground cells a few spacings
    across)."""
    import numpy as np
    parts = _map_tiles(lambda h: _read_tile(h, box, "EPSG:4326", spacing), src.tiles["href"], 4)
    pts = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    keep = ~np.isin(pts["classification"], NOISE_CLASSES)
    pts = {k: np.asarray(v)[keep] for k, v in pts.items()}
    pts["z"] = pts["z"].astype("float64")
    pts["hag"], _ = _height_above_ground(pts["x"], pts["y"], pts["z"], pts["classification"], max(2.0, 3 * spacing))
    return pts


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


def surface_tile(points, z, x, y, size=256, band="surface"):
    """The lidar's surface model (``band`` "surface": the highest return in
    each cell: tree tops, roofs, open ground) or its bare-earth model
    ("ground": the ground returns, gaps filled) on web map tile ``z/x/y``,
    in meters, NaN where there is no lidar."""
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
            img = r.tile(x, y, z, tilesize=size, indexes=PRODUCTS.index(band) + 1, resampling_method="bilinear")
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
