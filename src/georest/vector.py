"""Vector data in any format, read in place from anywhere.

One reader (GDAL, through pyogrio) for every vector format georest meets:

- cloud-native: GeoParquet (with its bbox covering, so a view reads only the
  row groups it needs), FlatGeobuf (its spatial index), GeoArrow (Arrow
  IPC files);
- files: GeoPackage, Shapefile (``.shp``, or a ``.zip`` holding one),
  GeoJSON and GeoJSON sequences, KML and KMZ, GPX, CSV with coordinate or
  WKT columns;
- vector tile archives: PMTiles (read by range from any store) and MBTiles,
  their features at the archive's deepest zoom (``georest.tilearchive``);
- services: OGC API Features (``"OAPIF:https://.../collections/<id>"``, or a
  URL ending in ``/collections/<id>``) and WFS (``"WFS:https://..."``).

Anywhere: a local path, ``https://``, ``gs://``, ``s3://`` (and
S3-compatible stores), ``az://``, read by range where the format allows it,
with the store's own sign-in (``georest.storage``).

``Map.addLayer`` takes any of these: a small layer goes to the map whole
(as GeoJSON does); a large one is served by the local view server one view
at a time, as an ArcGIS feature layer would be, so it draws, answers Query
and charts at any size.

Example::

    from georest import vector
    from georest.cloud import sourcecoop

    # the Netherlands' crop fields as GeoParquet, found on Source Cooperative
    found = sourcecoop.search("BRP crop field boundaries netherlands").iloc[0]
    fields = vector.open_vector(sourcecoop.files(found["id"], "*.parquet")["url"].iloc[0])
    fields.info()["count"]
    utrecht = (5.0, 52.0, 5.2, 52.1)
    big = fields.read(bbox=utrecht, where="area > 5")             # hectares
    vector.write_vector(big, "gs://my-bucket/utrecht_fields.fgb")    # to your own bucket

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
import threading
import time
import urllib.parse
from typing import Any

from . import storage

__all__ = ["VectorSource", "open_vector", "read_vector", "write_vector", "is_vector", "ogc_collections", "EXTENSIONS",
           "WRITERS",
           "SMALL_FEATURES"]

#: file extensions read as vectors, and what each is
EXTENSIONS = {
    ".parquet": "GeoParquet", ".geoparquet": "GeoParquet", ".fgb": "FlatGeobuf", ".gpkg": "GeoPackage",
    ".shp": "Shapefile", ".zip": "a zipped Shapefile (or other vector files)", ".geojson": "GeoJSON",
    ".json": "GeoJSON", ".geojsonl": "GeoJSON sequence", ".geojsons": "GeoJSON sequence",
    ".ndgeojson": "GeoJSON sequence", ".kml": "KML", ".kmz": "KMZ", ".gpx": "GPX", ".csv": "CSV",
    ".arrow": "GeoArrow (Arrow IPC)", ".arrows": "GeoArrow (Arrow IPC stream)", ".feather": "GeoArrow (Feather)",
    ".gml": "GML", ".gdb": "a File Geodatabase", ".tab": "MapInfo",
    ".pmtiles": "PMTiles (vector tiles)", ".mbtiles": "MBTiles (vector tiles)",
}

#: tile archives: vectors only when their tiles are (georest.tilearchive says)
_ARCHIVES = (".pmtiles", ".mbtiles")
#: text formats that are UTF-8 (by their specifications, or by convention for CSV)
_UTF8 = (".csv", ".geojson", ".json", ".geojsonl", ".geojsons", ".ndgeojson", ".kml", ".kmz", ".gpx")
#: a vector tile archive at most this large (its tiles) is counted feature by feature
SMALL_ARCHIVE_BYTES = 20_000_000


def _archive_bytes(archive, src) -> float:
    """How many bytes of tiles an archive holds (infinite when unknown)."""
    header = getattr(archive, "_header", None)
    if isinstance(header, dict) and header.get("tile_data_length") is not None:
        return float(header["tile_data_length"])
    s = _strip_hint(str(src))
    if "://" not in s and os.path.exists(s):
        return float(os.path.getsize(s))
    return float("inf")

#: writers by extension: GDAL driver and pyogrio options
WRITERS = {
    ".parquet": ("Parquet", {}), ".geoparquet": ("Parquet", {}), ".fgb": ("FlatGeobuf", {}),
    ".gpkg": ("GPKG", {}), ".geojson": ("GeoJSON", {}), ".json": ("GeoJSON", {}),
    ".geojsonl": ("GeoJSONSeq", {}), ".shp": ("ESRI Shapefile", {}), ".kml": ("KML", {}), ".csv": ("CSV", {}),
    ".arrow": ("Arrow", {}), ".feather": ("Arrow", {}),
}

#: formats with no partial reads: a remote one is fetched once and read locally
WHOLE_FILE = (".csv", ".kml", ".kmz", ".gpx", ".geojson", ".json", ".geojsonl", ".geojsons", ".ndgeojson", ".gml",
              ".zip")


def _cached_copy(src: str, ext: str, storage_options=None) -> str:
    """A local copy of a remote file (fetched once per URL, kept in
    $GEOREST_CACHE/vector)."""
    import hashlib
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    local = os.path.join(root, "vector", hashlib.sha1(src.encode()).hexdigest()[:16] + ext)
    if not os.path.exists(local):
        os.makedirs(os.path.dirname(local), exist_ok=True)
        clean = _strip_hint(src)
        part = local + ".part"
        if clean.startswith(("http://", "https://")):
            from .cloud._http import _request  # raises on an HTTP error, so no error page is kept as the file
            body = _request(clean, headers={"Accept": "*/*"})
            with open(part, "wb") as out:
                out.write(body)
        else:
            parent, _, name = clean.rpartition("/")
            storage.Store(parent, storage_options).fetch(name, part)
        with open(part, "rb") as f:
            magic = f.read(2)
        if magic == bytes([0x1F, 0x8B]):  # sent gzipped: kept unpacked
            import gzip
            with gzip.open(part, "rb") as f, open(part + ".unzipped", "wb") as out:
                out.write(f.read())
            os.replace(part + ".unzipped", part)
        os.replace(part, local)
    with open(local, "rb") as f:
        zipped = f.read(2) == b"PK"
    if ext == ".kmz":
        return local  # GDAL's KML driver reads a KMZ itself
    if zipped:  # a zip named for what is inside it (a .kml that is a KMZ, a .geojson zipped)
        if ext == ".kml":
            os.replace(local, local[:-4] + ".kmz") if not os.path.exists(local[:-4] + ".kmz") else None
            return local[:-4] + ".kmz"
        return _in_zip(local)
    return local


#: what GDAL opens inside a zip, first found first
_IN_ZIP = (".shp", ".gpkg", ".geojson", ".json", ".kml", ".gml", ".fgb", ".csv", ".gpx")


def _in_zip(path: str) -> str:
    """The GDAL path of a zip's data: the zip itself when the data is at its
    root, else the first shapefile (or other dataset, or File Geodatabase
    folder) inside, in whatever folder (a zip often holds one)."""
    path = path[len("/vsizip/"):] if path.startswith("/vsizip/") else path
    if "://" in path or path.startswith("/vsi") or not os.path.isfile(path):
        return "/vsizip/" + path
    import zipfile
    try:
        names = zipfile.ZipFile(path).namelist()
    except zipfile.BadZipFile:
        return "/vsizip/" + path
    gdb = sorted({n.split(".gdb/")[0] + ".gdb" for n in names if ".gdb/" in n.lower()})
    if gdb:
        return f"/vsizip/{path}/{gdb[0]}"
    for ext in _IN_ZIP:
        hits = sorted(n for n in names if n.lower().endswith(ext) and not n.startswith("__MACOSX"))
        if hits:
            return "/vsizip/" + path if "/" not in hits[0] else f"/vsizip/{path}/{hits[0]}"
    return "/vsizip/" + path


#: a layer with at most this many features goes to the map whole (GeoJSON);
#: more are served one view at a time
SMALL_FEATURES = 20000

_CSV_OPTIONS = {"X_POSSIBLE_NAMES": "lon,longitude,long,lng,x,easting", "Y_POSSIBLE_NAMES": "lat,latitude,y,northing",
                "GEOM_POSSIBLE_NAMES": "geometry,geom,wkt,the_geom", "KEEP_GEOM_COLUMNS": "NO",
                "AUTODETECT_TYPE": "YES"}  # numbers and dates as numbers and dates, not text


class _SettingsGate:
    """GDAL's settings (credentials, endpoints) are the process's, so reads
    that need different ones take turns; reads that need the same ones (all
    public files and services need none) run side by side. A read waiting
    for other settings is not passed by later reads of the running ones."""

    def __init__(self):
        self._cond = threading.Condition()
        self._settings = None  # those in force while reads run
        self._running = 0
        self._waiting: list = []  # settings of the reads waiting, oldest first
        self._kept: dict = {}  # what the settings in force replaced

    def __call__(self, env: dict):
        import contextlib

        import pyogrio
        key = tuple(sorted((str(k), str(v)) for k, v in env.items()))

        @contextlib.contextmanager
        def held():
            with self._cond:
                self._waiting.append(key)
                while not (self._running == 0 or (self._settings == key and self._waiting[0] == key)):
                    self._cond.wait()
                self._waiting.remove(key)
                if self._running == 0 and env:
                    self._kept = {k: pyogrio.get_gdal_config_option(k) for k in env}
                    pyogrio.set_gdal_config_options(dict(env))
                self._settings = key
                self._running += 1
                self._cond.notify_all()
            try:
                yield
            finally:
                with self._cond:
                    self._running -= 1
                    if self._running == 0:
                        if self._kept:
                            pyogrio.set_gdal_config_options(self._kept)
                        self._kept, self._settings = {}, None
                    self._cond.notify_all()
        return held()


_SETTINGS = _SettingsGate()

#: GDAL reads at once (each on a thread kept for the process's life)
GDAL_THREADS = 8
_GDAL_POOL: list = []
_GDAL_POOL_LOCK = threading.Lock()


def _on_gdal_thread(call):
    """``call()`` on one of the threads kept for GDAL, and its result.

    On Windows a thread that has used GDAL and ends while GDAL reads on
    another can deadlock the whole process on the loader lock: the view
    server, answering each tile on a thread of its own, stopped answering
    anything, the next map's page included. GDAL is used only on these
    threads, which never end (before the interpreter does)."""
    import concurrent.futures
    if threading.current_thread().name.startswith("georest-gdal"):
        return call()  # already on one
    with _GDAL_POOL_LOCK:
        if not _GDAL_POOL:
            _GDAL_POOL.append(concurrent.futures.ThreadPoolExecutor(GDAL_THREADS, thread_name_prefix="georest-gdal"))
        pool = _GDAL_POOL[0]
    return pool.submit(call).result()


def _arrow_read_kw() -> dict:
    """pyogrio reads through Arrow when pyarrow is there: its feature loop
    then runs without the GIL, where the plain one holds it for the whole
    read (a remote file's every range request), stopping every other thread
    of the process (the view server's other tiles and pages)."""
    try:
        import pyarrow  # noqa: F401
    except ImportError:  # pragma: no cover - pyarrow comes with georest's vector extra
        return {}
    return {"use_arrow": True}


_ARROW_READ = _arrow_read_kw()


def _as_plain_read(df):
    """An Arrow read as the plain read gives it: a text column with no values
    (or no rows) is object, holding None (Arrow's is a string column)."""
    import pandas as pd
    for c in df.columns:
        if c != getattr(df, "_geometry_column_name", None) and pd.api.types.is_string_dtype(df[c].dtype)                 and df[c].dtype != object and df[c].isna().all():
            df[c] = pd.Series([None] * len(df), index=df.index, dtype=object)
    return df


def _ext(path: str) -> str:
    u = urllib.parse.urlsplit(str(path))
    hint = urllib.parse.parse_qs(u.query).get("georest_format")
    if hint and hint[0].lower() in EXTENSIONS:
        return hint[0].lower()
    p = u.path.lower().rstrip("/")
    for ext in sorted(EXTENSIONS, key=len, reverse=True):
        if p.endswith(ext):
            return ext
    return ""


def _service(src: str) -> str | None:
    """The GDAL connection string for an OGC API Features or WFS source."""
    s = str(src).strip()
    if s.upper().startswith(("OAPIF:", "WFS:")):
        return s
    if re.match(r"^https?://", s) and re.search(r"/collections/[^/?#]+/?(\?.*)?$", s):
        return "OAPIF:" + s
    return None


def is_vector(src: Any) -> bool:
    """Whether ``src`` (a path or URL) is one georest reads as vectors."""
    if isinstance(src, VectorSource):
        return True
    if not isinstance(src, (str, os.PathLike)):
        return False
    s = str(src)
    if _service(s):
        return True
    ext = _ext(s)
    if ext in (".json", ".geojson") and re.match(r"^https?://", s):
        return False  # the viewer loads GeoJSON URLs itself
    if ext in _ARCHIVES:
        return False  # raster or vector tiles: georest.tilearchive reads the header to tell
    return ext != ""


def _strip_hint(src: str) -> str:
    """``src`` without the georest_format hint (open_asset's, for a file
    whose name does not say its format)."""
    u = urllib.parse.urlsplit(str(src))
    if "georest_format=" not in u.query:
        return str(src)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if k != "georest_format"]
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))


