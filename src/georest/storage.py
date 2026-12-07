"""Where outputs go, and reading them back in place.

georest makes files locally (HRRR and WindNinja wind, lidar rasters, COGs,
GeoParquet), and they are most useful where other people and tools can
reach them: a cloud bucket. A :class:`Store` is a local folder or a URL
prefix in any of these:

- ``gs://bucket/prefix``: Google Cloud Storage (the only store Earth Engine
  reads: ``ee.Image.loadGeoTIFF`` and COG-backed assets);
- ``s3://bucket/prefix``: Amazon S3, and S3-compatible stores (MinIO,
  Cloudflare R2, Wasabi, Ceph) with ``storage_options={"endpoint_url":
  ...}``;
- ``az://container/prefix`` (or ``abfs://``): Azure Blob Storage, with
  ``storage_options={"account_name": ...}``;
- ``https://...``: read anywhere; written by HTTP PUT where the server
  takes it (WebDAV, pre-signed URLs);
- ``memory://...``: in this process only (for tests).

Writing uses fsspec and each store's standard sign-in (gcloud's
application default login, AWS profiles and environment variables, Azure's
environment variables or CLI login); ``storage_options`` passes anything
else. Everything written reads back in place: ``Map.addLayer("gs://...")``
draws it, and Query and Chart area read its values, by range requests
through GDAL with the same credentials (:func:`gdal_env`).

Example::

    from georest import storage

    out = storage.Store("s3://my-bucket/lidar")
    out.put("chm.tif", "boulder/chm.tif")
    out.path("boulder/chm.tif")        # "s3://my-bucket/lidar/boulder/chm.tif"

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import urllib.parse
from typing import Any

__all__ = ["Store", "upload", "download", "gdal_path", "gdal_env", "filesystem", "open_raster", "rasterio_env",
           "PROTOCOLS"]

#: the URL schemes a Store takes, and what each is
PROTOCOLS = {
    "gs": "Google Cloud Storage",
    "s3": "Amazon S3 or an S3-compatible store (endpoint_url)",
    "az": "Azure Blob Storage",
    "abfs": "Azure Blob Storage (Data Lake)",
    "https": "a web server (read; write by HTTP PUT)",
    "http": "a web server (read; write by HTTP PUT)",
    "memory": "this process's memory (tests)",
}

_SIGN_IN = {
    "gs": "sign in with `gcloud auth application-default login`, or set GOOGLE_APPLICATION_CREDENTIALS to a "
          "service account key",
    "s3": "set AWS_PROFILE, or AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY (storage_options={'key': ..., "
          "'secret': ...} also works; add 'endpoint_url' for an S3-compatible store)",
    "az": "set AZURE_STORAGE_ACCOUNT_NAME and AZURE_STORAGE_ACCOUNT_KEY (or a SAS token), or sign in with "
          "`az login`; storage_options={'account_name': ..., ...} also works",
    "abfs": "as for az://",
    "https": "give the server's headers as storage_options={'headers': {...}}",
    "http": "give the server's headers as storage_options={'headers': {...}}",
    "memory": "",
}

_FS: dict[tuple, Any] = {}
#: storage options given for a store URL prefix: what is read later from
#: under it (a COG, a vector file, lidar) uses them too
_OPTIONS: dict[str, dict] = {}


def remember(prefix: str, storage_options: dict | None) -> None:
    """Keep ``storage_options`` for everything under the store URL ``prefix``
    (a Store does this), so readers given only a URL find them."""
    if storage_options:
        _OPTIONS[str(prefix).rstrip("/")] = dict(storage_options)


def options_for(url: str, storage_options: dict | None = None) -> dict:
    """The storage options for ``url``: those given, else those remembered for
    the longest prefix it is under."""
    if storage_options:
        return dict(storage_options)
    s = str(url)
    best = ""
    for prefix in _OPTIONS:
        if (s == prefix or s.startswith(prefix + "/")) and len(prefix) > len(best):
            best = prefix
    return dict(_OPTIONS.get(best, {}))


def _scheme(url: str) -> str | None:
    s = str(url)
    if "://" not in s:
        return None
    return s.split("://", 1)[0].lower()


def _options_key(options: dict | None) -> tuple:
    return tuple(sorted((k, json.dumps(v, sort_keys=True, default=str)) for k, v in (options or {}).items()))


def filesystem(url: str, storage_options: dict | None = None):
    """The fsspec filesystem for a store URL (one per store and options, kept
    for the process: signing in takes seconds)."""
    import fsspec
    protocol = _scheme(url)
    if protocol not in PROTOCOLS:
        raise ValueError(_unknown(url))
    opts = options_for(url, storage_options)
    if protocol in ("s3",) and "endpoint_url" in opts:
        opts.setdefault("client_kwargs", {})["endpoint_url"] = opts.pop("endpoint_url")
    key = (protocol, _options_key(opts))
    if key not in _FS:
        _FS[key] = fsspec.filesystem("az" if protocol == "abfs" else protocol, **opts)
    return _FS[key]


def _unknown(url) -> str:
    return (f"{url!r} is not a store georest writes to. A store is a local folder or "
            + ", ".join(f"{p}:// ({what})" for p, what in PROTOCOLS.items() if p not in ("http", "memory"))
            + ".")


def gdal_path(url: str) -> str:
    """The path GDAL reads a store's object at, in place: ``/vsigs/``,
    ``/vsis3/``, ``/vsiaz/`` or ``/vsicurl/``; local paths unchanged."""
    s = str(url)
    protocol = _scheme(s)
    rest = s.split("://", 1)[1] if protocol else s
    if protocol == "gs":
        return "/vsigs/" + rest
    if protocol == "s3":
        return "/vsis3/" + rest
    if protocol in ("az", "abfs"):
        return "/vsiaz/" + rest
    if protocol in ("http", "https"):
        return "/vsicurl/" + s
    if protocol == "memory":
        raise ValueError("GDAL cannot read memory:// objects; fetch them first.")
    return s


def _gcs_env() -> dict:
    """GDAL settings that read Cloud Storage with the same sign-in fsspec and
    google-cloud-storage use. GDAL reads a service account key itself, but
    not gcloud's own login (an "authorized_user" file), so its refresh token
    is passed on."""
    path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not path:
        root = os.environ.get("CLOUDSDK_CONFIG") or (
            os.path.join(os.environ["APPDATA"], "gcloud") if os.name == "nt" and os.environ.get("APPDATA")
            else os.path.join(os.path.expanduser("~"), ".config", "gcloud"))
        path = os.path.join(root, "application_default_credentials.json")
        if not os.path.exists(path):
            return {}
    try:
        info = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if info.get("type") == "authorized_user" and info.get("refresh_token"):
        return {"GS_OAUTH2_REFRESH_TOKEN": info["refresh_token"], "GS_OAUTH2_CLIENT_ID": info.get("client_id", ""),
                "GS_OAUTH2_CLIENT_SECRET": info.get("client_secret", ""), "CPL_GS_CREDENTIALS_FILE": ""}
    if info.get("type") == "service_account":
        return {"GOOGLE_APPLICATION_CREDENTIALS": str(path)}
    return {}


def gdal_env(url: str, storage_options: dict | None = None) -> dict:
    """GDAL settings for reading ``url`` in place with the store's credentials
    (``rasterio.Env(**gdal_env(url))``). ``{}`` when GDAL needs nothing
    beyond its own defaults (a public https URL, or AWS credentials GDAL
    finds itself)."""
    protocol = _scheme(url)
    opts = options_for(url, storage_options)
    if protocol == "gs":
        if opts.get("token") == "anon" or opts.get("anon"):
            return {"GS_NO_SIGN_REQUEST": "YES"}
        return _gcs_env()
    if protocol == "s3":
        env: dict[str, str] = {}
        if opts.get("anon"):
            return {"AWS_NO_SIGN_REQUEST": "YES"}
        endpoint = opts.get("endpoint_url") or (opts.get("client_kwargs") or {}).get("endpoint_url")
        if endpoint:
            u = urllib.parse.urlsplit(endpoint)
            env["AWS_S3_ENDPOINT"] = u.netloc or u.path
            env["AWS_HTTPS"] = "NO" if u.scheme == "http" else "YES"
            env["AWS_VIRTUAL_HOSTING"] = "FALSE"
        if opts.get("key"):
            env["AWS_ACCESS_KEY_ID"] = str(opts["key"])
        if opts.get("secret"):
            env["AWS_SECRET_ACCESS_KEY"] = str(opts["secret"])
        if opts.get("token"):
            env["AWS_SESSION_TOKEN"] = str(opts["token"])
        if opts.get("profile"):
            env["AWS_PROFILE"] = str(opts["profile"])
        region = opts.get("region_name") or (opts.get("client_kwargs") or {}).get("region_name")
        if region:
            env["AWS_REGION"] = str(region)
        return env
    if protocol in ("az", "abfs"):
        if opts.get("anon"):
            return {"AZURE_NO_SIGN_REQUEST": "YES"}
        env = {}
        if opts.get("account_name"):
            env["AZURE_STORAGE_ACCOUNT"] = str(opts["account_name"])
        if opts.get("account_key"):
            env["AZURE_STORAGE_ACCESS_KEY"] = str(opts["account_key"])
        if opts.get("sas_token"):
            env["AZURE_STORAGE_SAS_TOKEN"] = str(opts["sas_token"]).lstrip("?")
        if opts.get("connection_string"):
            env["AZURE_STORAGE_CONNECTION_STRING"] = str(opts["connection_string"])
        return env
    if protocol in ("http", "https") and opts.get("headers"):
        return {"GDAL_HTTP_HEADERS": "\r\n".join(f"{k}: {v}" for k, v in opts["headers"].items())}
    return {}


def _failed(e: Exception, action: str, where: str, protocol: str | None) -> Exception:
    how = _SIGN_IN.get(protocol or "", "")
    msg = f"Could not {action} {where}: {e}."
    if how and (isinstance(e, PermissionError) or "403" in str(e) or "401" in str(e)
                or "credential" in str(e).lower()):
        msg += f" To sign in: {how}."
    return type(e)(msg) if isinstance(e, (PermissionError, FileNotFoundError, OSError)) else RuntimeError(msg)


class Store:
    """A local folder or a store URL prefix (``gs://``, ``s3://``, ``az://``,
    ``https://``): where named files go, whether they are there yet, putting
    them there whole, and reading them back.

    Args:
        out: A folder, a store URL prefix, or a Store (returned as is by
            :meth:`of`).
        storage_options: fsspec options for the store (``endpoint_url`` for
            an S3-compatible store, ``key``/``secret``, ``profile``,
            ``account_name``, ``anon=True`` for a public bucket, ...). Also
            given to GDAL when it reads the files back (:meth:`gdal_env`).
    """

    def __init__(self, out: Any, storage_options: dict | None = None):
        if isinstance(out, Store):
            self.__dict__.update(out.__dict__)
            return
        text = str(out)
        self.storage_options = dict(storage_options or {})
        self.protocol = _scheme(text)
        if self.protocol is None or (len(self.protocol) == 1 and os.name == "nt"):  # C:\ is a folder
            self.protocol, self.root, self.base = None, pathlib.Path(out), str(out)
            self._fs = None
            return
        if self.protocol not in PROTOCOLS:
            raise ValueError(_unknown(text))
        self.root = None
        self.base = text.rstrip("/")
        self._fs = None
        remember(self.base, self.storage_options)

    @classmethod
    def of(cls, out: Any, storage_options: dict | None = None) -> "Store":
        return out if isinstance(out, Store) else cls(out, storage_options)

    def __repr__(self):
        return f"Store({self.base!r})"

    # where things are
    @property
    def fs(self):
        if self._fs is None and self.protocol:
            self._fs = filesystem(self.base, self.storage_options)
        return self._fs

    @property
    def is_local(self) -> bool:
        return self.root is not None

    def path(self, name: str) -> str:
        """The file's full path: a local path or a store URL."""
        if self.root is not None:
            return str(self.root / name)
        return f"{self.base}/{str(name).lstrip('/')}"

    def _key(self, name: str) -> str:
        """The fsspec path (no scheme) for HTTP stores keeps the scheme."""
        full = self.path(name)
        if self.protocol in ("http", "https"):
            return full
        return full.split("://", 1)[1]

    def url(self, name: str) -> str:
        """The HTTPS URL of the object (readable by anyone only when the
        object is public)."""
        full = self.path(name)
        if self.root is not None:
            return pathlib.Path(full).resolve().as_uri()
        bucket, _, key = full.split("://", 1)[1].partition("/")
        if self.protocol == "gs":
            return f"https://storage.googleapis.com/{bucket}/{key}"
        if self.protocol == "s3":
            endpoint = self.storage_options.get("endpoint_url") or (
                self.storage_options.get("client_kwargs") or {}).get("endpoint_url")
            if endpoint:
                return f"{endpoint.rstrip('/')}/{bucket}/{key}"
            return f"https://{bucket}.s3.amazonaws.com/{key}"
        if self.protocol in ("az", "abfs"):
            account = self.storage_options.get("account_name") or os.environ.get("AZURE_STORAGE_ACCOUNT_NAME") or \
                os.environ.get("AZURE_STORAGE_ACCOUNT")
            if not account:
                raise ValueError("An Azure URL needs the storage account: storage_options={'account_name': ...}.")
            return f"https://{account}.blob.core.windows.net/{bucket}/{key}"
        return full

    def gdal_path(self, name: str) -> str:
        """The path GDAL reads the file at in place."""
        return gdal_path(self.path(name))

    def gdal_env(self) -> dict:
        """GDAL settings for reading this store's files with its credentials."""
        return gdal_env(self.base, self.storage_options) if self.protocol else {}

    # what is there
    def exists(self, name: str) -> bool:
        if self.root is not None:
            return (self.root / name).exists()
        try:
            return bool(self.fs.exists(self._key(name)))
        except Exception as e:  # noqa: BLE001
            raise _failed(e, "check", self.path(name), self.protocol) from e

    def list(self, prefix: str = "") -> list[str]:
        """Every file's name under ``prefix``, sorted."""
        if self.root is not None:
            base = self.root / prefix if prefix else self.root
            if not base.exists():
                return []
            files = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file()]
            return sorted(p.relative_to(self.root).as_posix() for p in files if not p.name.endswith(".part"))
        top = self._key(prefix) if prefix else self._key("").rstrip("/")
        try:
            found = self.fs.find(top)
        except FileNotFoundError:
            return []
        base = self._key("").rstrip("/") + "/"
        out = []
        for f in found:
            f = str(f)
            if self.protocol == "memory":
                f = f.lstrip("/")
                base = base.lstrip("/")
            out.append(f[len(base):] if f.startswith(base) else f)
        return sorted(out)

    # moving files
    def put(self, local: Any, name: str) -> str:
        """Put a local file at ``name``, whole (never a half-written file
        under the final name). Returns its full path."""
        if self.root is not None:
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(dst.name + ".part")
            shutil.copyfile(local, part)
            os.replace(part, dst)
            return str(dst)
        try:
            self.fs.put_file(str(local), self._key(name))
        except Exception as e:  # noqa: BLE001
            raise _failed(e, "write", self.path(name), self.protocol) from e
        return self.path(name)

    def fetch(self, name: str, local: Any) -> str:
        """A local copy of a stored file (a local store's own path)."""
        if self.root is not None:
            return str(self.root / name)
        try:
            pathlib.Path(local).parent.mkdir(parents=True, exist_ok=True)
            self.fs.get_file(self._key(name), str(local))
        except Exception as e:  # noqa: BLE001
            raise _failed(e, "read", self.path(name), self.protocol) from e
        return str(local)

    def open(self, name: str, mode: str = "rb"):
        """An open file for reading in place (fsspec reads by range)."""
        if self.root is not None:
            return open(self.root / name, mode)
        return self.fs.open(self._key(name), mode)


