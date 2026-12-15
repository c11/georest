"""Tile archives: PMTiles and MBTiles, raster and vector, read in place.

A tile archive is a pyramid of map tiles in one file. georest reads two:

- PMTiles (``.pmtiles``): one file laid out for range requests, so it is
  read in place, a few small reads per tile, from a local path,
  ``https://``, ``gs://``, ``s3://`` (and S3-compatible stores) or
  ``az://``, with the store's own sign-in (``georest.storage``).
- MBTiles (``.mbtiles``): a SQLite database, read from a local file.

What the tiles are is in the archive: pictures (PNG, JPEG, WebP or AVIF)
or vector tiles (MVT).

- A raster archive goes on the map as a tile layer, served by the local view
  server (``/pmtiles/<id>/{z}/{x}/{y}``). Its Query and Chart area read the
  tile colors, as for any tile layer: give ``classLegendDict`` (or
  ``palette`` with ``min`` and ``max``) in the viz, or ``autoViz`` to use
  the legend the archive's metadata carries (:func:`archive_viz`).
- A vector archive opens as a ``georest.vector.VectorSource`` (GDAL's
  PMTiles and MBTiles drivers), read by area at the archive's deepest zoom:
  ``Map.addLayer`` draws, queries and charts it like any vector file, and
  ``read(bbox=...)`` gives its features for analysis. A feature that crosses
  tiles comes back once per tile it is in, as vector tiles store it.

Example::

    from georest import tilearchive
    from georest.cloud import sourcecoop
    from georest.view import Map

    # Sentinel-2 imagery of Riyadh as PMTiles, found on Source Cooperative
    found = sourcecoop.search("satellite pmtiles riyadh").iloc[0]
    url = sourcecoop.files(found["id"], "*.pmtiles")["url"].iloc[0]
    tiles = tilearchive.open_tiles(url)
    tiles.info()                     # format, kind, tile type, zooms, bounds
    Map.addLayer(url, {}, found["title"])

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import collections
import gzip
import json
import os
import pathlib
import threading
import urllib.parse
from typing import Any

from . import storage

__all__ = ["TileArchive", "PMTilesArchive", "MBTilesArchive", "open_tiles", "is_tile_archive", "archive_viz",
           "ARCHIVE_EXTENSIONS", "MEDIA_TYPES"]

#: file extensions of tile archives, and what each is
ARCHIVE_EXTENSIONS = {".pmtiles": "PMTiles", ".mbtiles": "MBTiles"}

#: the media type each tile type is served as
MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "avif": "image/avif",
               "mvt": "application/vnd.mapbox-vector-tile"}

#: PMTiles directories kept in memory per archive (each a few kilobytes)
DIRECTORY_CACHE = 256

_RASTER = ("png", "jpg", "webp", "avif")


def _ext(src: str) -> str:
    path = urllib.parse.urlsplit(str(src)).path if "://" in str(src) else str(src)
    p = path.lower().rstrip("/")
    for ext in ARCHIVE_EXTENSIONS:
        if p.endswith(ext):
            return ext
    return ""


def is_tile_archive(src: Any) -> bool:
    """Whether ``src`` is a tile archive (a :class:`TileArchive`, or a path
    or URL ending in ``.pmtiles`` or ``.mbtiles``)."""
    if isinstance(src, TileArchive):
        return True
    return isinstance(src, (str, os.PathLike)) and _ext(str(src)) != ""


def _stem(src: str) -> str:
    path = urllib.parse.urlsplit(src).path if "://" in src else src
    name = pathlib.PurePath(path.replace("\\", "/")).name
    ext = _ext(name)
    return name[: -len(ext)] if ext else name


class TileArchive:
    """A tile archive, read in place. Use :func:`open_tiles`."""

    format = ""

    def __init__(self, src: Any, storage_options: dict | None = None):
        self.src = str(src)
        self.storage_options = dict(storage_options or {})

    def __repr__(self):
        return f"{type(self).__name__}({self.src!r})"

    def info(self) -> dict:
        """``{"name", "format": "pmtiles" | "mbtiles", "kind": "raster" |
        "vector", "tile_type": "png" | "jpg" | "webp" | "avif" | "mvt",
        "media_type", "min_zoom", "max_zoom", "bounds": [west, south, east,
        north] in degrees, "center": [lon, lat, zoom] or None}``."""
        raise NotImplementedError

    def metadata(self) -> dict:
        """The archive's own metadata (its name, attribution, vector layers,
        and whatever its maker wrote)."""
        raise NotImplementedError

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        """The tile at ``z``/``x``/``y`` (rows from the north, as web maps
        count them), uncompressed; None where the archive has none."""
        raise NotImplementedError

    @property
    def is_vector(self) -> bool:
        return self.info()["kind"] == "vector"

    def vector_source(self, layer: Any = None):
        """The archive's features as a ``georest.vector.VectorSource``
        (``layer`` names one of its vector layers; the first by default).
        Raises ``ValueError`` for a raster archive."""
        if not self.is_vector:
            raise ValueError(f"{self.src} holds {self.info()['tile_type']} pictures, not vector tiles: it goes on "
                             "the map as a tile layer and has no features to read.")
        from .vector import VectorSource
        return VectorSource(self.src, layer=layer, storage_options=self.storage_options)


# --------------------------------------------------------------------------
# PMTiles
# --------------------------------------------------------------------------

_PM_TYPES = {1: "mvt", 2: "png", 3: "jpg", 4: "webp", 5: "avif"}


class PMTilesArchive(TileArchive):
    """A PMTiles archive (version 3), read by range requests: the header
    once, each directory once (kept for the next tiles), then each tile.

    Args:
        src: A local path, or an ``https://``, ``gs://``, ``s3://`` or
            ``az://`` URL.
        storage_options: Options for the store (``endpoint_url``, ``anon``,
            ``headers``, ...), as in ``georest.storage``.
        signer: For signed links (Planetary Computer): a callable returning
            ``(a readable link, its expiry)``, called before each read so a
            fresh signature is used once the old one runs out.
    """

    format = "pmtiles"

    def __init__(self, src: Any, storage_options: dict | None = None, signer=None):
        super().__init__(src, storage_options)
        self.signer = signer
        self._lock = threading.Lock()
        self._dirs: collections.OrderedDict = collections.OrderedDict()
        self._file = None
        self._whole = None
        remote = "://" in self.src
        if not remote and not os.path.exists(self.src):
            raise FileNotFoundError(f"No file at {self.src}.")
        from pmtiles.tile import MagicNumberNotFound, SpecVersionUnsupported, deserialize_header
        head = self._read(0, 127)
        try:
            self._header = deserialize_header(head)
        except (MagicNumberNotFound, UnicodeDecodeError, IndexError, ValueError):
            raise ValueError(f"{self.src} is not a PMTiles archive (it does not start with the PMTiles "
                             "header). Check the path, or open the file by what it is.") from None
        except SpecVersionUnsupported:
            raise ValueError(f"{self.src} is a PMTiles archive of an older version; georest reads version 3. "
                             "Convert it with `pmtiles convert old.pmtiles new.pmtiles`.") from None
        self._meta = None

    # reading bytes, from wherever the archive is
    def _href(self) -> str:
        if self.signer is not None:
            return str(self.signer()[0])
        return self.src

    def _read(self, offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if "://" not in self.src:
            with self._lock:
                if self._file is None:
                    self._file = open(self.src, "rb")  # noqa: SIM115 - kept open for every tile read
                self._file.seek(offset)
                return self._file.read(length)
        if self._whole is not None:
            return self._whole[offset:offset + length]
        href = self._href()
        fs = storage.filesystem(href, self.storage_options)
        path = href if href.split("://", 1)[0].lower() in ("http", "https") else href.split("://", 1)[1]
        try:
            data = fs.cat_file(path, start=offset, end=offset + length)
        except FileNotFoundError:
            raise FileNotFoundError(f"No file at {self.src}.") from None
        if len(data) > length:
            # the server ignored the range and sent the whole archive: keep it
            # rather than download it again for every tile
            import warnings
            warnings.warn(f"{self.src}: the server does not answer range requests, so the whole archive "
                          f"({len(data):,} bytes) was downloaded and is kept in memory. Serve it from a store "
                          "that does (any cloud bucket, most web servers) to read it in place.",
                          UserWarning, stacklevel=3)
            self._whole = data
            return data[offset:offset + length]
        return data

    def _directory(self, offset: int, length: int):
        from pmtiles.tile import deserialize_directory
        key = (offset, length)
        with self._lock:
            if key in self._dirs:
                self._dirs.move_to_end(key)
                return self._dirs[key]
        entries = deserialize_directory(self._decompress(self._read(offset, length),
                                                         self._header["internal_compression"]))
        with self._lock:
            self._dirs[key] = entries
            while len(self._dirs) > DIRECTORY_CACHE:
                self._dirs.popitem(last=False)
        return entries

    @staticmethod
    def _decompress(data: bytes, compression) -> bytes:
        """A directory as pmtiles' reader takes it: gzipped (as nearly every
        archive writes them; one written uncompressed is gzipped here)."""
        from pmtiles.tile import Compression
        if compression == Compression.NONE:
            return gzip.compress(data)
        if compression not in (Compression.GZIP, Compression.UNKNOWN):
            raise ValueError(f"PMTiles directories compressed with {compression.name} are not read by georest; "
                             "convert the archive with `pmtiles convert`, which writes gzip.")
        return data

    def info(self) -> dict:
        h = self._header
        tile_type = _PM_TYPES.get(h["tile_type"].value, "unknown")
        name = self.metadata().get("name") or _stem(self.src)
        center = [h["center_lon_e7"] / 1e7, h["center_lat_e7"] / 1e7, int(h["center_zoom"])]
        return {"name": str(name), "format": self.format, "kind": "vector" if tile_type == "mvt" else "raster",
                "tile_type": tile_type, "media_type": MEDIA_TYPES.get(tile_type, "application/octet-stream"),
                "min_zoom": int(h["min_zoom"]), "max_zoom": int(h["max_zoom"]),
                "bounds": [h["min_lon_e7"] / 1e7, h["min_lat_e7"] / 1e7, h["max_lon_e7"] / 1e7,
                           h["max_lat_e7"] / 1e7],
                "center": center}

    def metadata(self) -> dict:
        if self._meta is None:
            h = self._header
            raw = self._read(h["metadata_offset"], h["metadata_length"])
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            try:
                self._meta = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                self._meta = {}
        return self._meta

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        from pmtiles.tile import Compression, find_tile, zxy_to_tileid
        z, x, y = int(z), int(x), int(y)
        if z < 0 or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return None
        tile_id = zxy_to_tileid(z, x, y)
        h = self._header
        offset, length = h["root_offset"], h["root_length"]
        for _depth in range(4):
            entry = find_tile(self._directory(offset, length), tile_id)
            if entry is None:
                return None
            if entry.run_length == 0:
                offset, length = h["leaf_directory_offset"] + entry.offset, entry.length
                continue
            data = self._read(h["tile_data_offset"] + entry.offset, entry.length)
            if h["tile_compression"] == Compression.GZIP or data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            elif h["tile_compression"] not in (Compression.NONE, Compression.UNKNOWN):
                raise ValueError(f"{self.src} compresses its tiles with {h['tile_compression'].name}; georest "
                                 "reads uncompressed and gzip tiles. Convert it with `pmtiles convert`.")
            return data
        return None

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None


# --------------------------------------------------------------------------
# MBTiles
# --------------------------------------------------------------------------

_MB_FORMATS = {"png": "png", "jpg": "jpg", "jpeg": "jpg", "webp": "webp", "avif": "avif", "pbf": "mvt",
               "mvt": "mvt"}


class MBTilesArchive(TileArchive):
    """An MBTiles file (SQLite), read from a local path. Its tile rows are
    counted from the south (TMS); :meth:`tile` takes web map rows, counted
    from the north, as every other tile source here does."""

    format = "mbtiles"

    def __init__(self, src: Any, storage_options: dict | None = None):
        super().__init__(src, storage_options)
        if "://" in self.src:
            raise ValueError(f"{self.src}: an MBTiles file is a SQLite database, read from a local file. Download "
                             f"it first (georest.storage.download({self.src!r}, 'local.mbtiles')), or convert it "
                             "to PMTiles (`pmtiles convert in.mbtiles out.pmtiles`), which is read in place from "
                             "any store.")
        if not os.path.exists(self.src):
            raise FileNotFoundError(f"No file at {self.src}.")
        import sqlite3
        uri = pathlib.Path(os.path.abspath(self.src)).as_uri() + "?mode=ro"
        try:
            self._con = sqlite3.connect(uri, uri=True, check_same_thread=False)
            rows = self._con.execute("SELECT name, value FROM metadata").fetchall()
        except sqlite3.DatabaseError as e:
            raise ValueError(f"{self.src} is not an MBTiles file ({e}). Check the path.") from None
        self._lock = threading.Lock()
        self._meta = {str(k): v for k, v in rows}
        if "json" in self._meta:
            try:
                extra = json.loads(self._meta["json"])
                if isinstance(extra, dict):
                    self._meta = {**extra, **self._meta}
            except ValueError:
                pass
        self._info = None

    def metadata(self) -> dict:
        return dict(self._meta)

    def _zooms(self):
        lo, hi = self._meta.get("minzoom"), self._meta.get("maxzoom")
        if lo is None or hi is None:
            with self._lock:
                lo, hi = self._con.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
        return int(lo or 0), int(hi or 0)

    def _tile_type(self) -> str:
        fmt = str(self._meta.get("format") or "").lower()
        if fmt in _MB_FORMATS:
            return _MB_FORMATS[fmt]
        with self._lock:
            row = self._con.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
        data = bytes(row[0]) if row else b""
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "png"
        if data[:3] == b"\xff\xd8\xff":
            return "jpg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "webp"
        return "mvt"

    def info(self) -> dict:
        if self._info is None:
            lo, hi = self._zooms()
            tile_type = self._tile_type()
            bounds = self._meta.get("bounds")
            try:
                box = [float(v) for v in str(bounds).split(",")] if bounds else None
            except ValueError:
                box = None
            if not box or len(box) != 4:
                box = [-180.0, -85.0511287798, 180.0, 85.0511287798]
            center = self._meta.get("center")
            try:
                c = [float(v) for v in str(center).split(",")] if center else None
            except ValueError:
                c = None
            self._info = {"name": str(self._meta.get("name") or _stem(self.src)), "format": self.format,
                          "kind": "vector" if tile_type == "mvt" else "raster", "tile_type": tile_type,
                          "media_type": MEDIA_TYPES.get(tile_type, "application/octet-stream"),
                          "min_zoom": lo, "max_zoom": hi, "bounds": box,
                          "center": [c[0], c[1], int(c[2])] if c and len(c) == 3 else None}
        return dict(self._info)

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        z, x, y = int(z), int(x), int(y)
        if z < 0 or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return None
        with self._lock:
            row = self._con.execute("SELECT tile_data FROM tiles WHERE zoom_level = ? AND tile_column = ? AND "
                                    "tile_row = ?", (z, x, (2 ** z - 1) - y)).fetchone()
        if row is None:
            return None
        data = bytes(row[0])
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data

    def close(self) -> None:
        with self._lock:
            self._con.close()


# --------------------------------------------------------------------------
# Public
# --------------------------------------------------------------------------

def open_tiles(src: Any, storage_options: dict | None = None, signer=None) -> TileArchive:
    """A :class:`TileArchive` for ``src`` (returned as is when it is one): a
    ``.pmtiles`` path or URL (any store), or a local ``.mbtiles`` file.
    ``storage_options`` opens a store (``endpoint_url``, ``anon``, ...);
    ``signer`` re-signs links that expire (see :class:`PMTilesArchive`)."""
    if isinstance(src, TileArchive):
        return src
    s = str(src)
    ext = _ext(s)
    if ext == ".mbtiles":
        return MBTilesArchive(s, storage_options)
    if ext == ".pmtiles":
        return PMTilesArchive(s, storage_options, signer=signer)
    try:
        return PMTilesArchive(s, storage_options, signer=signer)
    except ValueError:
        raise ValueError(f"{s} is not a tile archive georest reads: give a .pmtiles file (anywhere) or a local "
                         ".mbtiles file.") from None


def _color(c) -> str | None:
    h = str(c or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) not in (6, 8) or any(ch not in "0123456789abcdefABCDEF" for ch in h):
        return None
    return h[:6].lower()


def _legend(value) -> dict | None:
    """{label: color} from a legend in metadata: a dict of label to color, or
    a list of {"label" (or "name"), "color"}, possibly as JSON text. None for
    anything else (TileJSON's HTML legend is for people, not classes)."""
    if isinstance(value, str):
        text = value.strip()
        if not text.startswith(("{", "[")):
            return None
        try:
            value = json.loads(text)
        except ValueError:
            return None
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            c = _color(v)
            if c is None:
                return None
            out[str(k)] = c
    elif isinstance(value, list):
        for e in value:
            if not isinstance(e, dict):
                return None
            label = e.get("label", e.get("name", e.get("value")))
            c = _color(e.get("color"))
            if label is None or c is None:
                return None
            out[str(label)] = c
    return out or None


def archive_viz(metadata: dict) -> dict:
    """The viz keys a tile archive's metadata gives: ``classLegendDict``
    (from ``classLegendDict``, or a ``legend`` that is a {label: color} dict
    or a list of {"label", "color"}, also as JSON text), ``palette`` with
    ``min`` and ``max``, ``units`` and ``name``. A legend that is HTML (as
    TileJSON's is) is a picture for people and gives no classes."""
    meta = dict(metadata or {})
    out: dict[str, Any] = {}
    classes = _legend(meta.get("classLegendDict")) or _legend(meta.get("legend"))
    if classes:
        out["classLegendDict"] = classes
    palette = meta.get("palette")
    if isinstance(palette, str):
        palette = [p for p in palette.split(",") if p.strip()]
    if isinstance(palette, list) and palette and meta.get("min") is not None and meta.get("max") is not None:
        colors = [_color(p) for p in palette]
        if all(colors):
            out["palette"] = colors
            out["min"], out["max"] = meta["min"], meta["max"]
    if meta.get("units"):
        out["units"] = str(meta["units"])
    if meta.get("name"):
        out["name"] = str(meta["name"])
    return out