def _gdal_path(src: str) -> str:
    service = _service(src)
    if service:
        return service
    s = _strip_hint(str(src))
    path = storage.gdal_path(s) if "://" in s else s
    ext = _ext(s)
    if ext == ".zip":
        return _in_zip(path)
    return path  # a KMZ is read by GDAL's KML driver itself


def _equalities(where: str) -> dict | None:
    """``{field: value}`` for a condition that is only ``field = value``
    tests joined by AND (as :func:`_where_equals` reads them), else None."""
    out = _where_equals(where)
    terms = re.split(r"\bAND\b", where, flags=re.IGNORECASE)
    return out if len(out) == len(terms) and all(_EQUALS.match(t) for t in terms) else None


def _same_number(value, number: float) -> bool:
    try:
        return float(value) == number
    except (TypeError, ValueError):
        return False


#: seconds an OGC API cell's features are kept (and a refusal, a tenth of it)
OAPIF_CELL_TTL = 600
#: features a cell holds at most; an area with more is read for itself
OAPIF_CELL_MAX = 5000
_OAPIF_CACHE: dict = {}
_OAPIF_WAIT: dict = {}
_OAPIF_LOCK = threading.Lock()


def _oapif_headers(collection: str) -> dict:
    """The USGS key (``USGS_API_KEY``, as :mod:`georest.usgs.waterdata`
    takes it) for the USGS service, which allows 1000 requests an hour
    without one."""
    if urllib.parse.urlsplit(collection).hostname != "api.waterdata.usgs.gov":
        return {}
    from georest.usgs import waterdata
    key = waterdata._api_key(None)
    return {"X-Api-Key": key} if key else {}


