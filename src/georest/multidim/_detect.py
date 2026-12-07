"""Is it multidimensional? Telling a Zarr store, a NetCDF or HDF5 file, a
Kerchunk reference or an xarray object from its name, with the standard
library only (Map.addLayer asks before anything is opened).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import os
import re
import urllib.parse

#: NetCDF (classic and netCDF-4) and HDF5 file names
NETCDF_EXTENSIONS = (".nc", ".nc4", ".netcdf", ".cdf", ".h5", ".hdf5", ".he5")
#: names that mark a JSON file as a Kerchunk (virtual Zarr) reference
KERCHUNK_SUFFIXES = (".kerchunk.json", ".refs.json", ".ref.json", ".kerchunk")
#: NetCDF and HDF5 media types (STAC assets)
NETCDF_TYPES = ("application/x-netcdf", "application/netcdf", "application/x-hdf5", "application/x-hdf")

_ZARR = re.compile(r"\.zarr(/|$)", re.I)
_REFS_HEAD = re.compile(r'^\s*\{\s*"(version|refs|templates|gen|\.zgroup|\.zattrs|\.zmetadata)"\s*:')
_ZARR_MARKERS = ("zarr.json", ".zgroup", ".zarray", ".zmetadata")


def _path_of(s: str) -> tuple:
    """(path, local) for a path or URL: the URL's path without its query."""
    u = urllib.parse.urlsplit(s)
    if u.scheme and len(u.scheme) > 1:
        return u.path.rstrip("/"), False
    return s.rstrip("/\\"), True


def is_xarray(obj) -> bool:
    """An xarray Dataset or DataArray (told without importing xarray)."""
    return type(obj).__module__.split(".")[0] == "xarray" and type(obj).__name__ in ("Dataset", "DataArray")


def _sniff_refs(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as fh:
            head = fh.read(512)
    except (OSError, UnicodeDecodeError):
        return False
    return bool(_REFS_HEAD.match(head))


_BUCKETS = ("gs://", "s3://", "az://", "abfs://")
_PROBED: dict = {}


def _bucket_is_zarr(url: str, storage_options=None) -> bool:
    """Whether a bucket URL with no file extension holds Zarr metadata (a
    store named without .zarr): asked once per URL, with the store's
    sign-in, then anonymously (a public bucket)."""
    key = (url, repr(sorted((storage_options or {}).items())))
    if key in _PROBED:
        return _PROBED[key]
    found = False
    from ..storage import filesystem, options_for
    base = url.rstrip("/").split("://", 1)[1]
    opts = options_for(url, storage_options)
    for attempt in (opts, {**opts, "anon": True} if url.startswith(("s3://", "az://", "abfs://")) else
                    {**opts, "token": "anon"}):
        try:
            fs = filesystem(url, attempt)
            if any(fs.exists(f"{base}/{m}") for m in _ZARR_MARKERS):
                found = True
                break
        except Exception:  # noqa: BLE001 - no answer means not a store georest can tell
            continue
    _PROBED[key] = found
    return found


def kind_of(src, storage_options=None) -> str | None:
    """"zarr", "netcdf" (NetCDF or HDF5), "kerchunk" (a reference file), or
    None for anything else. Local paths are looked at (a folder holding Zarr
    metadata, a JSON file that starts like a reference); a bucket URL with
    no file extension is asked for Zarr metadata (once); web URLs only by
    name."""
    if not isinstance(src, (str, os.PathLike)):
        return None
    s = str(src).strip()
    if not s or s[:1] in ("{", "["):
        return None
    path, local = _path_of(s)
    low = path.lower()
    if _ZARR.search(low + "/"):
        return "zarr"
    if low.endswith(NETCDF_EXTENSIONS):
        return "netcdf"
    if low.endswith(KERCHUNK_SUFFIXES):
        return "kerchunk"
    if local:
        if os.path.isdir(path) and any(os.path.exists(os.path.join(path, m)) for m in _ZARR_MARKERS):
            return "zarr"
        if low.endswith(".json") and os.path.isfile(path) and _sniff_refs(path):
            return "kerchunk"
    elif s.lower().startswith(_BUCKETS) and "." not in low.rsplit("/", 1)[-1] and low.count("/") >= 1:
        if _bucket_is_zarr(s, storage_options):
            return "zarr"
    return None


def is_multidim(obj) -> bool:
    """Whether georest.multidim opens ``obj``: a Zarr store, a NetCDF or HDF5
    file, a Kerchunk reference (a path or URL), or an xarray object."""
    return is_xarray(obj) or kind_of(obj) is not None
