"""Is it a COG? Checked when a file is opened, by reading its header only.

The rules (the user's): convert only local files; a small remote file that
is not a COG gets a warning and is served; a large one, or one whose size
cannot be read, is not served. Remote files are never converted
automatically, because converting means downloading the whole file.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import urllib.request
import warnings

import rasterio
from rio_cogeo.cogeo import cog_validate

#: GDAL settings for reading remote files by range requests
GDAL_DEFAULTS = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR"}

_VSI = ("/vsicurl/", "/vsis3/", "/vsigs/", "/vsiaz/", "/vsiadls/", "/vsioss/", "/vsiswift/")


def gdal_path(src) -> str:
    """The path GDAL reads: s3://, gs:// and az:// become /vsis3/, /vsigs/ and /vsiaz/,
    http(s) URLs /vsicurl/; local paths and /vsi paths are unchanged."""
    s = str(src)
    if s.startswith("s3://"):
        return "/vsis3/" + s[5:]
    if s.startswith("gs://"):
        return "/vsigs/" + s[5:]
    if s.startswith(("az://", "abfs://")):
        return "/vsiaz/" + s.split("://", 1)[1]
    if s.startswith(("http://", "https://")):
        return "/vsicurl/" + s
    return s


def is_remote(src) -> bool:
    return gdal_path(src).startswith(_VSI)


def cache_dir() -> pathlib.Path:
    """Where converted local files go: $GEOREST_CACHE/cog, else
    ~/.cache/georest/cog."""
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    d = pathlib.Path(root) / "cog"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _limit() -> int:
    return sys.modules["georest.cog"].REMOTE_NON_COG_MAX_BYTES


def _setting(name, env, default=None):
    return env.get(name, os.environ.get(name, default))


def _http_url(path, env) -> str | None:
    """An http(s) URL that answers HEAD for a remote path, honoring the same
    endpoint settings GDAL uses; None for kinds it cannot address."""
    if path.startswith("/vsicurl/"):
        return path[len("/vsicurl/"):]
    if path.startswith("/vsis3/"):
        bucket, _, key = path[len("/vsis3/"):].partition("/")
        endpoint = _setting("AWS_S3_ENDPOINT", env, "s3.amazonaws.com")
        scheme = "http" if str(_setting("AWS_HTTPS", env, "YES")).upper() in ("NO", "FALSE", "0") else "https"
        if str(_setting("AWS_VIRTUAL_HOSTING", env, "TRUE")).upper() in ("FALSE", "NO", "0"):
            return f"{scheme}://{endpoint}/{bucket}/{key}"
        return f"{scheme}://{bucket}.{endpoint}/{key}"
    if path.startswith("/vsigs/"):
        endpoint = _setting("CPL_GS_ENDPOINT", env, "https://storage.googleapis.com/")
        return endpoint.rstrip("/") + "/" + path[len("/vsigs/"):]
    return None


def remote_size(path, env=None) -> int | None:
    """The remote file's size in bytes from a HEAD request, or None when it
    cannot be read (no Content-Length, a signed bucket, an unknown kind)."""
    url = _http_url(path, env or {})
    if not url:
        return None
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=30) as r:
            n = r.headers.get("Content-Length")
            return int(n) if n is not None else None
    except (OSError, ValueError):
        return None


def _cached_copy(src) -> pathlib.Path:
    st = os.stat(src)
    key = hashlib.sha1(f"{os.path.abspath(src)}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
    return cache_dir() / f"{key}.tif"


def checked_path(src, gdal_env=None) -> str:
    """The path to read for ``src``, after checking that it is a COG.

    - no coordinate system: ValueError (it cannot be placed on a map);
    - a valid COG: read as is;
    - a local file that is not a COG: converted once into ``cache_dir()``
      (a note is printed) and read from there; an edited file converts again;
    - a remote file that is not a COG, at most ``REMOTE_NON_COG_MAX_BYTES``:
      read as is, with a warning;
    - larger, or of unknown size: ValueError, naming the fix.

    ``gdal_env`` holds GDAL settings for this file (credentials, endpoints).
    """
    src = str(src)
    env = dict(gdal_env or {})
    path = gdal_path(src)
    remote = is_remote(src)
    if not remote and not os.path.exists(path):
        raise FileNotFoundError(f"No file at {src}.")
    from ..storage import rasterio_env
    with rasterio_env({**GDAL_DEFAULTS, **env}):
        with rasterio.open(path) as ds:
            if ds.crs is None:
                raise ValueError(f"{src} has no coordinate system, so it cannot be placed on a map. Give it one "
                                 "(for example with rasterio, or gdal_edit.py -a_srs) and add it again.")
        valid = cog_validate(path, quiet=True)[0]
    if valid:
        return path
    if not remote:
        copy = _cached_copy(path)
        if not copy.exists():
            from ._write import to_cog
            tmp = copy.with_suffix(".partial.tif")
            to_cog(path, tmp)
            os.replace(tmp, copy)
            print(f"Converted {src} to a COG at {copy} (it was not one).", flush=True)
        return str(copy)
    size = remote_size(path, env)
    limit = _limit()
    fix = (f"Convert it once with georest.cog.to_cog({src!r}, 'local_or_bucket_path.tif') and add the COG "
           "instead.")
    if size is None or size > limit:
        what = "unknown size" if size is None else f"{size:,} bytes"
        raise ValueError(f"{src} is not a COG and is {what}, over the {limit:,} byte limit for remote files that "
                         f"are not COGs (georest.cog.REMOTE_NON_COG_MAX_BYTES), so it is not served: each view "
                         f"would read most of the file. {fix}")
    warnings.warn(f"{src} is not a COG, so each view reads more of it than it would from a COG ({size:,} bytes). "
                  f"It is served anyway because it is small. {fix}", UserWarning, stacklevel=2)
    return path