def _oapif_fetch(collection: str, params: dict, bbox, most) -> tuple:
    """([(key, shape, properties)], complete) for the items in ``bbox``: at
    most ``most`` (None: all), following the service's next links."""
    import shapely.geometry
    from georest.cloud import _http
    west, south, east, north = bbox
    args = dict(params, limit=str(min(int(most), 1000) if most else 1000),
                bbox=",".join(f"{v:.10g}" for v in (west, max(south, -90.0), east, min(north, 90.0))))
    headers = _oapif_headers(collection)
    out, page = [], collection + "/items"
    while page:
        try:
            body = _http.fetch_json(page, args, headers=headers) if headers else _http.fetch_json(page, args)
        except _http.CloudError as e:
            hint = (" A free key (https://api.waterdata.usgs.gov/signup/) in USGS_API_KEY raises the limit."
                    if getattr(e, "status", None) == 429 and "X-Api-Key" not in headers
                    and urllib.parse.urlsplit(collection).hostname == "api.waterdata.usgs.gov" else "")
            raise ValueError(f"{urllib.parse.urlsplit(collection).hostname} refused the request: {e}{hint}") from e
        feats = body.get("features") or []
        for f in feats:
            g = f.get("geometry")
            key = f.get("id")
            if key is None:
                key = json.dumps([g, f.get("properties")], sort_keys=True, default=str)
            out.append((str(key), shapely.geometry.shape(g) if g else None, f.get("properties") or {}))
        nxt = next((ln.get("href") for ln in body.get("links") or [] if ln.get("rel") == "next"), None)
        page, args = (urllib.parse.urljoin(page, nxt), None) if nxt and feats else (None, None)
        if most is not None and len(out) >= most:
            return out[:most], page is None
    return out, True


def _oapif_cells(bbox) -> list:
    """The cells of a grid about four times ``bbox``'s width that it touches,
    as (west, south, east, north): web map tiles nest in them (their edges
    are 360 / 2**k degrees from 180 W), so a map's neighboring tiles share
    a cell."""
    import math
    west, south, east, north = bbox
    span = max(east - west, north - south, 1e-9)
    k = max(0, math.floor(math.log2(360.0 / (4 * span))))
    size = 360.0 / 2 ** k
    xs = range(math.floor((west + 180) / size), math.ceil((east + 180) / size))
    ys = range(math.floor((south + 90) / size), math.ceil((north + 90) / size))
    return [(-180 + x * size, -90 + y * size, -180 + (x + 1) * size, -90 + (y + 1) * size)
            for x in xs or [math.floor((west + 180) / size)] for y in ys or [math.floor((south + 90) / size)]]


def _oapif_cell(collection: str, params: dict, cell):
    """A cell's features, fetched once however many tiles ask for it at once,
    kept for :data:`OAPIF_CELL_TTL` seconds; None where it has more than
    :data:`OAPIF_CELL_MAX`. A refusal (a rate limit) is kept a tenth as long
    and raised again, not asked again."""
    key = (collection, tuple(sorted(params.items())), cell)
    while True:
        with _OAPIF_LOCK:
            hit = _OAPIF_CACHE.get(key)
            if hit is not None and hit[0] > time.monotonic():
                if isinstance(hit[1], Exception):
                    raise hit[1]
                return hit[1]
            wait = _OAPIF_WAIT.get(key)
            if wait is None:
                wait = _OAPIF_WAIT[key] = threading.Event()
                mine = True
            else:
                mine = False
        if not mine:
            wait.wait(120)
            continue
        try:
            feats, complete = _oapif_fetch(collection, params, cell, OAPIF_CELL_MAX + 1)
            value = feats if complete and len(feats) <= OAPIF_CELL_MAX else None
            expires = time.monotonic() + OAPIF_CELL_TTL
        except ValueError as e:
            value, expires = e, time.monotonic() + OAPIF_CELL_TTL / 10
        with _OAPIF_LOCK:
            if len(_OAPIF_CACHE) >= 512:
                _OAPIF_CACHE.pop(next(iter(_OAPIF_CACHE)))
            _OAPIF_CACHE[key] = (expires, value)
            _OAPIF_WAIT.pop(key, None)
        wait.set()
        if isinstance(value, Exception):
            raise value
        return value