def upload(local: Any, dest: str, storage_options: dict | None = None) -> str:
    """Put one local file at a store URL (or local path). Returns ``dest``."""
    parent, _, name = str(dest).rstrip("/").rpartition("/")
    if not parent or parent.endswith(":/"):
        raise ValueError(f"{dest!r} needs a folder or bucket and a file name.")
    return Store(parent, storage_options).put(local, name)


def download(src: str, local: Any, storage_options: dict | None = None) -> str:
    """A local copy of one file at a store URL. Returns the local path."""
    parent, _, name = str(src).rstrip("/").rpartition("/")
    return Store(parent, storage_options).fetch(name, local)


@contextlib.contextmanager
def open_raster(url: Any, storage_options: dict | None = None):
    """A rasterio dataset for a raster anywhere (a local path or any store
    URL), read in place with the store's credentials::

        with storage.open_raster("gs://bucket/chm.tif") as d:
            heights = d.read(1)
    """
    import rasterio
    s = str(url)
    if "://" not in s:
        with rasterio.open(s) as d:
            yield d
        return
    with rasterio_env(gdal_env(s, storage_options)):
        with rasterio.open(gdal_path(s)) as d:
            yield d


#: AWS settings rasterio takes only through its AWS session, not as GDAL settings
_AWS_SESSION_KEYS = {"AWS_ACCESS_KEY_ID": "aws_access_key_id", "AWS_SECRET_ACCESS_KEY": "aws_secret_access_key",
                     "AWS_SESSION_TOKEN": "aws_session_token", "AWS_PROFILE": "profile_name",
                     "AWS_REGION": "region_name"}


def rasterio_env(env: dict | None = None, **more):
    """A ``rasterio.Env`` with GDAL settings (``gdal_env``'s): AWS keys,
    profile and region go through rasterio's AWS session, which is the only
    way rasterio takes them; the rest (endpoints, headers) as GDAL settings."""
    import rasterio
    settings = {**dict(env or {}), **more}
    session_args = {arg: settings.pop(k) for k, arg in _AWS_SESSION_KEYS.items() if k in settings}
    unsigned = str(settings.get("AWS_NO_SIGN_REQUEST", "")).upper() == "YES"
    if session_args or unsigned:
        from rasterio.session import AWSSession
        endpoint = settings.get("AWS_S3_ENDPOINT")
        if endpoint:
            session_args["endpoint_url"] = endpoint
        if unsigned:
            session_args["aws_unsigned"] = True
        return rasterio.Env(session=AWSSession(**session_args), **settings)
    return rasterio.Env(**settings)
