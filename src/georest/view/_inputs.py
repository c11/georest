"""What Map.addLayer was given: shared by georest.view and geeViz, so both
read a first argument the same way. No network, no Earth Engine import.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
import json
import os
import re
from urllib.parse import parse_qs, urlparse

ACCEPTED = ("an ArcGIS service URL (.../FeatureServer, MapServer or ImageServer), a tile URL with {z}, {x} "
            "and {y} (or {bbox-epsg-3857}), a WMS or WMTS service URL, an OGC API Tiles tileset, a PMTiles "
            "archive (anywhere) or a local MBTiles file, a GeoJSON URL (.geojson, .json or f=geojson), GeoJSON "
            "(text, a dict or features), "
            "a COG (a .tif path or URL, s3://, gs://, az:// or /vsi), GRIB2 (.grib2), multidimensional data "
            "anywhere (a Zarr store, a NetCDF or HDF5 file, a Kerchunk reference, or an xarray Dataset or "
            "DataArray), a vector file anywhere (GeoParquet, "
            "FlatGeobuf, GeoPackage, Shapefile, KML, GPX, CSV, ...) or OGC API Features collection, or, in "
            "geeViz, an Earth Engine asset id or object")

_ESRI = re.compile(r"/rest/services/.+/(FeatureServer|MapServer|ImageServer)(/\d+)?$", re.I)
_ASSET = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+)+$")
_TIF = (".tif", ".tiff")
#: rasters GDAL reads through the COG path besides GeoTIFFs: GRIB (HRRR, GFS)
_GRIB = (".grib2", ".grb2", ".grib", ".grb")
_COG_PREFIXES = ("s3://", "gs://", "az://", "abfs://", "/vsi")
_BBOX_TOKENS = ("{bbox-epsg-3857}", "{bbox}")
_OGC_TOKENS = ("{tileMatrix}", "{tileRow}", "{tileCol}")
_ARCHIVES = (".pmtiles", ".mbtiles")
_REMOTE = ("http://", "https://", "s3://", "gs://", "az://", "abfs://")
_GEOJSON_TYPES = {"Feature", "FeatureCollection", "Point", "MultiPoint", "LineString", "MultiLineString",
                  "Polygon", "MultiPolygon", "GeometryCollection"}


#: ArcGIS's tile tokens, as its portals list WMTS and web tiled layer items
#: (".../tile/{level}/{row}/{col}"), and the XYZ ones they are
_ARCGIS_TOKENS = {"{level}": "{z}", "{row}": "{y}", "{col}": "{x}"}


def xyz_template(s):
    """``s`` with ArcGIS's tile tokens ({level}, {row}, {col}) as {z}, {y}
    and {x}, when it has all three; anything else as it is."""
    if isinstance(s, str) and all(t in s for t in _ARCGIS_TOKENS):
        for k, v in _ARCGIS_TOKENS.items():
            s = s.replace(k, v)
    return s


def is_tile_template(s) -> bool:
    """A tile URL template: {z}, {x} and {y} (or ArcGIS's {level}, {row}
    and {col}), or a tile's box ({bbox-epsg-3857} or {bbox}, as a WMS GetMap
    per map tile takes)."""
    s = xyz_template(s)
    return isinstance(s, str) and (all(t in s for t in ("{z}", "{x}", "{y}")) or any(t in s for t in _BBOX_TOKENS))


def _service_kind(s, u):
    """"wms", "wmts" or "ogctiles" for an OGC map service URL, else None."""
    path = u.path.rstrip("/").lower()
    q = {k.lower(): [x.lower() for x in v] for k, v in parse_qs(u.query).items()}
    service = (q.get("service") or [""])[0]
    if all(t in s for t in _OGC_TOKENS):
        return "ogctiles"
    if service == "wms" or (q.get("request") or [""])[0] == "getmap" or path.endswith(("/wms", "/wmsserver")):
        return "wms"
    if service == "wmts" or path.endswith(("/wmts", "wmtscapabilities.xml")):
        return "wmts"
    if re.search(r"/tiles/webmercatorquad$", path) or (
            re.search(r"/tiles(/[^/]+)?$", path) and ("/collections/" in path or "/map/tiles" in path)):
        return "ogctiles"
    return None


def is_stac(obj) -> bool:
    """A result of georest.cloud.stac (a scene or collection row, or a
    DataFrame of scenes) or a STAC Item or Collection dict."""
    if isinstance(obj, dict):
        t = obj.get("type")
        return ((t == "Feature" and "assets" in obj) or (t == "Collection" and "extent" in obj)
                or ("catalog" in obj and "id" in obj and "url" not in obj))
    cols = getattr(obj, "columns", None)
    if cols is not None and hasattr(obj, "iterrows"):
        return {"catalog", "id"} <= set(cols)
    index = getattr(obj, "index", None)
    if index is not None and hasattr(obj, "get") and not isinstance(obj, (str, bytes, list, tuple)):
        try:
            return "catalog" in index and "id" in index
        except TypeError:
            return False
    return False


def _is_source(obj) -> bool:
    if isinstance(obj, (str, bytes, dict, list, tuple)) or obj is None:
        return False
    from ..sources import Source
    return isinstance(obj, Source)


def classify(obj, missing_tif_as_asset=False):
    """(kind, value) for addLayer's first argument. kind is "vector" (a
    vector file or service georest.vector reads: GeoParquet, FlatGeobuf,
    GeoPackage, Shapefile, KML, GPX, CSV, OGC API Features, ... anywhere),
    "tilearchive" (a PMTiles archive anywhere or a local MBTiles file,
    raster or vector: georest.tilearchive reads which), "wms", "wmts" and
    "ogctiles" (OGC map services: a WMS or WMTS service or capabilities URL,
    an OGC API Tiles tileset or tile template), "esri", "xyz" (a template
    with {z}, {x} and {y}, or {bbox-epsg-3857}),
    "geojson_url", "geojson" (parsed GeoJSON text), "multidim" (a Zarr store,
    a NetCDF or HDF5 file or a Kerchunk reference, as a path or URL in any
    store, or an xarray object: georest.multidim), "cog" (a COG: an existing
    local .tif, a .tif URL, an s3://, gs:// or /vsi path, or a georest
    source), "asset" (an Earth Engine asset id), or None for anything that is
    not a string or a search result (the caller handles objects).
    ValueError for a string none of these.

    A local .tif path that does not exist is an error naming it, unless
    ``missing_tif_as_asset`` (geeViz) and it matches the asset id pattern."""
    if is_stac(obj):
        return "stac", obj
    if _is_source(obj):
        return "cog", obj
    from ..multidim._detect import is_multidim
    if is_multidim(obj):
        return "multidim", obj
    # a portal search result: a dict with a url, whose "type" (if any) is
    # the item's ("Map Service"), not a GeoJSON type
    if isinstance(obj, dict) and obj.get("data_url"):
        # a portal search result for a file (a shapefile, CSV, KML, GeoJSON)
        from ..vector import file_url
        return "vector", file_url(obj)
    if isinstance(obj, dict) and "url" in obj and obj.get("type") not in _GEOJSON_TYPES:
        obj = str(obj["url"] or "")
        if not obj:
            raise ValueError("this search result has no service url")
    if not isinstance(obj, (str, os.PathLike)):
        from ..tilearchive import TileArchive
        from ..vector import VectorSource
        if isinstance(obj, VectorSource):
            return "vector", obj
        if isinstance(obj, TileArchive):
            return "tilearchive", obj
        return None, obj
    s = str(obj).strip()
    archive_path = urlparse(s).path if "://" in s else s
    if archive_path.lower().rstrip("/").endswith(_ARCHIVES):
        if not s.lower().startswith(_REMOTE) and not os.path.isfile(s):
            raise ValueError(f"No file at {s}. A tile archive is a .pmtiles path or URL (https://, s3://, gs://, "
                             "az://) or a local .mbtiles file.")
        return "tilearchive", s
    from ..lidar import is_lidar
    from ..vector import is_vector
    if s[:1] not in ("{", "[") and is_lidar(s):
        return "lidar", s
    if s[:1] not in ("{", "[") and is_vector(s):
        return "vector", s
    if s[:1] in ("{", "["):
        try:
            return "geojson", json.loads(s)
        except ValueError:
            raise ValueError("This looks like GeoJSON but is not valid JSON. addLayer takes " + ACCEPTED) from None
    if s.startswith(_COG_PREFIXES):
        return "cog", s
    u = urlparse(s)
    if u.scheme in ("http", "https") and u.netloc:
        if is_tile_template(s) and not all(t in s for t in _OGC_TOKENS):
            return "xyz", xyz_template(s)
        service = _service_kind(s, u)
        if service:
            return service, s
        path = u.path.rstrip("/")
        if _ESRI.search(path):
            if "token" in {k.lower() for k in parse_qs(u.query)}:
                raise ValueError("This URL carries a token. Give the service URL without it and pass the token "
                                 "as token=, so it stays out of the map document and saved pages.")
            # the viewer writes its own queries: the service is the URL without one
            return "esri", "{}://{}{}".format(u.scheme, u.netloc, path)
        if path.lower().endswith(_TIF + _GRIB):
            return "cog", s
        q = {k.lower(): [x.lower() for x in v] for k, v in parse_qs(u.query).items()}
        if path.lower().endswith((".geojson", ".json")) or "geojson" in q.get("f", []):
            return "geojson_url", s
    elif s.lower().endswith(_TIF + _GRIB) and os.path.isfile(s):
        return "cog", s
    elif s.lower().endswith(_TIF) and not (missing_tif_as_asset and _ASSET.match(s)):
        raise ValueError(f"No file at {s}. A COG is a local .tif path that exists, a .tif URL, or an s3://, gs:// or "
                         "/vsi path.")
    elif _ASSET.match(s):
        return "asset", s
    raise ValueError("Cannot tell what {!r} is. addLayer takes {}.".format(obj, ACCEPTED))


# ---- a reducer for ArcGIS image services: how overlapping rasters combine ----
_OPS = {"first": "MT_FIRST", "last": "MT_LAST", "min": "MT_MIN", "max": "MT_MAX", "mean": "MT_MEAN",
        "sum": "MT_SUM", "blend": "MT_BLEND"}
_EE_NAMES = {"firstnonnull": "first", "lastnonnull": "last", "minimum": "min", "maximum": "max"}


def _reducer_name(reducer):
    if isinstance(reducer, str):
        return reducer
    ser = getattr(reducer, "serialize", None)
    if ser is None:
        return str(reducer)
    m = re.search(r'"functionName"\s*:\s*"Reducer\.(\w+)"', ser())
    return m.group(1) if m else str(reducer)


def mosaic_rule(reducer):
    """An ArcGIS mosaicRule for a reducer name ("max") or an ee.Reducer
    (ee.Reducer.max()): overlapping rasters combined by that operation."""
    name = _reducer_name(reducer).strip().lower()
    name = _EE_NAMES.get(name, name)
    if name not in _OPS:
        raise ValueError("An ArcGIS image service combines rasters by first, last, min, max, mean, sum, blend; "
                         "got {!r}.".format(_reducer_name(reducer)))
    return {"mosaicMethod": "esriMosaicNone", "mosaicOperation": _OPS[name]}