class VectorSource:
    """A vector file or service, read in place.

    Args:
        src: A path or URL (see the module), or ``"OAPIF:..."``/``"WFS:..."``.
        layer: The layer (table) for a file with several (a GeoPackage).
        gdal_env: GDAL settings for this source (credentials, endpoints).
            Defaults to the store's sign-in for gs://, s3:// and az:// URLs.
        storage_options: Options for the store (``endpoint_url``, ``anon``,
            ...), as in ``georest.storage``.
    """

    def __init__(self, src: Any, layer: Any = None, gdal_env: dict | None = None,
                 storage_options: dict | None = None):
        self.src = str(src)
        self.layer = layer
        self.storage_options = dict(storage_options or {})
        self.gdal_env = dict(gdal_env) if gdal_env else (
            storage.gdal_env(self.src, self.storage_options) if "://" in self.src and not _service(self.src) else {})
        self._path = None
        if not _service(self.src) and "://" not in self.src and not os.path.exists(self.src):
            raise FileNotFoundError(f"No file at {self.src}.")
        self._info = None

    @property
    def path(self) -> str:
        """The path GDAL reads. A remote file in a format with no partial reads
        (CSV, KML, GPX, GeoJSON) is fetched once into the cache and read there;
        cloud-native formats are read in place."""
        if self._path is None:
            ext = _ext(self.src)
            if "://" in self.src and not _service(self.src) and ext in WHOLE_FILE:
                self._path = _cached_copy(self.src, ext, self.storage_options)
            else:
                self._path = _gdal_path(self.src)
            if ext == ".csv" and not self._path.upper().startswith("CSV:"):
                self._path = "CSV:" + self._path
        return self._path

    def __repr__(self):
        return f"VectorSource({self.src!r})"

    def _options(self) -> dict:
        return dict(_CSV_OPTIONS) if _ext(self.src) == ".csv" else {}

    def _run(self, fn, *a, **k):
        env = self.gdal_env

        def call():
            with _SETTINGS(env):
                return fn(*a, **k)
        return _on_gdal_thread(call)

    @property
    def _arrow(self) -> bool:
        """GeoParquet and GeoArrow read through pyarrow (GDAL's Parquet and
        Arrow drivers are not in every GDAL build)."""
        return _ext(self.src) in _ARROW

    def _fs_path(self):
        """(filesystem or None, path) for pyarrow."""
        if "://" not in self.src:
            return None, self.src
        scheme = self.src.split("://", 1)[0].lower()
        if scheme in ("http", "https"):
            import fsspec
            return fsspec.filesystem(scheme), _strip_hint(self.src)
        fs = storage.filesystem(self.src, self.storage_options)
        return fs, _strip_hint(self.src).split("://", 1)[1]

    def _arrow_info(self) -> dict:
        import json as _json
        if _ext(self.src) in (".parquet", ".geoparquet"):
            open_file, _fetch, key = self._parquet_access()
            md, schema, _size = _parquet_meta(open_file, key)
            count = md.num_rows
        else:
            df = self._arrow_read()
            schema, count = None, len(df)
        if schema is not None:
            geo = _json.loads((schema.metadata or {}).get(b"geo", b"{}") or b"{}")
            col = geo.get("primary_column", "geometry")
            meta = (geo.get("columns") or {}).get(col, {})
            crs = meta.get("crs", "OGC:CRS84")
            if isinstance(crs, dict):
                ident = crs.get("id") or {}
                crs = f"{ident.get('authority', 'EPSG')}:{ident.get('code')}" if ident.get("code") else _json.dumps(crs)
            fields = {n: str(t) for n, t in zip(schema.names, schema.types) if n not in (col, "bbox")}
            types = meta.get("geometry_types") or []
            bounds = meta.get("bbox")
            if bounds is None or crs is None:
                df = self._arrow_read()
                bounds = list(df.total_bounds)
                crs = df.crs.to_string() if df.crs is not None else crs
            gtype = types[0] if len(types) == 1 else ("Unknown" if not types else "Mixed")
        else:
            fields = {c: str(t) for c, t in df.dtypes.items() if c != df.geometry.name}
            bounds, crs = list(df.total_bounds), (df.crs.to_string() if df.crs is not None else None)
            gtype = str(df.geom_type.iloc[0]) if len(df) else "Unknown"
        if bounds is not None and crs and not _is_wgs84(crs):
            bounds = _to_degrees(bounds, crs)
        return {"name": _stem(self.src), "fields": fields, "geometry_type": gtype, "crs": crs,
                "bounds": [float(v) for v in bounds] if bounds is not None else None, "count": int(count)}

    def _parquet_access(self):
        """(open_file, fetch, key) for a GeoParquet file: ``open_file()`` a
        file object, ``fetch([(start, end), ...])`` those byte ranges (a
        store's own range requests, several at once, not its buffered file,
        which reads megabytes past each one), and the file's key in the
        caches."""
        fs, path = self._fs_path()

        def open_file():
            return fs.open(path, "rb") if fs is not None else open(path, "rb")

        def fetch(ranges):
            if fs is not None:
                return fs.cat_ranges([path] * len(ranges), [a for a, _ in ranges], [b for _, b in ranges])
            with open(path, "rb") as f:
                out = []
                for a, b in ranges:
                    f.seek(a)
                    out.append(f.read(b - a))
                return out
        return open_file, fetch, (self.src, os.path.getmtime(path) if fs is None else None)

    def _arrow_read(self, bbox=None, columns=None, ids=None, where=None):
        """A GeoDataFrame indexed by each row's place in the file (its id).
        ``where`` is applied here for GeoParquet only (read first, by
        itself); the caller filters other formats."""
        import geopandas as gpd
        import numpy as np
        fs, path = self._fs_path()
        if _ext(self.src) in (".parquet", ".geoparquet"):
            open_file, fetch, key = self._parquet_access()
            return _parquet_rows(open_file, key, bbox, columns, ids, where=where, fetch=fetch)
        f = fs.open(path, "rb") if fs is not None else path
        try:
            df = gpd.read_feather(f, columns=columns)
        finally:
            if fs is not None:
                f.close()
        df.index = np.arange(len(df))
        if ids is not None:
            df = df.loc[[i for i in ids if 0 <= i < len(df)]]
        if bbox is not None:
            from shapely.geometry import box
            df = df[df.intersects(box(*bbox))]
        return df

    def _archive_info(self) -> dict:
        """A vector tile archive's description from its own metadata: GDAL
        counts an archive's features tile by tile however it is asked (a
        minute for a national one), so the count is left unknown (-1)."""
        from .tilearchive import open_tiles
        a = open_tiles(_strip_hint(self.src), storage_options=self.storage_options)
        about, meta = a.info(), a.metadata()
        layers = meta.get("vector_layers") or []
        lyr = next((v for v in layers if v.get("id") == self.layer), layers[0] if layers else {})
        types = {"number": "float64", "boolean": "bool", "string": "object"}
        fields = {"mvt_id": "int64"}
        fields.update({str(k): types.get(str(v).lower(), "object") for k, v in (lyr.get("fields") or {}).items()})
        stats = next((t for t in (meta.get("tilestats") or {}).get("layers", []) if t.get("layer") == lyr.get("id")), {})
        gtype = {"polygon": "MultiPolygon", "linestring": "MultiLineString", "point": "Point"}.get(
            str(stats.get("geometry", "")).lower(), "Unknown")
        count = -1
        if _archive_bytes(a, self.src) <= SMALL_ARCHIVE_BYTES:  # a small archive counts quickly
            import pyogrio
            count = int(self._run(pyogrio.read_info, self.path, layer=self.layer, force_feature_count=True)["features"])
        return {"name": str(self.layer or lyr.get("id") or about["name"]), "fields": fields, "geometry_type": gtype,
                "crs": "EPSG:3857", "bounds": [float(v) for v in about["bounds"]], "count": count}

    def layers(self) -> list[str]:
        """The layers (tables) the source holds."""
        import pyogrio
        return [str(n) for n, _ in self._run(pyogrio.list_layers, self.path)]

    def info(self) -> dict:
        """``{"name", "fields": {name: dtype}, "geometry_type", "crs",
        "bounds": [west, south, east, north] in degrees, "count"}``."""
        if self._info is None and self._arrow:
            self._info = self._arrow_info()
        if self._info is None and _ext(self.src) in _ARCHIVES:
            self._info = self._archive_info()
        if self._info is None:
            import pyogrio
            # a service is not counted or measured feature by feature (that pages through all of it)
            # nor a tile archive (its features are spread over every tile of its deepest zoom)
            whole = not _service(self.src) and _ext(self.src) not in (".pmtiles", ".mbtiles")
            i = self._run(pyogrio.read_info, self.path, layer=self.layer, force_feature_count=whole,
                          force_total_bounds=whole, **self._options())
            bounds = i.get("total_bounds")
            crs = i.get("crs")
            if bounds is not None and crs and not _is_wgs84(crs):
                bounds = _to_degrees(bounds, crs)
            name = self.layer or _stem(self.src) or i.get("layer_name") or self.src
            self._info = {"name": str(name), "fields": dict(zip(map(str, i["fields"]), map(str, i["dtypes"]))),
                          "geometry_type": i.get("geometry_type"), "crs": crs,
                          "bounds": [float(v) for v in bounds] if bounds is not None else None,
                          "count": int(i.get("features", -1))}
        return self._info

    def _queryables(self, collection) -> set:
        """The fields an OGC API collection filters on by name (none when it
        does not say)."""
        if getattr(self, "_queryable", None) is None:
            from georest.cloud import _http
            try:
                self._queryable = set((_http.fetch_json(collection + "/queryables", {"f": "json"})
                                       .get("properties") or {}))
            except Exception:  # noqa: BLE001 - a service with no queryables: filtered here only
                self._queryable = set()
        return self._queryable

    def _oapif_read(self, bbox, columns, limit, geometry, equals=None):
        """Features in ``bbox`` from an OGC API Features collection's items,
        fetched directly (GDAL reopens the service for every read: four
        requests, one the whole API description, before the one that
        matters). A map's tiles read from a few larger cells, each fetched
        once and kept for :data:`OAPIF_CELL_TTL` seconds, so neighboring
        tiles share one request: a service with a quota (USGS: 1000 an hour
        without a key) is not spent a request per tile. Each feature keeps one
        id across tiles."""
        import geopandas as gpd
        import pandas as pd
        u = urllib.parse.urlsplit(str(_service(self.src))[len("OAPIF:"):])
        collection = urllib.parse.urlunsplit(u._replace(path=u.path.rstrip("/"), query=""))
        params = dict(urllib.parse.parse_qsl(u.query))
        params["f"] = "json"
        if equals:
            # the service filters on the fields it names; every condition is checked here too
            queryable = self._queryables(collection)
            params.update({k: str(v) for k, v in equals.items() if k in queryable})
        b = tuple(float(v) for v in bbox)
        found = None
        cells = _oapif_cells(b)
        if len(cells) <= 4:
            parts = [_oapif_cell(collection, params, c) for c in cells]
            if all(p is not None for p in parts):
                found = [f for p in parts for f in p]
        if found is None:  # too many features for a cell: this area alone
            found = _oapif_fetch(collection, params, b, limit)[0]
        west, south, east, north = b
        out, seen = [], set()
        for key, shape, props in found:
            if key in seen or shape is None:
                continue
            x0, y0, x1, y1 = shape.bounds
            if x0 > east or x1 < west or y0 > north or y1 < south:
                continue
            if not all(k in props and props[k] is not None and
                       (str(props[k]) == v if isinstance(v, str) else _same_number(props[k], v))
                       for k, v in (equals or {}).items()):
                continue
            seen.add(key)
            out.append((key, shape, props))
            if limit is not None and len(out) >= limit:
                break
        ids = self._oapif_ids(out)
        names = list(columns) if columns is not None else list(self.info().get("fields") or {})
        df = gpd.GeoDataFrame({n: [p.get(n) for _k, _s, p in out] for n in names},
                              geometry=gpd.GeoSeries([s for _k, s, _p in out], dtype="geometry"), crs=4326)
        df.index = ids
        return df if geometry else pd.DataFrame(df.drop(columns="geometry"))

    def _oapif_ids(self, found) -> list:
        """A number for each feature (by its id in the service), the same in
        every read of this source, counted from 1 as GDAL's are; the feature
        is kept under it, for a click on it (a read by ``ids``)."""
        with _OAPIF_LOCK:
            known = self.__dict__.setdefault("_oapif_known", {})
            kept = self.__dict__.setdefault("_oapif_kept", {})
            out = []
            for key, shape, props in found:
                oid = known.setdefault(key, len(known) + 1)
                kept[oid] = (shape, props)
                out.append(oid)
            return out

    def _oapif_by_id(self, ids, columns, geometry):
        """The features with these ids, as earlier reads gave them; None when
        one was never read (GDAL's read then)."""
        import geopandas as gpd
        import pandas as pd
        kept = self.__dict__.get("_oapif_kept") or {}
        if not all(i in kept for i in ids):
            return None
        names = list(columns) if columns is not None else list(self.info().get("fields") or {})
        df = gpd.GeoDataFrame({n: [kept[i][1].get(n) for i in ids] for n in names},
                              geometry=gpd.GeoSeries([kept[i][0] for i in ids], dtype="geometry"), crs=4326)
        df.index = list(ids)
        return df if geometry else pd.DataFrame(df.drop(columns="geometry"))

    def read(self, bbox: Any = None, where: str | None = None, columns: Any = None, limit: int | None = None,
             offset: int = 0, mask: Any = None, simplify: float | None = None, geometry: bool = True,
             ids: Any = None):
        """Features as a GeoDataFrame in degrees (EPSG:4326), indexed by
        each feature's id in the source (stable across reads).

        Args:
            bbox: ``(west, south, east, north)`` in degrees: only features
                touching it (read by the file's index where it has one).
            where: An SQL condition on the fields (``"acres > 5"``).
            columns: The fields to read (all by default).
            limit, offset: At most ``limit`` features, after skipping
                ``offset`` (in the file's order).
            mask: A shapely geometry or GeoJSON in degrees: only features
                touching it.
            simplify: Simplify geometries to this tolerance in degrees.
            geometry: False reads the fields only.
            ids: Only these features (ids from an earlier read's index).
        """
        if self._arrow:
            return self._read_arrow(bbox, where, columns, limit, offset, mask, simplify, geometry, ids)
        import pyogrio
        info = self.info()
        crs = info.get("crs")
        kw: dict[str, Any] = dict(self._options())
        if bbox is not None:
            b = tuple(float(v) for v in bbox)
            kw["bbox"] = _from_degrees(b, crs) if crs and not _is_wgs84(crs) else b
        if mask is not None:
            import shapely.geometry
            m = mask if hasattr(mask, "geom_type") else shapely.geometry.shape(mask.get("geometry", mask))
            if crs and not _is_wgs84(crs):
                m = _shape_from_degrees(m, crs)
            kw["mask"] = m
        if where:
            kw["where"] = where
        if columns is not None:
            kw["columns"] = list(columns)
        if limit is not None:
            kw["max_features"] = int(limit)
        if offset:
            kw["skip_features"] = int(offset)
        kw["read_geometry"] = bool(geometry)
        if ids is not None:
            for k in ("bbox", "mask", "where", "max_features", "skip_features"):
                kw.pop(k, None)
            kw["fids"] = [int(i) for i in ids]
            if not kw["fids"]:
                return self.read(limit=0, columns=columns, geometry=geometry)
        if _ext(self.src) in _UTF8:
            kw["encoding"] = "UTF-8"  # the format's own encoding, not this machine's
        df = None
        if ids is not None and str(_service(self.src) or "").upper().startswith("OAPIF:"):
            df = self._oapif_by_id([int(i) for i in ids], columns, geometry)
            if df is not None:
                return df
        equals = _equalities(where) if where else {}
        if (bbox is not None and mask is None and equals is not None and ids is None and not offset
                and str(_service(self.src) or "").upper().startswith("OAPIF:")):
            try:
                df = self._oapif_read(bbox, columns, limit, geometry, equals)
            except ValueError:
                raise  # the service refused (a rate limit): GDAL would only ask again
            except Exception:  # noqa: BLE001 - a service the plain items request does not suit: GDAL's read
                df = None
        if df is None and _ARROW_READ and _ext(self.src) not in WHOLE_FILE:
            # a file read in place, or a service: through Arrow, so the GIL is free while GDAL fetches
            try:
                df = _as_plain_read(self._run(pyogrio.read_dataframe, self.path, layer=self.layer,
                                              fid_as_index=True, **kw, **_ARROW_READ))
            except Exception:  # noqa: BLE001 - a driver's Arrow stream it cannot give: the plain read says why
                df = None
        if df is None:
            df = self._run(pyogrio.read_dataframe, self.path, layer=self.layer, fid_as_index=True, **kw)
        if geometry and getattr(df, "crs", None) is None and _ext(self.src) in _UTF8:
            df = df.set_crs(4326)  # coordinates in a CSV (and GeoJSON, KML, GPX) are degrees
        if geometry and getattr(df, "crs", None) is not None and not _is_wgs84(df.crs):
            df = df.to_crs(4326)
        if geometry and simplify:
            df = df.copy()
            df["geometry"] = df.geometry.simplify(float(simplify), preserve_topology=True)
        return df

    def _read_arrow(self, bbox, where, columns, limit, offset, mask, simplify, geometry, ids=None):
        import shapely.geometry
        crs = self.info().get("crs")
        b = None
        if bbox is not None:
            b = tuple(float(v) for v in bbox)
            b = _from_degrees(b, crs) if crs and not _is_wgs84(crs) else b
        need = None
        if columns is not None:
            need = list(dict.fromkeys(list(columns) + (_where_fields(where, self.info()["fields"]) if where else [])))
            need.append(_geometry_column(self))
        if ids is not None or (where or "").strip() in ("1=1", ""):
            where = None
        parquet = _ext(self.src) in (".parquet", ".geoparquet")
        df = self._arrow_read(bbox=b, columns=need, ids=None if ids is None else [int(i) for i in ids],
                              where=where if parquet else None)
        if parquet:
            where = None  # applied as the file was read
        if mask is not None:
            m = mask if hasattr(mask, "geom_type") else shapely.geometry.shape(mask.get("geometry", mask))
            if crs and not _is_wgs84(crs):
                m = _shape_from_degrees(m, crs)
            df = df[df.intersects(m)]
        if where:
            df = df[_where_mask(df, where)]
        if offset:
            df = df.iloc[int(offset):]
        if limit is not None:
            df = df.iloc[:int(limit)]
        if columns is not None:
            df = df[[c for c in columns if c in df.columns] + [df.geometry.name]]
        if df.crs is not None and not _is_wgs84(df.crs):
            df = df.to_crs(4326)
        if simplify:
            df = df.copy()
            df["geometry"] = df.geometry.simplify(float(simplify), preserve_topology=True)
        if not geometry:
            import pandas as pd
            return pd.DataFrame(df.drop(columns=df.geometry.name))
        return df

    @property
    def __geo_interface__(self):
        """The whole source as GeoJSON (read once; large sources go to the
        map one view at a time instead)."""
        return _geojson(self.read())


