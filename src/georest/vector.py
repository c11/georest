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

import os
import pathlib
import re
import tempfile
import threading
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
_ENV_LOCK = threading.Lock()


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
        import pyogrio
        with _ENV_LOCK:
            old = pyogrio.get_gdal_config_option
            keep = {key: old(key) for key in self.gdal_env}
            pyogrio.set_gdal_config_options(dict(self.gdal_env))
            try:
                return fn(*a, **k)
            finally:
                pyogrio.set_gdal_config_options(keep)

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

        import pyarrow.parquet as pq
        fs, path = self._fs_path()
        if _ext(self.src) in (".parquet", ".geoparquet"):
            f = fs.open(path, "rb") if fs is not None else path
            try:
                pf = pq.ParquetFile(f)
                schema, count = pf.schema_arrow, pf.metadata.num_rows
            finally:
                if fs is not None:
                    f.close()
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

    def _arrow_read(self, bbox=None, columns=None, ids=None):
        """A GeoDataFrame indexed by each row's place in the file (its id)."""
        import geopandas as gpd
        import numpy as np
        fs, path = self._fs_path()
        if _ext(self.src) in (".parquet", ".geoparquet"):
            def open_file():
                return fs.open(path, "rb") if fs is not None else open(path, "rb")
            key = (self.src, os.path.getmtime(path) if fs is None else None)
            return _parquet_rows(open_file, key, bbox, columns, ids)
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
        df = self._arrow_read(bbox=b, columns=need, ids=None if ids is None else [int(i) for i in ids])
        if ids is not None:
            where = None
        if mask is not None:
            m = mask if hasattr(mask, "geom_type") else shapely.geometry.shape(mask.get("geometry", mask))
            if crs and not _is_wgs84(crs):
                m = _shape_from_degrees(m, crs)
            df = df[df.intersects(m)]
        if where and where.strip() not in ("1=1", ""):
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


#: row groups read from GeoParquet files, most recently used last, kept up to
#: this many rows in all: a map panning over one area reads them once
PARQUET_CACHE_ROWS = 4_000_000
#: row groups fetched at once
PARQUET_WORKERS = 8
_PQ_META: dict = {}
_PQ_GROUPS: "dict" = {}
_PQ_PENDING: "dict" = {}
_PQ_LOCK = threading.Lock()


def _parquet_meta(open_file, key):
    """(metadata, arrow schema) of a Parquet file, read once per file."""
    import pyarrow.parquet as pq
    with _PQ_LOCK:
        hit = _PQ_META.get(key)
    if hit is None:
        with open_file() as f:
            pf = pq.ParquetFile(f)
            hit = (pf.metadata, pf.schema_arrow)
        with _PQ_LOCK:
            _PQ_META[key] = hit
    return hit


def _row_group(open_file, key, md, g, cols):
    """One row group's table (the columns asked for), from the cache or read."""
    import pyarrow.parquet as pq
    import concurrent.futures
    ck = (key, g, None if cols is None else tuple(cols))
    with _PQ_LOCK:
        t = _PQ_GROUPS.pop(ck, None)
        if t is not None:
            _PQ_GROUPS[ck] = t  # most recently used last
            return t
        # the map asks for several tiles at once: one fetch per row group, the others wait for it
        pending = _PQ_PENDING.get(ck)
        mine = pending is None
        if mine:
            pending = _PQ_PENDING[ck] = concurrent.futures.Future()
    if not mine:
        return pending.result()
    try:
        with open_file() as f:
            t = pq.ParquetFile(f, metadata=md).read_row_group(g, columns=cols)
    except BaseException as e:
        with _PQ_LOCK:
            _PQ_PENDING.pop(ck, None)
        pending.set_exception(e)
        raise
    with _PQ_LOCK:
        _PQ_GROUPS[ck] = t
        _PQ_PENDING.pop(ck, None)
        while len(_PQ_GROUPS) > 1 and sum(x.num_rows for x in _PQ_GROUPS.values()) > PARQUET_CACHE_ROWS:
            _PQ_GROUPS.pop(next(iter(_PQ_GROUPS)))
    pending.set_result(t)
    return t


