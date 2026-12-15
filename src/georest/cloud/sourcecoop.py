"""Search Source Cooperative (source.coop), a host of open geospatial datasets.

Source Cooperative is a public home for large open datasets. It is not a STAC
API: nothing there answers a search by place and date. What it does publish is
one file, ``metadata-catalog/catalog.jsonl`` (JSON Lines: one JSON record per
line), that describes every dataset it hosts, which Source Cooperative calls a
*product*. Most records are STAC Collections (STAC, the SpatioTemporal Asset
Catalog, is the standard for describing geospatial data); each gives the
product's title, description, keywords, license, rough bounding box
(``bbox``, west/south/east/north in degrees) and the link to its files.

This module downloads that file once (about 7 MB), keeps it for the session
and on disk for a day (``$GEOREST_CACHE/stac``), and searches it by words and
by bounding box::

    from georest.cloud import sourcecoop

    sourcecoop.search("canopy height", bbox=(-114.2, 46.8, -113.8, 47.1))

The hit gives a dataset, not scenes. Its ``data_url`` is a folder of files on
``data.source.coop`` (plain https, readable by anyone); open the files with
your own reader (rasterio, pyarrow, zarr). Many products also carry their own
static STAC catalog (a ``catalog.json`` or ``collection.json`` at the top of
the folder): :func:`stac_catalog` finds it, and ``stac.search`` takes a row
of :func:`search` directly and searches that catalog.

Copyright 2026 Lila Leatherman and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""

from __future__ import annotations

import json
from typing import Any

from . import _cache as _disk
from ._frames import check_bbox, frame
from ._http import _request

#: The catalog of every product, one JSON record per line.
CATALOG_URL = "https://data.source.coop/source/metadata-catalog/catalog.jsonl"
_PAGE_URL = "https://source.coop/{account}/{product}"
_DATA_URL = "https://data.source.coop/{account}/{product}/"
_SUMMARY_CHARS = 240

_COLUMNS = ["id", "title", "summary", "keywords", "license", "west", "south", "east",
            "north", "format", "files", "size_mb", "updated", "featured", "url", "data_url"]

_cache: list[dict] | None = None
_DISK_KEY = "sourcecoop-products"
#: how long a dataset's STAC catalog (or its absence) is remembered
_STAC_SECONDS = 7 * 86_400
#: where a product's own STAC catalog sits, tried in this order
_STAC_FILES = ("catalog.json", "collection.json")


def _load(refresh: bool = False) -> list[dict]:
    """The public products, downloaded once and kept for the session."""
    global _cache
    if _cache is not None and not refresh:
        return _cache
    if not refresh:
        kept = _disk.get(_DISK_KEY, _disk.DAY)
        if isinstance(kept, list):
            _cache = kept
            return _cache
    raw = _request(CATALOG_URL, timeout=120).decode("utf-8", errors="replace")
    products: dict[str, dict] = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue  # one bad line should not lose the other 800
        if not isinstance(rec, dict):
            continue
        account = rec.get("account_id")
        product = rec.get("product_id")
        if not account or not product:
            parts = str(rec.get("id") or "").split("/")
            if len(parts) != 2:
                continue
            account, product = parts
        if rec.get("disabled") or rec.get("visibility") != "public":
            continue
        rec["account_id"], rec["product_id"] = account, product
        rec.pop("readme", None)  # not searched; most of the file's size
        products[f"{account}/{product}"] = rec
    _cache = list(products.values())
    _disk.put(_DISK_KEY, _cache)
    return _cache


def _bbox_of(rec: dict) -> tuple[float, float, float, float] | None:
    try:
        box = rec["extent"]["spatial"]["bbox"][0]
        west, south, east, north = (float(v) for v in box[:4])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return west, south, east, north


def _summary(text: Any) -> str | None:
    text = " ".join(str(text or "").split())
    if len(text) <= _SUMMARY_CHARS:
        return text or None
    return text[:_SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + "..."


def _format_of(rec: dict) -> str | None:
    """The file type that holds the most bytes, or the store format (zarr, icechunk)."""
    if rec.get("store_format"):
        return str(rec["store_format"])
    sizes = rec.get("ext_bytes") or rec.get("exts") or {}
    if not isinstance(sizes, dict) or not sizes:
        return None
    return str(max(sizes, key=lambda k: sizes[k] or 0))


def search(query: str = "", *, bbox: Any = None, max_items: int = 50,
           refresh: bool = False) -> Any:
    """Find Source Cooperative datasets by words and, optionally, by place.

    Every word in ``query`` must appear in a dataset's id, title, description
    or keywords. Datasets whose title or id contains a word rank first.

    Args:
        query: Words to look for ("canopy height", "sentinel", "parcels").
            Empty lists every public dataset, most featured first.
        bbox: Keep datasets whose bounding box overlaps this one:
            (west, south, east, north) in decimal degrees. Datasets with no
            bounding box recorded are dropped when this is given.
        max_items: The most rows to return.
        refresh: Download the catalog again instead of reusing this
            session's copy.

    Returns:
        A ``pandas.DataFrame``, one row per dataset: ``id`` ("account/product"),
        ``title``, ``summary``, ``keywords``, ``license``, ``west``, ``south``,
        ``east``, ``north`` (None if not recorded), ``format`` (the main file
        type), ``files``, ``size_mb``, ``updated``, ``featured``, ``url`` (the
        dataset's page) and ``data_url`` (the folder of files, plain https).
        ``df.attrs["total"]`` is the number of matches before ``max_items``.

    Raises:
        ValueError: If ``bbox`` is not four numbers or ``max_items`` is below 1.
        CloudError: If the catalog cannot be downloaded.

    Example::

        from georest.cloud import sourcecoop

        sourcecoop.search("land cover", bbox=(-114.2, 46.8, -113.8, 47.1))[["id", "title"]]
    """
    if max_items < 1:
        raise ValueError("max_items must be at least 1")
    box = check_bbox(bbox) if bbox is not None else None
    terms = str(query or "").lower().split()

    scored = []
    for rec in _load(refresh):
        account, product = rec["account_id"], rec["product_id"]
        title = rec.get("title")
        head = f"{account}/{product} {title or ''}".lower()
        keywords = [str(k) for k in rec.get("keywords") or []]
        haystack = " ".join([head, str(rec.get("description") or "").lower(),
                             " ".join(keywords).lower()])
        if not all(t in haystack for t in terms):
            continue
        rec_box = _bbox_of(rec)
        if box is not None:
            if rec_box is None or (rec_box[0] > box[2] or rec_box[2] < box[0]
                                   or rec_box[1] > box[3] or rec_box[3] < box[1]):
                continue
        west, south, east, north = rec_box or (None, None, None, None)
        size = rec.get("total_bytes")
        scored.append(((-sum(t in head for t in terms), -(rec.get("featured") or 0)), {
            "id": f"{account}/{product}", "title": title,
            "summary": _summary(rec.get("description")), "keywords": keywords,
            "license": rec.get("license"),
            "west": west, "south": south, "east": east, "north": north,
            "format": _format_of(rec), "files": rec.get("object_count"),
            "size_mb": round(size / 1e6, 2) if isinstance(size, (int, float)) else None,
            "updated": rec.get("updated_at"), "featured": bool(rec.get("featured")),
            "url": _PAGE_URL.format(account=account, product=product),
            "data_url": _DATA_URL.format(account=account, product=product),
        }))
    scored.sort(key=lambda s: s[0])
    df = frame((row for _, row in scored[:int(max_items)]), _COLUMNS)
    df.attrs["total"] = len(scored)
    return df


#: where Source Cooperative's files are, read as an S3-compatible store
DATA_HOST = "https://data.source.coop"


def _data_fs():
    import fsspec
    return fsspec.filesystem("s3", anon=True, client_kwargs={"endpoint_url": DATA_HOST})


def files(dataset: Any, pattern: str | None = None) -> Any:
    """A dataset's files: ``path`` (within the dataset), ``url`` (its
    address on data.source.coop, which ``Map.addLayer`` and the georest
    readers take), ``size_mb``, and ``opens_as`` (what georest opens it as:
    "geoparquet", "flatgeobuf", "cog", "pmtiles-vector", ... or None).

    Args:
        dataset: A dataset id (``"cboettig/padus"``) or a row of
            :func:`search`.
        pattern: Only files matching this pattern (``"*.parquet"``,
            ``"2024/*"``), as ``fnmatch`` reads it.
    """
    import fnmatch

    import pandas as pd

    from ._formats import opens_as
    ds = _dataset_id(dataset)
    if not ds:
        raise ValueError("files takes a dataset id (account/product) or a row of sourcecoop.search.")
    fs = _data_fs()
    found = fs.find(ds, detail=True)
    rows = []
    for key, info in sorted(found.items()):
        key = str(key).lstrip("/")
        path = key[len(ds):].lstrip("/") if key.startswith(ds) else key
        if pattern and not fnmatch.fnmatch(path, pattern):
            continue
        url = f"{DATA_HOST}/{key}"
        rows.append({"path": path, "url": url, "size_mb": round(float(info.get("size") or 0) / 1e6, 3),
                     "opens_as": opens_as({"href": url})})
    df = pd.DataFrame(rows, columns=["path", "url", "size_mb", "opens_as"])
    df["opens_as"] = df["opens_as"].astype(object).where(df["opens_as"].notna(), None)
    return df


def _dataset_id(dataset: Any) -> str:
    if isinstance(dataset, str):
        return dataset.strip().strip("/")
    get = dataset.get if hasattr(dataset, "get") else (lambda k, d=None: getattr(dataset, k, d))
    ds = str(get("id") or "").strip("/")
    url = str(get("data_url") or "")
    if url.startswith(DATA_HOST):
        ds = url[len(DATA_HOST):].strip("/") or ds
    return ds


def stac_catalog(dataset: Any) -> str | None:
    """The URL of a dataset's own STAC catalog, or None if it has none.

    Looks, in order, at STAC Index (26 Source Cooperative catalogs are
    listed there, some in a subfolder), then for a ``catalog.json`` or
    ``collection.json`` at the top of the dataset's folder. A dataset with
    no JSON files is not asked. What is found, or not, is remembered on
    disk for a week.

    Args:
        dataset: A dataset id (``"account/product"``) or a row of
            :func:`search`.

    Returns:
        The catalog's URL (pass it as the catalog to ``georest.cloud.stac``),
        or None.

    Example::

        from georest.cloud import sourcecoop, stac

        row = sourcecoop.search("treemap").iloc[0]
        sourcecoop.stac_catalog(row)            # its catalog.json
        stac.collections(sourcecoop.stac_catalog(row))
    """
    from . import stac

    ds = _dataset_id(dataset)
    if not ds:
        raise ValueError("stac_catalog takes a dataset id (account/product) or a row of sourcecoop.search.")
    record = next((r for r in _load() if f"{r['account_id']}/{r['product_id']}" == ds), None)
    if record is not None and "json" not in (record.get("exts") or record.get("ext_bytes") or {}):
        return None
    folder = _DATA_URL.format(account=ds.split("/")[0], product="/".join(ds.split("/")[1:]))
    try:
        for entry in stac._index_list():
            url = str(entry.get("url") or "")
            if url.startswith(folder) and url.lower().split("?")[0].endswith(".json"):
                return url
    except Exception:  # STAC Index down: look in the folder instead
        pass
    key = f"sourcecoop-stac-{ds}"
    kept = _disk.get(key, _STAC_SECONDS)
    if isinstance(kept, dict):
        return kept.get("url")
    found = None
    for name in _STAC_FILES:
        try:
            doc = stac.fetch_json(folder + name, timeout=15, retries=1)
        except Exception:
            continue
        if isinstance(doc, dict) and doc.get("type") in ("Catalog", "Collection"):
            found = folder + name
            break
    _disk.put(key, {"url": found})
    return found