_ARROW = (".parquet", ".geoparquet", ".arrow", ".arrows", ".feather")


#: column chunks read from GeoParquet files, most recently used last, kept up
#: to this many bytes in all: a map panning over one area reads them once
PARQUET_CACHE_BYTES = 512_000_000
#: row groups read at once
PARQUET_WORKERS = 8
#: column chunks of a row group closer than this many bytes are fetched in one request
PARQUET_GAP = 256 * 1024
_PQ_META: dict = {}
_PQ_STATS: dict = {}
_PQ_GROUPS: "dict" = {}
_PQ_PENDING: "dict" = {}
_PQ_LOCK = threading.Lock()


def _parquet_meta(open_file, key):
    """(metadata, arrow schema, file size in bytes) of a Parquet file, read
    once per file."""
    import pyarrow.parquet as pq
    with _PQ_LOCK:
        hit = _PQ_META.get(key)
    if hit is None:
        with open_file() as f:
            pf = pq.ParquetFile(f)
            f.seek(0, 2)
            hit = (pf.metadata, pf.schema_arrow, f.tell())
        with _PQ_LOCK:
            _PQ_META[key] = hit
    return hit


class _Fetched:
    """A read-only file of which only some byte ranges were fetched: what
    pyarrow reads a row group's column chunks from."""

    def __init__(self, parts, size):
        self.parts = sorted(parts)  # [(start, bytes)]
        self.size, self.pos, self.closed = size, 0, False

    def readable(self):
        return True

    def seekable(self):
        return True

    def writable(self):
        return False

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        return self.pos

    def read(self, n=-1):
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        for start, data in self.parts:
            if start <= self.pos and end <= start + len(data):
                out = data[self.pos - start:end - start]
                self.pos = end
                return out
        raise OSError(f"bytes {self.pos}-{end} of the Parquet file were not fetched")

    def close(self):
        self.closed = True


