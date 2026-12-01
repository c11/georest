"""What a STAC asset opens as in georest (georest.cloud.open opens it).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import re
import urllib.parse

#: what each opens_as value is, for messages
KINDS = {
    "cog": "a Cloud Optimized GeoTIFF",
    "raster": "a raster GDAL reads (checked like a COG)",
    "zarr": "a Zarr store",
    "geoparquet": "a GeoParquet table",
    "flatgeobuf": "a FlatGeobuf file",
    "pmtiles-vector": "a vector PMTiles archive",
    "pmtiles-raster": "a raster PMTiles archive",
    "copc": "a Cloud Optimized Point Cloud (lidar)",
    "vector": "a vector file GDAL reads",
}

_SKIP_ROLES = {"thumbnail", "overview", "metadata", "visual-thumbnail"}
_VECTOR_TYPES = ("application/geo+json", "application/geopackage+sqlite3", "application/x-shapefile",
                 "application/vnd.google-earth.kml+xml", "application/vnd.google-earth.kmz")
_VECTOR_EXT = (".geojson", ".gpkg", ".kml", ".kmz", ".shp", ".zip")


def _path(href) -> str:
    return urllib.parse.urlsplit(str(href)).path.lower().rstrip("/")


def opens_as(asset: dict) -> str | None:
    """"cog", "raster", "zarr", "geoparquet", "flatgeobuf", "pmtiles-vector",
    "pmtiles-raster", "copc", "vector", or None (thumbnails, metadata, styles,
    JSON). By media type first, the file extension second."""
    t = str(asset.get("type") or "").lower()
    roles = {str(r).lower() for r in asset.get("roles") or []}
    path = _path(asset.get("href", ""))
    if roles & _SKIP_ROLES and not roles & {"data"}:
        return None
    if "pmtiles" in t or path.endswith(".pmtiles"):
        tile = str(asset.get("pmtiles:tile_type") or "").lower()
        if tile in ("png", "jpg", "jpeg", "webp", "avif") or "raster" in roles:
            return "pmtiles-raster"
        return "pmtiles-vector"
    if "copc" in t or path.endswith(".copc.laz"):
        return "copc"
    if "zarr" in t or path.endswith(".zarr"):
        return "zarr"
    if "parquet" in t or path.endswith((".parquet", ".geoparquet")):
        return "geoparquet"
    if "flatgeobuf" in t or path.endswith(".fgb"):
        return "flatgeobuf"
    if t.startswith("image/tiff") or t.startswith("image/vnd.stac.geotiff"):
        return "cog" if re.search(r"cloud-optimized", t) else "raster"
    if t in ("image/jp2", "application/x-hdf5", "application/x-hdf", "application/x-netcdf"):
        return "raster"
    if any(t.startswith(v) for v in _VECTOR_TYPES):
        return "vector"
    if t:
        if t.startswith("image/") or "json" in t or "xml" in t or t.startswith("text/"):
            return None
    if path.endswith((".tif", ".tiff")):
        return "raster"
    if path.endswith((".jp2", ".nc", ".h5", ".hdf", ".grib2", ".grb2")):
        return "raster"
    if path.endswith(_VECTOR_EXT):
        return "vector"
    return None