def _parquet_rows(open_file, key, bbox, columns, ids):
    """Rows of a GeoParquet file as a GeoDataFrame indexed by row number,
    reading only the row groups a bbox (by the bbox covering column's
    statistics) or a list of ids can be in, several at once, and keeping
    recent ones for the next read."""
    import concurrent.futures
    import json as _json

    import geopandas as gpd
    import numpy as np
    import shapely
    md, schema = _parquet_meta(open_file, key)
    geo = _json.loads((schema.metadata or {}).get(b"geo", b"{}") or b"{}")
    gcol = geo.get("primary_column", "geometry")
    meta = (geo.get("columns") or {}).get(gcol, {})
    cover = (meta.get("covering") or {}).get("bbox")
    starts = np.cumsum([0] + [md.row_group(i).num_rows for i in range(md.num_row_groups)])
    groups = list(range(md.num_row_groups))
    if ids is not None:
        want = np.asarray(sorted(set(ids)), dtype=np.int64)
        groups = sorted({int(np.searchsorted(starts, i, side="right") - 1) for i in want if 0 <= i < starts[-1]})
    elif bbox is not None and not cover and md.num_row_groups > 1:
        import warnings
        size = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
        warnings.warn(f"This GeoParquet has no bounding box column (a 'covering'), so reading one area reads all "
                      f"{md.num_row_groups:,} row groups (about {size / 1e9:.1f} GB uncompressed). Rewrite it with "
                      "georest.vector.write_vector, which adds one, or use the dataset's PMTiles or partitioned "
                      "files for maps.", UserWarning, stacklevel=4)
    if ids is None and bbox is not None and cover:
        paths = {k: ".".join(v) for k, v in cover.items()}
        keep = []
        for g in groups:
            rg = md.row_group(g)
            stats = {}
            for c in range(rg.num_columns):
                col = rg.column(c)
                for k, pth in paths.items():
                    if col.path_in_schema == pth and col.statistics is not None and col.statistics.has_min_max:
                        stats[k] = (col.statistics.min, col.statistics.max)
            if len(stats) < 4 or not (stats["xmax"][1] < bbox[0] or stats["xmin"][0] > bbox[2]
                                      or stats["ymax"][1] < bbox[1] or stats["ymin"][0] > bbox[3]):
                keep.append(g)
        groups = keep
    names = schema.names
    cols = None
    if columns is not None:
        cols = [c for c in dict.fromkeys(list(columns) + [gcol]) if c in names]
        if bbox is not None and cover and cover["xmin"][0] in names:
            cols.append(cover["xmin"][0])  # the bbox column: rows are filtered before their geometry is decoded
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(PARQUET_WORKERS, len(groups)))) as pool:
        tables = list(pool.map(lambda g: _row_group(open_file, key, md, g, cols), groups))
    frames = []
    for g, t in zip(groups, tables):
        rows = None
        if bbox is not None and cover and cover["xmin"][0] in t.column_names:
            import pyarrow.compute as pc
            box = t.column(cover["xmin"][0]).combine_chunks()
            part = {k: box.field(v[1]) for k, v in cover.items()}
            keep = pc.invert(pc.or_(pc.or_(pc.less(part["xmax"], bbox[0]), pc.greater(part["xmin"], bbox[2])),
                                    pc.or_(pc.less(part["ymax"], bbox[1]), pc.greater(part["ymin"], bbox[3]))))
            rows = np.nonzero(keep.to_numpy(zero_copy_only=False))[0]
            t = t.take(rows)
        df = t.drop([gcol]).to_pandas() if gcol in t.column_names else t.to_pandas()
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
        if cols is not None:
            df = df[[c for c in cols if c != gcol and c in df.columns]]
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
    import sqlite3

    import numpy as np
    attrs = df.drop(columns=[df.geometry.name]).copy()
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


def _is_wgs84(crs) -> bool:
    try:
        from pyproj import CRS
        return CRS.from_user_input(crs).equals(CRS.from_epsg(4326), ignore_axis_order=True)
    except Exception:  # noqa: BLE001
        return str(crs).upper() in ("EPSG:4326", "OGC:CRS84", "WGS84")


def _to_degrees(bounds, crs):
    from pyproj import Transformer
    t = Transformer.from_crs(crs, 4326, always_xy=True)
    return t.transform_bounds(*bounds, densify_pts=21)


def _from_degrees(bounds, crs):
    from pyproj import Transformer
    t = Transformer.from_crs(4326, crs, always_xy=True)
    return t.transform_bounds(*bounds, densify_pts=21)


def _shape_from_degrees(geom, crs):
    import shapely.ops
    from pyproj import Transformer
    t = Transformer.from_crs(4326, crs, always_xy=True)
    return shapely.ops.transform(t.transform, geom)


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