def _chunk_spans(md, g, cols):
    """The byte ranges of the column chunks of ``cols`` (top-level fields) in
    row group ``g``, neighbors merged."""
    rg = md.row_group(g)
    spans = []
    for c in range(rg.num_columns):
        col = rg.column(c)
        path = col.path_in_schema
        if not any(path == n or path.startswith(n + ".") for n in cols):
            continue
        start = col.data_page_offset
        if col.dictionary_page_offset is not None and 0 < col.dictionary_page_offset < start:
            start = col.dictionary_page_offset
        spans.append((start, start + col.total_compressed_size))
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] <= PARQUET_GAP:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _read_columns(fetch, md, size, g, cols):
    """Row group ``g``'s ``cols``, fetching only their column chunks."""
    import pyarrow.parquet as pq
    spans = _chunk_spans(md, g, cols)
    blobs = fetch(spans) if spans else []
    f = _Fetched([(a, bytes(b)) for (a, _), b in zip(spans, blobs)], size)
    return pq.ParquetFile(f, metadata=md, pre_buffer=False).read_row_group(g, columns=list(cols))


def _row_group(fetch, key, md, size, g, cols):
    """One row group's table of ``cols`` (top-level fields), each column from
    the cache or fetched; a column several reads want at once is fetched by
    one of them, the others wait for it."""
    import concurrent.futures

    import pyarrow as pa
    have, mine, waits = {}, [], {}
    with _PQ_LOCK:
        for c in cols:
            ck = (key, g, c)
            t = _PQ_GROUPS.pop(ck, None)
            if t is not None:
                _PQ_GROUPS[ck] = t  # most recently used last
                have[c] = t
                continue
            pending = _PQ_PENDING.get(ck)
            if pending is None:
                _PQ_PENDING[ck] = concurrent.futures.Future()
                mine.append(c)
            else:
                waits[c] = pending
    if mine:
        try:
            t = _read_columns(fetch, md, size, g, mine)
        except BaseException as e:
            with _PQ_LOCK:
                futures = [_PQ_PENDING.pop((key, g, c)) for c in mine]
            for fut in futures:
                fut.set_exception(e)
            raise
        with _PQ_LOCK:
            futures = []
            for c in mine:
                one = t.select([c])
                have[c] = _PQ_GROUPS[(key, g, c)] = one
                futures.append((_PQ_PENDING.pop((key, g, c)), one))
            total = sum(x.nbytes for x in _PQ_GROUPS.values())
            while len(_PQ_GROUPS) > 1 and total > PARQUET_CACHE_BYTES:
                total -= _PQ_GROUPS.pop(next(iter(_PQ_GROUPS))).nbytes
        for fut, one in futures:
            fut.set_result(one)
    for c, fut in waits.items():
        have[c] = fut.result()
    return pa.Table.from_arrays([have[c].column(0) for c in cols], names=list(cols))


_EQUALS = re.compile(r"""^\s*"?([A-Za-z_][\w]*)"?\s*=\s*('(?:[^']|'')*'|-?\d+(?:\.\d+)?)\s*$""")


def _where_equals(where):
    """{field: value} for the ``field = value`` terms a where needs all of
    (joined by AND, no OR or parentheses): what a row group's statistics can
    rule out."""
    if not where or re.search(r"\bOR\b|\(|\bNOT\b", where, re.IGNORECASE):
        return {}
    out = {}
    for term in re.split(r"\bAND\b", where, flags=re.IGNORECASE):
        m = _EQUALS.match(term)
        if m:
            v = m.group(2)
            out[m.group(1)] = v[1:-1].replace("''", "'") if v.startswith("'") else float(v)
    return out


def _parquet_stats(key, md):
    """[{column path: (min, max)}] for each row group of a Parquet file, from
    its statistics, worked out once per file (a map asks for many tiles)."""
    with _PQ_LOCK:
        hit = _PQ_STATS.get(key)
    if hit is None:
        hit = []
        for g in range(md.num_row_groups):
            rg = md.row_group(g)
            have = {}
            for c in range(rg.num_columns):
                col = rg.column(c)
                st = col.statistics
                if st is not None and st.has_min_max:
                    try:
                        have[col.path_in_schema] = (st.min, st.max)
                    except Exception:  # noqa: BLE001 - a type pyarrow cannot give min and max of
                        pass
            hit.append(have)
        with _PQ_LOCK:
            _PQ_STATS[key] = hit
    return hit


def _outside(minmax, value) -> bool:
    """Whether a column chunk's (min, max) rules ``value`` out."""
    lo, hi = minmax
    if isinstance(value, str):
        ok = isinstance(lo, str) and isinstance(hi, str)
    else:
        ok = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (lo, hi))
    return ok and (value < lo or value > hi)


def _where_rows(table, where, count):
    """Rows (positions) of an arrow table of ``count`` rows matching an SQL condition."""
    import numpy as np
    import pandas as pd
    attrs = table.to_pandas() if table.num_columns else pd.DataFrame(index=range(count))
    return np.nonzero(_attr_mask(attrs, where))[0]


def _parquet_rows(open_file, key, bbox, columns, ids, where=None, fetch=None):
    """Rows of a GeoParquet file as a GeoDataFrame indexed by row number.

    Only what the rows need is read: the row groups a bbox (by the bbox
    covering column's statistics), a where (by its fields' statistics) or a
    list of ids can be in; in those, the bbox column and the where's fields
    first, to find the rows; then the other columns asked for (and the
    geometry) only in row groups with rows left, decoding only those rows.
    Each column chunk is fetched by its own byte range, several row groups at
    once, and recent ones are kept for the next read."""
    import concurrent.futures
    import json as _json

    import geopandas as gpd
    import numpy as np
    import pyarrow.compute as pc
    import shapely
    if fetch is None:
        def fetch(ranges):
            with open_file() as f:
                out = []
                for a, b in ranges:
                    f.seek(a)
                    out.append(f.read(b - a))
                return out
    md, schema, size = _parquet_meta(open_file, key)
    geo = _json.loads((schema.metadata or {}).get(b"geo", b"{}") or b"{}")
    gcol = geo.get("primary_column", "geometry")
    meta = (geo.get("columns") or {}).get(gcol, {})
    cover = (meta.get("covering") or {}).get("bbox")
    names = schema.names
    cover_col = cover["xmin"][0] if cover and cover["xmin"][0] in names else None
    starts = np.cumsum([0] + [md.row_group(i).num_rows for i in range(md.num_row_groups)])
    groups = list(range(md.num_row_groups))
    if ids is not None:
        want = np.asarray(sorted(set(ids)), dtype=np.int64)
        groups = sorted({int(np.searchsorted(starts, i, side="right") - 1) for i in want if 0 <= i < starts[-1]})
    elif bbox is not None and not cover and md.num_row_groups > 1:
        import warnings
        total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
        warnings.warn(f"This GeoParquet has no bounding box column (a 'covering'), so reading one area reads all "
                      f"{md.num_row_groups:,} row groups (about {total / 1e9:.1f} GB uncompressed). Rewrite it with "
                      "georest.vector.write_vector, which adds one, or use the dataset's PMTiles or partitioned "
                      "files for maps.", UserWarning, stacklevel=4)
    if ids is not None:
        where = None
    equals = {k: v for k, v in _where_equals(where).items() if k in names}
    if ids is None and ((bbox is not None and cover) or equals):
        paths = {k: ".".join(v) for k, v in cover.items()} if bbox is not None and cover else {}
        ranges = _parquet_stats(key, md)
        keep = []
        for g in groups:
            have = ranges[g]
            stats = {k: have[pth] for k, pth in paths.items() if pth in have}
            out = any(f in have and _outside(have[f], v) for f, v in equals.items())
            if paths and len(stats) == 4 and (stats["xmax"][1] < bbox[0] or stats["xmin"][0] > bbox[2]
                                              or stats["ymax"][1] < bbox[1] or stats["ymin"][0] > bbox[3]):
                out = True
            if not out:
                keep.append(g)
        groups = keep
    wfields = [f for f in _where_fields(where, {n: None for n in names if n not in (gcol, cover_col)})] \
        if where else []
    box_first = bbox is not None and cover_col is not None
    first = ([cover_col] if box_first else []) + wfields
    if columns is None:
        out_cols = [n for n in names if n != gcol]
    else:
        out_cols = [c for c in dict.fromkeys(columns) if c in names and c != gcol]
    workers = max(1, min(PARQUET_WORKERS, len(groups)))

    def rows_of(g):
        """Positions in row group g of the rows asked for (None: all of them)."""
        rows = None
        if ids is not None:
            rows = want[(want >= starts[g]) & (want < starts[g + 1])] - starts[g]
        if not first and not where:
            return rows
        t = _row_group(fetch, key, md, size, g, first)
        if rows is not None:
            t = t.take(rows)
        sel = np.arange(md.row_group(g).num_rows if rows is None else len(rows))
        if box_first:
            box = t.column(cover_col).combine_chunks()
            part = {k: box.field(v[1]) for k, v in cover.items()}
            inside = pc.invert(pc.or_(pc.or_(pc.less(part["xmax"], bbox[0]), pc.greater(part["xmin"], bbox[2])),
                                      pc.or_(pc.less(part["ymax"], bbox[1]), pc.greater(part["ymin"], bbox[3]))))
            sel = np.nonzero(inside.to_numpy(zero_copy_only=False))[0]
        if where:
            sel = sel[_where_rows(t.select(wfields).take(sel), where, len(sel))]
        return sel if rows is None else rows[sel]

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        found = list(pool.map(rows_of, groups))
    hits = [(g, r) for g, r in zip(groups, found) if r is None or len(r)]

    def read(hit):
        g, rows = hit
        t = _row_group(fetch, key, md, size, g, out_cols + [gcol])
        return t if rows is None else t.take(rows)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(PARQUET_WORKERS, len(hits)))) as pool:
        tables = list(pool.map(read, hits))
    frames = []
    for (g, rows), t in zip(hits, tables):
        df = t.drop([gcol]).to_pandas()
        geom = t.column(gcol)
        if str(geom.type) in ("binary", "large_binary") or meta.get("encoding", "WKB").upper() == "WKB":
            gs = shapely.from_wkb(np.asarray(geom.to_pylist(), dtype=object))
        else:
            gs = gpd.GeoSeries.from_arrow(geom).values
        df = gpd.GeoDataFrame(df.drop(columns=["bbox"], errors="ignore"), geometry=gs, crs=_parquet_crs(meta))
        df.index = starts[g] + (rows if rows is not None else np.arange(len(df)))
        frames.append(df)
    if not frames:
        empty = schema.empty_table()
        df = empty.drop([gcol]).to_pandas().drop(columns=["bbox"], errors="ignore")
        if columns is not None:
            df = df[[c for c in out_cols if c in df.columns]]
        return gpd.GeoDataFrame(df, geometry=gpd.GeoSeries([], crs=_parquet_crs(meta)), crs=_parquet_crs(meta))
    import pandas as pd
    df = gpd.GeoDataFrame(pd.concat(frames), geometry="geometry", crs=frames[0].crs)
    if ids is not None:
        df = df.loc[[i for i in dict.fromkeys(ids) if i in df.index]]
    if bbox is not None:
        df = df[df.intersects(shapely.box(*bbox))]
    return df


def _parquet_crs(meta):
    import json as _json
    crs = meta.get("crs", "OGC:CRS84")
    if crs is None:
        return "OGC:CRS84"
    if isinstance(crs, dict):
        ident = crs.get("id") or {}
        return f"{ident.get('authority', 'EPSG')}:{ident.get('code')}" if ident.get("code") else _json.dumps(crs)
    return crs


def _geometry_column(src) -> str:
    return "geometry"


def _where_fields(where: str, fields: dict) -> list[str]:
    return [f for f in fields if re.search(rf"\b{re.escape(f)}\b", where)]


def _where_mask(df, where: str):
    """Rows of ``df`` matching an SQL condition, by SQLite (standard
    library), so the condition means what it means to every SQL reader."""
    return _attr_mask(df.drop(columns=[df.geometry.name]), where)


def _attr_mask(attrs, where: str):
    """Rows of a table of attributes matching an SQL condition (see _where_mask)."""
    import sqlite3

    import numpy as np
    attrs = attrs.copy()
    for c in attrs.columns:
        if attrs[c].dtype == object:
            attrs[c] = attrs[c].map(lambda v: v if v is None or isinstance(v, (str, int, float)) else str(v))
    attrs["__row"] = np.arange(len(attrs))
    with sqlite3.connect(":memory:") as con:
        attrs.to_sql("t", con, index=False)
        try:
            rows = {r for (r,) in con.execute(f"SELECT __row FROM t WHERE {where}")}
        except sqlite3.Error as e:
            raise ValueError(f"where {where!r}: {e}") from None
    return np.array([i in rows for i in range(len(attrs))], dtype=bool)


def _stem(src: str) -> str:
    """A source's name: its file name without the extension."""
    s = str(src)
    if _service(s):
        return s.rstrip("/").rsplit("/", 1)[-1]
    path = urllib.parse.urlsplit(s).path if "://" in s else s
    name = pathlib.PurePath(path.replace("\\", "/")).name
    ext = _ext(name)
    return name[: -len(ext)] if ext else name


_WGS84: dict = {}
_TRANSFORMERS = threading.local()


def _is_wgs84(crs) -> bool:
    try:
        known = _WGS84.get(crs)
    except TypeError:  # an unhashable CRS (a dict)
        known = None
    if known is not None:
        return known
    try:
        from pyproj import CRS
        out = CRS.from_user_input(crs).equals(CRS.from_epsg(4326), ignore_axis_order=True)
    except Exception:  # noqa: BLE001
        out = str(crs).upper() in ("EPSG:4326", "OGC:CRS84", "WGS84")
    try:
        _WGS84[crs] = out
    except TypeError:
        pass
    return out


def _transformer(src, dst):
    """A pyproj Transformer (always x, y), made once per thread and pair of
    CRSs: making one takes a tenth of a second, and a map asks for many
    tiles."""
    from pyproj import Transformer
    made = getattr(_TRANSFORMERS, "made", None)
    if made is None:
        made = _TRANSFORMERS.made = {}
    try:
        t = made.get((src, dst))
    except TypeError:
        return Transformer.from_crs(src, dst, always_xy=True)
    if t is None:
        t = made[(src, dst)] = Transformer.from_crs(src, dst, always_xy=True)
    return t


def _to_degrees(bounds, crs):
    return _transformer(crs, 4326).transform_bounds(*bounds, densify_pts=21)


def _from_degrees(bounds, crs):
    return _transformer(4326, crs).transform_bounds(*bounds, densify_pts=21)


def _shape_from_degrees(geom, crs):
    import shapely.ops
    return shapely.ops.transform(_transformer(4326, crs).transform, geom)


def _geojson(df) -> dict:
    import json
    # dates and times as ISO text (GeoJSON has no date type)
    return json.loads(df.to_json(drop_id=True, to_wgs84=True,
                                 default=lambda v: v.isoformat() if hasattr(v, "isoformat") else str(v)))


def file_url(hit: dict) -> str:
    """The address of an ArcGIS portal search result that is a file (a
    shapefile, CSV, KML, GeoJSON, GeoPackage, File Geodatabase), with the
    format georest reads it as."""
    from .esri.portal import FILE_TYPES
    name = str((hit.get("_raw") or {}).get("name") or "").lower()
    ext = next((e for e in (".kmz", ".kml", ".zip", ".csv", ".geojson", ".json", ".gpkg") if name.endswith(e)),
               FILE_TYPES.get(hit.get("type"), ".zip"))
    return f"{hit['data_url']}?georest_format={ext}"


def open_vector(src: Any, layer: Any = None, gdal_env: dict | None = None,
                storage_options: dict | None = None) -> VectorSource:
    """A :class:`VectorSource` for ``src`` (returned as is when it is one): a
    path or URL, or an ArcGIS portal search result for a file."""
    if isinstance(src, VectorSource):
        return src
    if isinstance(src, dict) and src.get("data_url"):
        src = file_url(src)
    return VectorSource(src, layer=layer, gdal_env=gdal_env, storage_options=storage_options)


def read_vector(src: Any, **kw):
    """Features from ``src`` as a GeoDataFrame in degrees (see
    :meth:`VectorSource.read`; ``layer``, ``gdal_env`` and
    ``storage_options`` open it)."""
    opts = {k: kw.pop(k) for k in ("layer", "gdal_env", "storage_options") if k in kw}
    return open_vector(src, **opts).read(**kw)


def write_vector(data: Any, dest: Any, storage_options: dict | None = None, layer: str | None = None) -> str:
    """Write features to ``dest`` (a path or any store URL), in the format
    its extension names: GeoParquet (``.parquet``, with a bbox covering
    column so readers fetch only the row groups a view needs, rows sorted
    along a Hilbert curve so nearby features share row groups), FlatGeobuf
    (``.fgb``, with its spatial index), GeoPackage, GeoJSON, GeoJSON
    sequence, Shapefile, KML, CSV or GeoArrow. Written locally first, then
    put whole in the store. Returns ``dest``.

    ``data``: a GeoDataFrame, a :class:`VectorSource`, or anything
    ``Map.addLayer`` takes as GeoJSON."""
    import geopandas as gpd
    ext = _ext(str(dest))
    if ext not in WRITERS:
        raise ValueError(f"{dest!r}: write to one of " + ", ".join(sorted(WRITERS)) + ".")
    if isinstance(data, VectorSource):
        df = data.read()
    elif isinstance(data, gpd.GeoDataFrame):
        df = data
    else:
        from .view._map import _features
        gj = _features(data)
        if gj is None:
            raise TypeError("write_vector takes a GeoDataFrame, a VectorSource, or GeoJSON.")
        feats = gj["features"] if gj.get("type") == "FeatureCollection" else [gj]
        df = gpd.GeoDataFrame.from_features(feats, crs=4326)
    if df.crs is None:
        df = df.set_crs(4326)
    st, name = _split(str(dest), storage_options)
    with tempfile.TemporaryDirectory() as tmp:
        local = os.path.join(tmp, "out" + ext) if not st.is_local else None
        target = local or st.path(name)
        pathlib.Path(target).parent.mkdir(parents=True, exist_ok=True)
        if ext in (".arrow", ".feather"):
            df.to_feather(target)
        elif ext in (".parquet", ".geoparquet"):
            if len(df):
                df = df.iloc[df.geometry.hilbert_distance().argsort()]
            part = target + ".part" if st.is_local else target
            df.to_parquet(part, write_covering_bbox=True, schema_version="1.1.0", index=False)
            if st.is_local:
                os.replace(part, target)
        else:
            import pyogrio
            driver, opts = WRITERS[ext]
            if ext == ".fgb":
                opts = {**opts, "SPATIAL_INDEX": "YES"}
            if st.is_local and os.path.exists(target):
                os.remove(target)
            pyogrio.write_dataframe(df, target, driver=driver, layer=layer, **opts)
        if local:
            st.put(local, name)
    return str(dest)


def _split(dest: str, storage_options):
    parent, _, name = dest.replace("\\", "/").rstrip("/").rpartition("/")
    return storage.Store(parent or ".", storage_options), name


def ogc_collections(api: str, query: str = "") -> Any:
    """The collections of an OGC API Features service, searched by words in
    their ids, titles and descriptions: ``id``, ``title``, ``description``
    and ``url`` (the collection's address, which ``Map.addLayer``,
    ``open_vector`` and ``read_vector`` take)."""
    import pandas as pd

    from .cloud import _http
    root = str(api).rstrip("/")
    if root.endswith("/collections"):
        root = root[: -len("/collections")]
    doc = _http.fetch_json(root + "/collections", {"f": "json"})
    words = [w.lower() for w in str(query).split() if w]
    rows = []
    for c in doc.get("collections") or []:
        text = " ".join(str(c.get(k) or "") for k in ("id", "title", "description")).lower()
        if all(w in text for w in words):
            rows.append({"id": c.get("id"), "title": c.get("title"), "description": c.get("description"),
                         "url": f"{root}/collections/{c.get('id')}"})
    return pd.DataFrame(rows, columns=["id", "title", "description", "url"])
