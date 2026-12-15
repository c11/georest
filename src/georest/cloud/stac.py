"""Client for STAC APIs: which catalogs and collections exist, and what is in them.

STAC (the SpatioTemporal Asset Catalog standard) is how cloud-hosted imagery
and gridded data are listed: a catalog has collections, a collection has items
(scenes), an item has assets (files). This module finds things and returns
links; reading the files is for rasterio, odc-stac, zarr and the rest of the
cloud-native ecosystem::

    from georest.cloud import stac

    stac.catalogs()                                  # every catalog georest can search
    stac.collections("planetary-computer", "fire")   # collections matching a word
    stac.search("earth-search", "sentinel-2-l2a",    # scenes over a place and dates
                bbox=(-114.2, 46.8, -113.8, 47.1), datetime="2024-06-01/2024-09-30",
                max_cloud_cover=20)

What this module absorbs, so the caller does not meet it:

* **Catalogs differ in how their files are read.** Some are open links, some
  must be signed, some need a NASA login, some are requester-pays buckets.
  Every row says which (the ``assets`` column).
* **A list can be long and paged.** NASA's has thousands of collections, 20
  to a page by default, and a search can match thousands of scenes. Paging
  is followed up to ``max_items``, and ``df.attrs["truncated"]`` says when
  that stopped it.
* **Searches differ in how they page and what they accept.** Next links come
  as GET or POST; cloud cover is filtered by the server and checked again
  here; dates may be given as plain days.
* **A fire perimeter is not a STAC geometry.** ``intersects`` takes a GeoJSON
  geometry, Feature or FeatureCollection, such as what
  ``georest.esri.edw.query_features`` returns, and checks it before sending.

Copyright 2026 Lila Leatherman and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
import time
import urllib.parse
from typing import Any

from . import _cache
from . import catalogs as _registry
from ._formats import opens_as
from ._frames import check_bbox, frame
from ._http import CloudError, fetch_json, post_json_body
from ._static import absolute, self_url, walk

_CATALOG_COLUMNS = ("name", "title", "url", "assets", "notes", "kind")
_COLLECTION_COLUMNS = ("catalog", "id", "title", "summary", "license", "start", "end",
                       "assets", "featured", "note")
_SCENE_COLUMNS = ("catalog", "collection", "id", "datetime", "cloud_cover", "platform",
                  "assets", "thumbnail", "bbox", "geometry")
_ASSET_COLUMNS = ("catalog", "collection", "item", "key", "title", "type", "roles",
                  "access", "href", "opens_as")

#: Collections asked for per page; servers may ignore it and send fewer.
_PAGE_SIZE = 100
_SUMMARY_CHARS = 240

_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")

#: The most scenes one search may be asked for. A bound, so a call inside an
#: agent cannot be asked to return a whole archive.
_MAX_SEARCH_ITEMS = 5000
#: Scenes asked for per page of a search. NASA's CMR-STAC answers 502 to a
#: page of 100 or more (checked 2026-11-04) and serves 50 reliably; the other
#: catalogs take 50 without trouble.
_SEARCH_PAGE_SIZE = 50
#: Pages followed in one search (enough for the largest ``max_items`` at the
#: page size above); a server that never stops sending next links cannot hold
#: the call forever.
_MAX_PAGES = 110
#: Vertices accepted in ``intersects``. A full-resolution perimeter can run
#: to hundreds of thousands; servers reject or time out well before that.
_MAX_VERTICES = 10_000

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$")

#: Where Planetary Computer issues its per-collection read tokens.
_SIGN_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/"
_SIGNED_HOST_SUFFIX = ".blob.core.windows.net"


def catalogs(query: str = "", *, index: bool = True) -> Any:
    """Every STAC catalog georest can search, and how each one's files are read.

    The catalogs built into georest come first (a few well-known ones,
    with notes on reading their files), then every catalog STAC Index
    (https://stacindex.org) lists, named by its STAC Index slug; every
    function here takes either name as ``catalog``. STAC Index's list is
    fetched once and kept on disk for a day. ``index=False`` lists only
    the built-in ones, without fetching anything. ``query`` keeps the catalogs whose
    name, title or notes hold every word. ``kind`` is "api" (searched on the
    server) or "static" (catalog files georest walks, as Portolan's).

    Returns:
        A ``pandas.DataFrame``, one row per catalog: ``name`` (pass it as the
        ``catalog`` argument elsewhere), ``title``, ``url``, ``assets`` (how
        files are read: ``open``, ``sign``, ``earthdata`` or
        ``requester-pays``; see ``georest.cloud.catalogs.ASSET_ACCESS``) and
        ``notes``. Any other STAC API can be used by passing its root URL.

    Example::

        from georest.cloud import stac

        stac.catalogs()[["name", "assets"]]
    """
    terms = str(query or "").lower().split()
    rows = []
    for name in _registry.names():
        entry = _resolve(name)
        rows.append({"name": name, "title": entry["title"], "url": entry["url"],
                     "assets": entry["assets"], "notes": entry["notes"], "kind": entry.get("kind", "api")})
    if index:
        known = {r["url"].rstrip("/") for r in rows}
        for record in _index_list():
            entry = _registry.from_index(record)
            if entry["url"].rstrip("/") in known:
                continue  # georest registers it under its own name
            rows.append({k: entry[k] for k in _CATALOG_COLUMNS})
    if terms:
        rows = [r for r in rows
                if all(t in f"{r['name']} {r['title'] or ''} {r['notes'] or ''}".lower() for t in terms)]
    return frame(rows, _CATALOG_COLUMNS)


#: STAC Index's list of public catalogs: kept for the process, and on disk
#: for a day (``$GEOREST_CACHE/stac``)
_STAC_INDEX_URL = "https://stacindex.org/api/catalogs"
_STAC_INDEX: list = []
_STAC_INDEX_KEY = "stacindex-catalogs"


def _index_list() -> list:
    """STAC Index's list of catalogs: from this process, else from disk if
    under a day old, else fetched. When STAC Index cannot be reached, an
    older copy on disk is used rather than failing."""
    if _STAC_INDEX:
        return _STAC_INDEX
    listing = _cache.get(_STAC_INDEX_KEY, _cache.DAY)
    if listing is None:
        try:
            listing = fetch_json(_STAC_INDEX_URL)
        except Exception:
            listing = _cache.get(_STAC_INDEX_KEY, float("inf"))
            if listing is None:
                raise
        else:
            if isinstance(listing, list):
                _cache.put(_STAC_INDEX_KEY, listing)
    _STAC_INDEX[:] = [c for c in listing if isinstance(c, dict)] if isinstance(listing, list) else []
    return _STAC_INDEX


def _resolve(catalog: Any) -> dict:
    """The registry entry for ``catalog``: a registered name, a STAC Index
    slug, or a URL (see ``georest.cloud.catalogs.resolve``)."""
    return _registry.resolve(catalog, index=_index_list)


def _join(root: str, *parts: str) -> str:
    """``root`` with path ``parts`` added before any query string, so a root
    given as ``.../stac/?f=json`` lists ``.../stac/collections?f=json``."""
    head, sep, query = str(root).partition("?")
    path = head.rstrip("/") + "".join("/" + p.strip("/") for p in parts)
    return path + (sep + query if query else "")


def _summary(description: Any) -> str | None:
    """The first paragraph of a collection's description, as plain text.

    Descriptions are often pages of Markdown; a table of collections wants the
    opening sentence or two, with links reduced to their text.
    """
    if not description:
        return None
    first = str(description).strip().split("\n\n", 1)[0]
    text = " ".join(_MARKDOWN_LINK.sub(r"\1", first).split())
    if len(text) <= _SUMMARY_CHARS:
        return text or None
    cut = text[:_SUMMARY_CHARS].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.") + "..."


def _interval(collection: dict) -> tuple[str | None, str | None]:
    """The (start, end) of a collection's first temporal interval; None if open or absent."""
    try:
        start, end = collection["extent"]["temporal"]["interval"][0][:2]
    except (KeyError, IndexError, TypeError, ValueError):
        return None, None
    return start or None, end or None


def _next_url(page: dict, current: str) -> str | None:
    """The URL of the next page of a list, if the server sent a GET ``next`` link."""
    for link in page.get("links") or []:
        if link.get("rel") == "next" and str(link.get("method", "GET")).upper() == "GET" \
                and link.get("href"):
            return urllib.parse.urljoin(current, link["href"])
    return None


def _all_collections(root: str, max_items: int) -> tuple[list[dict], bool]:
    """Collections of the catalog at ``root`` (up to ``max_items``) and whether more existed."""
    url, params = _join(root, "collections"), {"limit": min(_PAGE_SIZE, max_items)}
    found: list[dict] = []
    seen: set[str] = set()
    while url and url not in seen:
        seen.add(url)
        page = fetch_json(url, params)
        if not isinstance(page, dict) or "collections" not in page:
            raise ValueError(f"{url} did not return a list of collections; "
                             f"is {root!r} the root URL of a STAC API?")
        found.extend(c for c in page["collections"] if isinstance(c, dict))
        url, params = _next_url(page, url), None
        if len(found) >= max_items:
            return found[:max_items], bool(url) or len(found) > max_items
    return found, False


def collections(catalog: str, query: str = "", *, max_items: int = 500) -> Any:
    """The collections in a STAC catalog, optionally narrowed by words.

    Collections georest knows are useful for forest and land work are listed
    first (``featured``), with a note on what each holds. A search word must
    appear in a collection's id, title, description or keywords; several words
    must all appear.

    Args:
        catalog: A name from :func:`catalogs` ("planetary-computer"), or the
            root URL of any STAC API.
        query: Words to look for ("fire", "sentinel", "elevation"). Empty
            lists every collection.
        max_items: The most collections to fetch from the server (the
            filter is applied to those, so on a very large catalog a rare word
            can miss; check ``df.attrs["truncated"]``).

    Returns:
        A ``pandas.DataFrame``, one row per collection: ``catalog``, ``id``
        (pass it as ``collections=`` to a search), ``title``, ``summary`` (the
        description's first paragraph, plain text), ``license``, ``start``
        and ``end`` (None while ongoing or unknown), ``assets`` (how files are
        read; see :func:`catalogs`), ``featured`` and ``note``.
        ``df.attrs["truncated"]`` is True when ``max_items`` stopped the fetch.

    Raises:
        ValueError: If ``catalog`` is not a known name or an http(s) URL, or
            the URL is not a STAC API.
        CloudError: If the server cannot be reached or refuses the request.

    Example::

        from georest.cloud import stac

        stac.collections("planetary-computer", "fire")[["id", "title", "start", "end"]]
    """
    entry = _resolve(catalog)
    if max_items < 1:
        raise ValueError("max_items must be at least 1")
    if _is_static(entry):
        report = {}
        found = [doc for doc, _url in _static_collections(entry, report)]
        raw = found[: int(max_items)]
        truncated = len(found) > int(max_items) or bool(report.get("stopped"))
    else:
        try:
            raw, truncated = _all_collections(entry["url"], int(max_items))
        except (CloudError, ValueError) as first:
            # Not a /collections endpoint after all: a catalog of APIs (CMR-STAC's
            # root), a landing page linking a static catalog (CBERS), or a static
            # catalog STAC Index lists as an API. Walk its links instead.
            report = {}
            try:
                found = [doc for doc, _url in _static_collections(entry, report)]
            except Exception:
                raise first from None
            if not found:
                raise first
            raw = found[: int(max_items)]
            truncated = len(found) > int(max_items) or bool(report.get("stopped"))

    terms = str(query or "").lower().split()
    featured = entry["collections"]
    rows = []
    for item in raw:
        cid = str(item.get("id", ""))
        title = item.get("title") or None
        head = f"{cid} {title or ''}".lower()
        haystack = " ".join([head, str(item.get("description") or "").lower(),
                             " ".join(map(str, item.get("keywords") or [])).lower()])
        if not all(term in haystack for term in terms):
            continue
        meta = featured.get(cid)
        start, end = _interval(item)
        rows.append((sum(term in head for term in terms), {
            "catalog": entry["name"], "id": cid, "title": title,
            "summary": _summary(item.get("description")), "license": item.get("license"),
            "start": start, "end": end,
            "assets": (meta or {}).get("assets", entry["assets"]),
            "featured": meta is not None, "note": (meta or {}).get("note"),
        }))
    # Registered collections first, then the best word matches; the sort is
    # stable, so the server's own order breaks ties.
    rows.sort(key=lambda r: (not r[1]["featured"], -r[0]))
    df = frame((r[1] for r in rows), _COLLECTION_COLUMNS)
    df.attrs["truncated"] = truncated
    df.attrs["catalog"] = entry["name"]
    return df


def _is_static(entry: dict) -> bool:
    """A catalog of static files (walked), not a STAC API (searched)."""
    return entry.get("kind") == "static"


#: how long a static catalog's walk is kept in this process, in seconds: a
#: catalog's collections and then their files (stac.collections, then
#: stac.assets or a map's addLayer) are one walk, not one per call
STATIC_WALK_SECONDS = 600
_STATIC_WALKS: dict = {}
_STATIC_LOCK = threading.Lock()
_clock = time.monotonic


def _static_collections(entry: dict, report: dict | None = None) -> list:
    """(collection document, its URL) for every collection under a static
    catalog, walked once per STATIC_WALK_SECONDS."""
    url = entry["url"]
    with _STATIC_LOCK:
        kept = _STATIC_WALKS.get(url)
    if kept is not None and _clock() - kept[0] < STATIC_WALK_SECONDS:
        found, stopped = kept[1], kept[2]
    else:
        mine: dict = {}
        found = list(walk(url, lambda u: fetch_json(u), want="collections", report=mine, quiet=_quiet()))
        stopped = bool(mine.get("stopped"))
        with _STATIC_LOCK:
            _STATIC_WALKS[url] = (_clock(), found, stopped)
    if report is not None and stopped:
        report["stopped"] = True
    return [(json.loads(json.dumps(doc)), u) for doc, u in found]


def _static_collection(entry: dict, collection: str) -> tuple:
    for doc, url in _static_collections(entry):
        if doc.get("id") == collection:
            return doc, url
    raise ValueError(f"no collection {collection!r} in {entry['url']}; stac.collections() lists them")


_OPS = {"eq": lambda a, b: a == b, "neq": lambda a, b: a != b, "lt": lambda a, b: a < b,
        "lte": lambda a, b: a <= b, "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
        "in": lambda a, b: a in b}


def _matches_query(props: dict, query: dict) -> bool:
    """A static item's properties against a search ``query``
    ({prop: {op: value}}), as the STAC query extension evaluates it."""
    for prop, tests in (query or {}).items():
        value = props.get(prop)
        for op, want in (tests or {}).items():
            if op not in _OPS:
                raise ValueError(f"query operator {op!r} is not one of {', '.join(_OPS)}")
            if value is None:
                return False
            try:
                if not _OPS[op](value, want):
                    return False
            except TypeError:
                return False
    return True


def _static_search(entry, ids, bbox, when, filters, max_items, newest_first):
    """search() on a static catalog: walk each collection's items, filter here."""
    lo = hi = None
    if when:
        a, b = when.split("/")
        lo = None if a == ".." else _dt.datetime.fromisoformat(a.replace("Z", "+00:00"))
        hi = None if b == ".." else _dt.datetime.fromisoformat(b.replace("Z", "+00:00"))
    rows = []
    report: dict = {}
    for cid in ids:
        _doc, curl = _static_collection(entry, cid)
        for item, url in walk(curl, lambda u: fetch_json(u), want="items", report=report, quiet=_quiet()):
            item.setdefault("collection", cid)
            ib = item.get("bbox")
            if bbox and ib and not (ib[0] <= bbox[2] and bbox[0] <= ib[2] and ib[1] <= bbox[3] and bbox[1] <= ib[3]):
                continue
            props = item.get("properties") or {}
            t = props.get("datetime") or props.get("start_datetime")
            if (lo or hi) and t:
                tt = _dt.datetime.fromisoformat(str(t).replace("Z", "+00:00"))
                if (lo and tt < lo) or (hi and tt > hi):
                    continue
            if not _matches_query(props, filters):
                continue
            rows.append(_scene_row(entry, item))
    rows.sort(key=lambda r: r["datetime"] or "", reverse=bool(newest_first))
    df = frame(rows[:max_items], _SCENE_COLUMNS)
    stopped = bool(report.get("stopped"))
    df.attrs["truncated"] = len(rows) > max_items or stopped
    df.attrs["matched"] = None if stopped else len(rows)
    df.attrs["catalog"] = entry["name"]
    return df


def find_collections(query: str = "", catalogs: Any = None, *, max_items: int = 500, workers: int | None = None,
                     verbose: Any = None) -> Any:
    """Collections across several catalogs at once: :func:`collections` on each
    (default: every catalog georest knows), in parallel, rows in catalog order.

    ``workers`` caps how many catalogs are asked at once (default: all of
    them). ``verbose`` shows a status bar of the catalogs still answering:
    ``None`` (the default) in a notebook only, ``True`` everywhere.

    A catalog that does not answer is listed in ``df.attrs["failed"]``
    (``[{"catalog", "error"}]``) and warned about; the others are kept.

    Example::

        from georest.cloud import stac

        stac.find_collections("land cover")[["catalog", "id", "title"]]
    """
    import warnings
    from concurrent.futures import ThreadPoolExecutor

    import pandas as pd

    names = _registry.names() if catalogs is None else (
        [catalogs] if isinstance(catalogs, str) else list(catalogs))

    from .._progress import in_notebook, status_bar
    if workers is not None and (isinstance(workers, bool) or not isinstance(workers, int) or workers < 1):
        raise ValueError("workers must be a whole number, at least 1")
    show = in_notebook() if verbose is None else bool(verbose)
    bar = status_bar(len(names), "STAC collections", "catalogs", eta=False) if show and names else None
    asking: set = set()
    lock = threading.Lock()

    def one(name):
        with lock:
            asking.add(name)
        try:
            return collections(name, query, max_items=max_items), None
        except Exception as e:  # one catalog never sinks the others
            return None, {"catalog": name, "error": str(e)}
        finally:
            with lock:
                asking.discard(name)
                if bar is not None:
                    bar.update(1)
                    bar.set_postfix_str(f"asking: {', '.join(sorted(asking))}" if asking else "all answered")

    with ThreadPoolExecutor(max_workers=max(1, min(workers or len(names), len(names)))) as pool:
        got = list(pool.map(one, names))
    if bar is not None:
        bar.close()
    frames = [df for df, err in got if df is not None and len(df)]
    failed = [err for _df, err in got if err]
    for err in failed:
        warnings.warn(f"The catalog {err['catalog']} did not answer: {err['error']}", UserWarning, stacklevel=2)
    out = pd.concat(frames, ignore_index=True) if frames else frame([], _COLLECTION_COLUMNS)
    out.attrs["failed"] = failed
    return out


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------

def _bound(value: Any, *, end: bool) -> str:
    """One end of a datetime range as an RFC 3339 timestamp, or ``..`` if open."""
    if value is None or str(value).strip() in ("", ".."):
        return ".."
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, _dt.date):
        value = value.isoformat()
    text = str(value).strip()
    try:
        if _DATE.match(text):
            _dt.date.fromisoformat(text)
            return text + ("T23:59:59Z" if end else "T00:00:00Z")
        if _TIMESTAMP.match(text):
            _dt.date.fromisoformat(text[:10])
            if int(text[11:13]) < 24 and int(text[14:16]) < 60 and int(text[17:19]) < 61:
                return text
    except ValueError:
        pass
    raise ValueError(f"datetime {value!r} is not a date (2024-06-01) or timestamp "
                     f"(2024-06-01T10:30:00Z)")


def _datetime_range(value: Any) -> str | None:
    """A ``datetime`` argument as the ``start/end`` string a STAC search takes."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise ValueError("datetime as a pair must be (start, end); use None or '..' "
                             "for an open end")
        start, end = value
    elif isinstance(value, str) and "/" in value:
        parts = value.split("/")
        if len(parts) != 2:
            raise ValueError(f"datetime {value!r} must be 'start/end'")
        start, end = parts
    else:
        start = end = value  # a single day or instant
    first, last = _bound(start, end=False), _bound(end, end=True)
    if first == ".." and last == "..":
        raise ValueError("datetime is open at both ends; give a start or an end")
    if ".." not in (first, last):
        try:
            a = _dt.datetime.fromisoformat(first.replace("Z", "+00:00").replace("z", "+00:00"))
            b = _dt.datetime.fromisoformat(last.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            a = b = None  # unusual fractional digits: let the server judge
        if a is not None and a > b:
            raise ValueError(f"datetime starts ({first}) after it ends ({last})")
    return f"{first}/{last}"


def _walk_positions(coords: Any):
    """Every [x, y, ...] position in a GeoJSON coordinate array."""
    if isinstance(coords, (list, tuple)) and coords:
        if not isinstance(coords[0], (list, tuple)):
            yield coords
        else:
            for part in coords:
                yield from _walk_positions(part)


def _geometry_of(value: Any) -> dict:
    """A single GeoJSON geometry from a geometry, Feature or FeatureCollection."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise ValueError("intersects must be GeoJSON; the text given is not JSON") from None
    if not isinstance(value, dict):
        raise ValueError("intersects must be a GeoJSON geometry, Feature or "
                         "FeatureCollection (for example the result of "
                         "georest.esri.edw.query_features)")
    kind = value.get("type")
    if kind == "FeatureCollection":
        geometries = [f["geometry"] for f in value.get("features") or []
                      if isinstance(f, dict) and f.get("geometry")]
        if not geometries:
            raise ValueError("intersects has no geometry: the FeatureCollection has no "
                             "features with a shape (did the query match nothing?)")
        parts = [_geometry_of(g) for g in geometries]
        if len(parts) == 1:
            return parts[0]
        if all(g["type"] in ("Polygon", "MultiPolygon") for g in parts):
            polygons = []
            for g in parts:
                polygons.extend([g["coordinates"]] if g["type"] == "Polygon"
                                else g["coordinates"])
            return {"type": "MultiPolygon", "coordinates": polygons}
        return {"type": "GeometryCollection", "geometries": parts}
    if kind == "Feature":
        if not value.get("geometry"):
            raise ValueError("intersects is a Feature with no geometry")
        return _geometry_of(value["geometry"])
    if kind == "GeometryCollection":
        return {"type": kind, "geometries": [_geometry_of(g)
                                             for g in value.get("geometries") or []]}
    if kind in ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon",
                "MultiPolygon") and "coordinates" in value:
        return {"type": kind, "coordinates": value["coordinates"]}
    if "rings" in value or "paths" in value or "x" in value:
        raise ValueError("intersects looks like Esri JSON; pass GeoJSON (the EDW query "
                         "functions return it by default)")
    raise ValueError(f"intersects has type {kind!r}; expected a GeoJSON geometry, "
                     f"Feature or FeatureCollection")


def _tidy_ring(ring: Any) -> list | None:
    """``ring`` without repeated vertices, or None if fewer than three places remain."""
    if not isinstance(ring, (list, tuple)):
        return ring
    kept: list = []
    for pos in ring:
        if not kept or list(pos[:2]) != list(kept[-1][:2]):
            kept.append(pos)
    return kept if len({tuple(p[:2]) for p in kept}) >= 3 else None


def _tidy_polygons(geometry: dict) -> dict:
    """Drop what simplification leaves that servers reject as invalid shapes.

    A small polygon simplified by ``max_allowable_offset`` can collapse to one
    repeated point (Earth Search answers 400 "invalid_shape_exception"). Repeated
    vertices are removed, and a ring left with fewer than three places is
    dropped, with its polygon if it was the outer ring.
    """
    kind = geometry.get("type")
    if kind == "GeometryCollection":
        parts = [_tidy_polygons(g) for g in geometry.get("geometries") or []]
        return {"type": kind, "geometries": [g for g in parts if g is not None]}
    if kind not in ("Polygon", "MultiPolygon"):
        return geometry
    polygons = [geometry["coordinates"]] if kind == "Polygon" else list(geometry["coordinates"])
    kept = []
    for rings in polygons:
        if not isinstance(rings, (list, tuple)) or not rings:
            continue
        outer = _tidy_ring(rings[0])
        if outer is None:
            continue
        kept.append([outer] + [r for r in (_tidy_ring(h) for h in rings[1:]) if r is not None])
    if not kept and polygons and any(polygons):
        raise ValueError("intersects collapsed to nothing: every polygon is a point or a line "
                         "at this precision. Request it with a smaller max_allowable_offset "
                         "on the EDW queries, or search with its bbox")
    if kind == "Polygon":
        return {"type": kind, "coordinates": kept[0]} if kept else geometry
    return {"type": kind, "coordinates": kept} if kept else geometry


def _check_geometry(geometry: dict) -> dict:
    """Refuse a geometry a STAC server would reject or choke on, saying why."""
    geometry = _tidy_polygons(geometry)
    count = 0
    stack = [geometry]
    while stack:
        g = stack.pop()
        if g.get("type") == "GeometryCollection":
            stack.extend(g.get("geometries") or [])
            continue
        for pos in _walk_positions(g.get("coordinates")):
            count += 1
            try:
                x, y = float(pos[0]), float(pos[1])
            except (TypeError, ValueError, IndexError):
                raise ValueError("intersects has a coordinate that is not a number") from None
            if not (-180 <= x <= 180 and -90 <= y <= 90):
                raise ValueError(f"intersects has a coordinate ({x}, {y}) outside longitude/"
                                 f"latitude range; it looks projected. Request it in "
                                 f"EPSG:4326 (out_sr=4326 on the EDW queries)")
    if count == 0:
        raise ValueError("intersects has no coordinates")
    if count > _MAX_VERTICES:
        raise ValueError(f"intersects has {count:,} vertices; servers accept about "
                         f"{_MAX_VERTICES:,}. Simplify it (max_allowable_offset=0.001 on "
                         f"the EDW queries) or search with its bbox")
    return geometry


def _next_request(page: dict, current: str, body: dict) -> tuple[str, str, dict | None] | None:
    """(method, url, body) of the next page of a search, if the server sent one.

    Servers differ: Earth Search and Planetary Computer send a POST link with a
    body to merge into the original, NASA sends a plain GET link.
    """
    for link in page.get("links") or []:
        if link.get("rel") != "next" or not link.get("href"):
            continue
        url = urllib.parse.urljoin(current, link["href"])
        if str(link.get("method", "GET")).upper() == "POST":
            nxt = link.get("body")
            if not isinstance(nxt, dict):
                nxt = body
            elif link.get("merge"):
                nxt = {**body, **nxt}
            return "POST", url, nxt
        return "GET", url, None
    return None


def _first_href(item: dict, *keys: str) -> str | None:
    """The https link of the first of these assets that has one."""
    assets = item.get("assets") or {}
    for key in keys:
        href = (assets.get(key) or {}).get("href")
        if isinstance(href, str) and href.startswith(("http://", "https://")):
            return href
    return None


def _scene_row(entry: dict, item: dict) -> dict:
    """One flat row for a STAC item."""
    props = item.get("properties") or {}
    collection = item.get("collection")
    meta = entry["collections"].get(collection) or {}
    cloud = props.get("eo:cloud_cover")
    bbox = item.get("bbox")
    return {
        "catalog": entry["name"],
        "collection": collection,
        "id": item.get("id"),
        "datetime": props.get("datetime") or props.get("start_datetime"),
        "cloud_cover": float(cloud) if isinstance(cloud, (int, float)) else None,
        "platform": props.get("platform") or props.get("constellation"),
        "assets": meta.get("assets", entry["assets"]),
        "thumbnail": _first_href(item, "thumbnail", "rendered_preview", "browse"),
        "bbox": list(bbox[:4]) if isinstance(bbox, (list, tuple)) and len(bbox) >= 4 else None,
        "geometry": item.get("geometry"),
    }


def coverage(scenes: Any, area: Any, by: str = "day") -> Any:
    from ._coverage import coverage as _coverage
    return _coverage(scenes, area, by)


coverage.__doc__ = __import__("georest.cloud._coverage", fromlist=["coverage"]).coverage.__doc__


def _catalog_of(value: Any) -> tuple[Any, str | None]:
    """(catalog, collection or None) from what ``search`` was given: a
    catalog name or URL as it is, or a row that names its catalog."""
    if isinstance(value, str):
        return value, None
    if hasattr(value, "iloc") and hasattr(value, "columns"):  # a DataFrame
        if len(value) != 1:
            raise ValueError(f"search takes one row; this table has {len(value)}. Pick one: table.iloc[0]")
        value = value.iloc[0]
    if not hasattr(value, "get"):
        raise ValueError(f"catalog must be a catalog name, a URL or a row naming its catalog, "
                         f"not {type(value).__name__}")

    def get(key):
        v = value.get(key)
        return None if v is None or (isinstance(v, float) and v != v) or v == "" else v

    if get("data_url") and not get("catalog") and str(get("data_url")).startswith("https://data.source.coop"):
        from . import sourcecoop  # a Source Cooperative dataset: its own STAC catalog
        url = sourcecoop.stac_catalog(value)
        if not url:
            raise ValueError(f"the Source Cooperative dataset {get('id')!r} has no STAC catalog of its own "
                             f"(no catalog.json or collection.json); sourcecoop.files lists its files")
        return url, None
    if get("catalog"):
        if "collection" in value:  # a discover or search row
            return get("catalog"), get("collection")
        return get("catalog"), get("id")  # a collections() row: its id is the collection
    if get("name") and get("url"):  # a catalogs() row
        return get("name"), None
    raise ValueError("the row names no catalog; pass a row of discover.search, stac.collections, "
                     "stac.catalogs or sourcecoop.search")


def _choose_collection(entry: dict, words: str | None) -> str:
    """The one collection of ``entry`` to search: the only one there is, or
    the only one ``words`` pick. Otherwise a ValueError that lists them."""
    found = collections(entry["name"], words or "", max_items=_PAGE_SIZE * 10)
    ids = list(found["id"])
    if len(ids) == 1:
        return ids[0]
    if words:
        terms = words.lower().split()
        exact = [c for c, t in zip(found["id"], found["title"]) if words.lower() in (c.lower(), str(t or "").lower())]
        heads = [c for c, t in zip(found["id"], found["title"])
                 if all(term in f"{c} {t or ''}".lower() for term in terms)]
        for pick in (exact, heads):
            if len(pick) == 1:
                return pick[0]
        if not ids:
            raise ValueError(f"no collection in {entry['name']} matches {words!r}; "
                             f"stac.collections({entry['name']!r}) lists them")
    listed = ", ".join(ids)
    raise ValueError(f"{entry['name']} has {len(ids)}{'+' if found.attrs.get('truncated') else ''} "
                     f"collections{' matching ' + repr(words) if words else ''}; name one "
                     f"(collections=...) or give words that pick one (query=...): {listed}")


def search(catalog: Any = None, collections: Any = None, *, bbox: Any = None, intersects: Any = None,
           datetime: Any = None, max_cloud_cover: float | None = None,
           query: dict | str | None = None, max_items: int = 100, newest_first: bool = True,
           timeout: float = 60.0, workers: int = 16, verbose: Any = None) -> Any:
    """Scenes in a STAC catalog over a place and a time, one row per scene.

    The result is small on purpose: ids, dates, cloud cover and where each
    scene is, not the scene's files. Use :func:`assets` for those links.

    The simplest call leaves the catalog out and says what to look for; every
    catalog (the built-in ones and every public one STAC Index lists) is
    searched::

        stac.search(query="sentinel-2", bbox=area, datetime="2024-07")

    Or pass a row that names its catalog, as found by
    ``georest.discover.search``, :func:`collections`, :func:`catalogs` or
    ``sourcecoop.search`` (a Source Cooperative dataset with its own STAC
    catalog), and leaves the collection out::

        stac.search(row, bbox=area)

    Args:
        catalog: Leave it out to search every catalog: the collections whose
            id, title, description or keywords hold the ``query`` words (or
            whose id is in ``collections``), and that cover ``bbox`` and
            ``datetime``, are searched together, and their scenes merged.
            Or a name from :func:`catalogs` ("earth-search"), a STAC Index
            slug, the root URL of any STAC API or the URL of a static
            catalog, or a row (a ``pandas.Series``, a dict, or a one-row
            ``DataFrame``) from ``georest.discover.search``,
            :func:`collections`, :func:`find_collections`, :func:`catalogs`
            or ``georest.cloud.sourcecoop.search``; the catalog, and the
            collection when the row names one, are taken from it.
        collections: A collection id from :func:`collections` ("sentinel-2-l2a"),
            or a list of ids. Leave it out when the catalog has only one
            collection, when the row names one, or when ``query`` words pick
            one; otherwise the error lists the collections to choose from.
        bbox: ``(west, south, east, north)`` in decimal degrees. Give this or
            ``intersects``, not both.
        intersects: A GeoJSON geometry, Feature or FeatureCollection, such as
            a fire perimeter from ``georest.esri.edw.query_features``. Several
            polygons are searched together. Up to 10,000 vertices.
        datetime: When the scene was captured: ``"2024-06-01/2024-09-30"``, a
            ``(start, end)`` pair, a single day ``"2024-07-15"``, or a
            ``date``/``datetime``. Use ``".."`` or None for an open end.
        max_cloud_cover: Most cloud cover to accept, percent (0 to 100). Scenes
            from collections with no cloud cover value are left out by the
            server.
        query: Extra property filters in the STAC query form, merged with
            ``max_cloud_cover``, for example ``{"platform": {"eq": "sentinel-2a"}}``.
            Or, with ``collections`` left out, words that pick the collection
            ("sentinel-2 l2a"): the one collection whose id, title or
            description holds them all (or whose id or title does, when
            several mention them).
        max_items: The most scenes to return (1 to 5000).
        newest_first: Order by capture date, newest first (False: oldest
            first). When ``max_items`` stops the fetch, the scenes dropped are
            the oldest (False: the newest).
        timeout: With no catalog, seconds to wait for the collections; one
            still being searched then is listed in ``df.attrs["failed"]``.
        workers: With no catalog, the most requests at once: catalogs whose
            lists of collections are read together, then collections searched
            together. Lower it for a host that limits how fast it may be
            asked.
        verbose: With no catalog, show a status bar of the catalogs being
            read and the collections being searched: ``None`` (the default)
            in a notebook only, ``True`` everywhere, ``False`` never.

    Returns:
        A ``pandas.DataFrame``, one row per scene: ``catalog``, ``collection``,
        ``id``, ``datetime`` (capture time, UTC), ``cloud_cover`` (percent, NaN
        when the scene has none), ``platform``, ``assets`` (how files are read;
        see :func:`catalogs`), ``thumbnail`` (a preview link, or None),
        ``bbox`` and ``geometry`` (GeoJSON, for :func:`footprints`).
        ``df.attrs["truncated"]`` is True when ``max_items`` stopped the
        fetch, and ``df.attrs["matched"]`` is the number of scenes the server
        says matched, or None. With no catalog, ``df.attrs["failed"]`` lists
        ``{"catalog", "collection", "error"}`` for each collection that could
        not be searched, and ``df.attrs["partial"]`` the catalogs whose
        collections were still being read (a first search; they are kept). A collection id the server does not know gives
        an empty table, not an error, so an empty result is worth checking
        against :func:`collections`.

    Raises:
        ValueError: If an argument is unusable (bad bbox, a geometry that looks
            projected or is too detailed, an unreadable date, ``max_items``
            out of range), or no single collection can be chosen. The message
            says what to change.
        CloudError: If the server cannot be reached or rejects the search; the
            message carries the server's explanation.

    Example::

        from georest.cloud import stac

        scenes = stac.search("earth-search", "sentinel-2-l2a",
                             bbox=(-114.2, 46.8, -113.8, 47.1),
                             datetime="2024-06-01/2024-09-30",
                             max_cloud_cover=20, max_items=10)
        scenes[["id", "datetime", "cloud_cover"]]
    """
    words = query if isinstance(query, str) else None
    if words is not None:
        query = None
    if isinstance(max_items, bool) or not isinstance(max_items, int) \
            or not 1 <= max_items <= _MAX_SEARCH_ITEMS:
        raise ValueError(f"max_items must be a whole number from 1 to {_MAX_SEARCH_ITEMS}")
    if bbox is not None and intersects is not None:
        raise ValueError("give bbox or intersects, not both")
    if max_cloud_cover is not None and not 0 <= float(max_cloud_cover) <= 100:
        raise ValueError("max_cloud_cover is a percentage from 0 to 100")

    if datetime is not None:
        _datetime_range(datetime)  # a bad date is refused before any request
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers must be a whole number, at least 1")
    if catalog is None:
        return _search_every_catalog(collections, words, bbox=bbox, intersects=intersects, datetime=datetime,
                                     max_cloud_cover=max_cloud_cover, query=query, max_items=max_items,
                                     newest_first=newest_first, timeout=timeout, workers=workers,
                                     verbose=verbose)
    catalog, row_collection = _catalog_of(catalog)
    if collections is None and row_collection and not words:
        collections = row_collection
    entry = _resolve(catalog)
    ids = [collections] if isinstance(collections, str) else list(collections or [])
    ids = [str(c).strip() for c in ids if str(c).strip()]
    if not ids:
        ids = [_choose_collection(entry, words)]

    body: dict[str, Any] = {"collections": ids}
    if bbox is not None:
        body["bbox"] = list(check_bbox(bbox))
    if intersects is not None:
        body["intersects"] = _check_geometry(_geometry_of(intersects))
    when = _datetime_range(datetime)
    if when:
        body["datetime"] = when
    filters = dict(query or {})
    if max_cloud_cover is not None:
        filters["eo:cloud_cover"] = {"lte": float(max_cloud_cover)}
    if filters:
        body["query"] = filters
    # always sent: without it a server returns its own order (Planetary
    # Computer's is newest first), whatever newest_first asked for
    body["sortby"] = [{"field": "properties.datetime", "direction": "desc" if newest_first else "asc"}]
    # One more than asked for, so a full result and a cut one can be told apart.
    body["limit"] = min(max_items + 1, _SEARCH_PAGE_SIZE)

    if _is_static(entry):
        return _static_search(entry, ids, body.get("bbox") or _intersects_box(body), when, filters,
                              max_items, newest_first)

    try:
        return _api_search(entry, ids, body, filters, max_items, max_cloud_cover, newest_first)
    except CloudError as first:
        if not _no_endpoint(first):
            raise
        # No /search, as GET or POST (an openEO back end, a static catalog
        # behind an API-looking root): each collection's items, then a walk.
        try:
            return _items_search(entry, ids, body, filters, max_items, max_cloud_cover, newest_first)
        except CloudError as second:
            if not _no_endpoint(second):
                raise
        try:
            return _static_search(entry, ids, body.get("bbox") or _intersects_box(body),
                                  when, filters, max_items, newest_first)
        except Exception:
            raise first from None


#: set in the threads of a search with no catalog: their walks do not warn
#: (the threads can outlive the call, and a warning would land in whatever
#: runs next); what failed is in the result's attrs["failed"]
_THREAD = threading.local()


def _quiet() -> bool:
    return bool(getattr(_THREAD, "quiet", False))


def _search_every_catalog(collections, words, *, bbox, intersects, datetime, max_cloud_cover, query,
                          max_items, newest_first, timeout, workers=16, verbose=None):
    """``search`` with no catalog: the collections that match, in every
    catalog, searched together; their scenes merged, newest first."""
    import queue
    import warnings

    import pandas as pd

    from .. import discover

    ids = [collections] if isinstance(collections, str) else list(collections or [])
    ids = [str(c).strip() for c in ids if str(c).strip()]
    if not ids and not words:
        raise ValueError('with no catalog, say what to look for: words (query="snow cover") or collection ids '
                         '(collections="sentinel-2-l2a"); or name a catalog (stac.catalogs() lists them)')
    box = list(check_bbox(bbox)) if bbox is not None else (
        _intersects_box({"intersects": _check_geometry(_geometry_of(intersects))}) if intersects is not None
        else None)
    from .._progress import in_notebook, status_bar
    show = in_notebook() if verbose is None else bool(verbose)
    started = time.time()
    entries = discover._stac_catalogs()
    bar = status_bar(len(entries), "STAC catalogs' collection lists", "catalogs", eta=False) if show else None

    def lists_read(read, total, reading):
        if bar is not None:
            bar.n = read
            bar.set_postfix_str(f"reading: {', '.join(reading)}" if reading else "all read or kept from before",
                                refresh=True)

    discover._local.workers, discover._local.progress = workers, lists_read
    try:
        lists, partial = discover._collections_of(entries, started + min(25.0, float(timeout) / 2))
    finally:
        discover._local.workers = discover._local.progress = None
    if bar is not None:
        bar.close()
    if words:
        found = discover.search(words, bbox=box, datetime=datetime, sources="stac", limit=_MAX_SEARCH_ITEMS,
                                workers=workers, verbose=False)
        wanted = {(r["catalog"], r["collection"]) for _, r in found.iterrows()
                  if r["collection"] and (not ids or r["collection"] in ids)}
    else:
        wanted = None
    # in catalog order (the built-in ones first); a collection that several
    # catalogs link to (GeoPlatform's links Earth Search's) is searched once
    pairs, seen = [], set()
    for e in entries:
        for c in lists.get(e["url"]) if isinstance(lists.get(e["url"]), list) else []:
            key = (e["name"], c.get("id"))
            if (key in wanted) if wanted is not None else c.get("id") in ids:
                url = str(c.get("url") or key).rstrip("/")
                if url not in seen:
                    seen.add(url)
                    pairs.append(key)

    def one(pair):
        name, cid = pair
        _THREAD.quiet = True
        try:
            return search(name, cid, bbox=bbox, intersects=intersects, datetime=datetime,
                          max_cloud_cover=max_cloud_cover, query=query, max_items=max_items,
                          newest_first=newest_first), None
        except Exception as e:  # one collection never sinks the others
            return None, {"catalog": name, "collection": cid, "error": " ".join(str(e).split())}

    # daemon threads, so a slow collection is not waited for past timeout
    todo, done = queue.Queue(), queue.Queue()
    for pair in pairs:
        todo.put(pair)

    searching: set = set()
    lock = threading.Lock()

    def worker():
        while True:
            try:
                pair = todo.get_nowait()
            except queue.Empty:
                return
            with lock:
                searching.add(pair)
            try:
                got = one(pair)
            finally:
                with lock:
                    searching.discard(pair)
            done.put((pair, *got))

    for _ in range(min(workers, len(pairs))):
        threading.Thread(target=worker, daemon=True, name="georest-stac-search").start()
    results = {}
    deadline = started + float(timeout)
    bar = status_bar(len(pairs), "STAC search", "collections", eta=False) if show and pairs else None

    def draw():
        if bar is None:
            return
        with lock:
            now = sorted(f"{c}/{i}" for c, i in searching)
        scenes = sum(len(df) for df, _e in results.values() if df is not None)
        failed_now = sum(1 for _df, e in results.values() if e)
        bar.set_postfix_str((f"searching: {', '.join(now)}" if now else "done") + f" | {scenes} scenes so far"
                            + (f", {failed_now} failed" if failed_now else ""), refresh=True)

    draw()
    while len(results) < len(pairs) and time.time() < deadline:
        try:
            pair, df, err = done.get(timeout=max(0.0, min(0.25, deadline - time.time())))
        except queue.Empty:
            draw()
            continue
        results[pair] = (df, err)
        if bar is not None:
            bar.update(1)
        draw()
    if bar is not None:
        bar.close()
    frames = [results[p][0] for p in pairs if p in results and results[p][0] is not None and len(results[p][0])]
    failed = [results[p][1] if p in results else
              {"catalog": p[0], "collection": p[1], "error": f"timed out after {float(timeout):g} s"}
              for p in pairs if p not in results or results[p][1]]
    if failed:
        warnings.warn(f"{len(failed)} of {len(pairs)} collections could not be searched; "
                      f'df.attrs["failed"] lists them', UserWarning, stacklevel=3)
    out = pd.concat(frames, ignore_index=True) if frames else frame([], _SCENE_COLUMNS)
    if len(out):
        when = pd.to_datetime(out["datetime"], utc=True, errors="coerce", format="mixed")
        out = out.iloc[when.sort_values(ascending=not newest_first, na_position="last").index].reset_index(drop=True)
    truncated = len(out) > max_items or any(df.attrs.get("truncated") for df in frames)
    out = out.iloc[:max_items].reset_index(drop=True)
    out.attrs.update(truncated=bool(truncated), matched=None, failed=failed, partial=partial)
    return out


def _intersects_box(body: dict) -> list | None:
    if "intersects" not in body:
        return None
    pts = list(_walk_positions(_all_coordinates(body["intersects"])))
    return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]


def _all_coordinates(geometry: dict) -> list:
    if geometry.get("type") == "GeometryCollection":
        return [_all_coordinates(g) for g in geometry.get("geometries") or []]
    return geometry.get("coordinates") or []


def _no_endpoint(exc: CloudError) -> bool:
    """The server has no such endpoint (rather than refusing this query)."""
    return getattr(exc, "status", None) in (404, 405, 501)


def _refuses_sort(exc: CloudError) -> bool:
    """A 400 for the ``sortby`` clause: servers without the sort extension
    (api.fotoshi.com: "Unsupported sort field"; Panoramax: a JSON error at
    the sortby list)."""
    if getattr(exc, "status", None) != 400:
        return False
    text = str(exc).lower()
    return "sort" in text or "deserialize" in text


def _api_search(entry, ids, body, filters, max_items, max_cloud_cover, newest_first):
    """POST /search, then GET /search when POST is not served; without
    ``sortby`` when the server refuses it."""
    url = _join(entry["url"], "search")
    try:
        try:
            return _paged(entry, "POST", url, body, filters, max_items, max_cloud_cover, newest_first, local=False)
        except CloudError as e:
            if "sortby" not in body or not _refuses_sort(e):
                raise
            plain = {k: v for k, v in body.items() if k != "sortby"}
            return _paged(entry, "POST", url, plain, filters, max_items, max_cloud_cover, newest_first, local=True)
    except CloudError as e:
        if not _no_endpoint(e):
            raise
        first = e
    params = {"collections": ",".join(ids), "limit": body["limit"]}
    if "bbox" in body:
        params["bbox"] = ",".join(str(v) for v in body["bbox"])
    if "intersects" in body:
        params["intersects"] = json.dumps(body["intersects"])
    if "datetime" in body:
        params["datetime"] = body["datetime"]
    try:
        return _paged(entry, "GET", _with_params(url, params), body, filters, max_items, max_cloud_cover,
                      newest_first, local=True)
    except CloudError as e:
        raise (e if not _no_endpoint(e) else first) from None


def _with_params(url: str, params: dict) -> str:
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)


def _items_search(entry, ids, body, filters, max_items, max_cloud_cover, newest_first):
    """GET each collection's ``/items`` (OGC API Features), filtered here."""
    frames = []
    for cid in ids:
        params = {"limit": body["limit"]}
        if "bbox" in body or "intersects" in body:
            params["bbox"] = ",".join(str(v) for v in (body.get("bbox") or _intersects_box(body)))
        if "datetime" in body:
            params["datetime"] = body["datetime"]
        url = _with_params(_join(entry["url"], "collections", urllib.parse.quote(cid, safe=""), "items"), params)
        frames.append(_paged(entry, "GET", url, body, filters, max_items, max_cloud_cover, newest_first,
                             local=True, collection=cid))
    if len(frames) == 1:
        return frames[0]
    import pandas as pd
    out = pd.concat(frames, ignore_index=True)
    out = out.sort_values("datetime", ascending=not newest_first, na_position="last").head(max_items)
    out = out.reset_index(drop=True)
    out.attrs.update(truncated=any(f.attrs["truncated"] for f in frames), matched=None, catalog=entry["name"])
    return out


def _paged(entry, method, url, body, filters, max_items, max_cloud_cover, newest_first, *, local,
           collection=None):
    """Follow a search's pages up to ``max_items`` (+1, to tell a cut result).
    ``local`` re-checks the property filters and sorts here, for a server
    that was not asked to (a GET, or a search without ``sortby``)."""
    payload = body if method == "POST" else None
    rows: list[dict] = []
    matched: int | None = None
    dropped = 0
    seen: set[tuple] = set()
    pages = 0
    while len(rows) <= max_items and pages < _MAX_PAGES:
        key = (method, url, json.dumps(payload, sort_keys=True))
        if key in seen:
            break
        seen.add(key)
        page = post_json_body(url, payload) if method == "POST" else fetch_json(url)
        if not isinstance(page, dict) or not isinstance(page.get("features"), list):
            raise ValueError(f"{url} did not return search results; is {entry['url']!r} "
                             f"the root URL of a STAC API?")
        pages += 1
        if pages == 1:
            matched = page.get("numberMatched")
            if matched is None:
                matched = (page.get("context") or {}).get("matched")
        for item in page["features"]:
            if not isinstance(item, dict):
                continue
            if collection and not item.get("collection"):
                item = {**item, "collection": collection}
            row = _scene_row(entry, item)
            # Some servers ignore the query extension; do not hand back what was excluded.
            if max_cloud_cover is not None and row["cloud_cover"] is not None \
                    and row["cloud_cover"] > float(max_cloud_cover):
                dropped += 1
                continue
            if local and filters and not _matches_query(item.get("properties") or {}, filters):
                dropped += 1
                continue
            rows.append(row)
        nxt = _next_request(page, url, body)
        if nxt is None:
            break
        method, url, payload = nxt

    truncated = len(rows) > max_items
    if local:
        rows.sort(key=lambda r: r["datetime"] or "", reverse=bool(newest_first))
    df = frame(rows[:max_items], _SCENE_COLUMNS)
    df.attrs["truncated"] = truncated
    df.attrs["matched"] = None if dropped or not isinstance(matched, int) else matched
    df.attrs["catalog"] = entry["name"]
    return df


def footprints(scenes: Any) -> dict:
    """The outlines of the scenes a search found, as a GeoJSON FeatureCollection.

    Hands the footprints to a map or to the Esri tools: ``georest.esri`` works
    in GeoJSON the same way.

    Args:
        scenes: The ``pandas.DataFrame`` returned by :func:`search`.

    Returns:
        A GeoJSON FeatureCollection dict, one Feature per scene that has a
        shape, with ``id``, ``collection``, ``datetime``, ``cloud_cover`` and
        ``platform`` as properties.

    Raises:
        ValueError: If ``scenes`` is not a search result (it has no ``geometry``
            column).

    Example::

        from georest.cloud import stac

        scenes = stac.search("earth-search", "sentinel-2-l2a",
                             bbox=(-114.2, 46.8, -113.8, 47.1), max_items=5)
        stac.footprints(scenes)["features"][0]["properties"]
    """
    columns = getattr(scenes, "columns", None)
    if columns is None or "geometry" not in columns or "id" not in columns:
        raise ValueError("footprints() takes the table that stac.search() returns "
                         "(it needs the id and geometry columns)")

    def clean(value):
        return None if value is None or (isinstance(value, float) and value != value) else value

    features = []
    for _, row in scenes.iterrows():
        geometry = row["geometry"]
        if not isinstance(geometry, dict):
            continue
        features.append({
            "type": "Feature", "id": row["id"], "geometry": geometry,
            "properties": {name: clean(row[name]) for name in
                           ("id", "collection", "datetime", "cloud_cover", "platform")
                           if name in columns},
        })
    return {"type": "FeatureCollection", "features": features}


# --------------------------------------------------------------------------
# Assets and signing
# --------------------------------------------------------------------------

def _needs_token(href: str) -> bool:
    host = urllib.parse.urlsplit(href).hostname or ""
    return host.endswith(_SIGNED_HOST_SUFFIX) and "sig=" not in href


#: the clock tokens are checked against (tests replace it)
_now = time.time
#: collection -> (token, expiry as epoch seconds); a token is reused until
#: five minutes before it expires
_TOKENS: dict = {}
_RENEW_BEFORE_S = 300
#: one token request at a time, so files opened side by side (to_collection)
#: share one instead of each asking (Planetary Computer answers that with 429)
_TOKEN_LOCK = threading.Lock()


def _container(href: str) -> str:
    """``account/container`` of a Planetary Computer storage link: what its
    read token is issued for."""
    parts = urllib.parse.urlsplit(href)
    account = (parts.hostname or "")[:-len(_SIGNED_HOST_SUFFIX)]
    return f"{account}/{parts.path.lstrip('/').split('/', 1)[0]}"


def _token(collection: str) -> tuple[str, float | None]:
    """Planetary Computer's read token for ``collection``, or for a storage
    container named ``account/container``, and its expiry."""
    with _TOKEN_LOCK:
        cached = _TOKENS.get(collection)
        if cached and (cached[1] is None or cached[1] - _RENEW_BEFORE_S > _now()):
            return cached
        return _new_token(collection)


def _new_token(collection: str) -> tuple[str, float | None]:
    reply = fetch_json(_SIGN_TOKEN_URL + urllib.parse.quote(collection, safe="/"))
    token = reply.get("token") if isinstance(reply, dict) else None
    if not token:
        raise CloudError(f"Planetary Computer did not issue a token for {collection!r}; "
                         f"is it a collection there?")
    expiry = None
    raw = reply.get("msft:expiry") if isinstance(reply, dict) else None
    if raw:
        expiry = _dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    _TOKENS[collection] = (token, expiry)
    return _TOKENS[collection]


def _sign_hrefs(hrefs: list[str], entry: dict, collection: str) -> list[str]:
    """``hrefs`` with Planetary Computer's read token added: the token for
    each link's storage account and container, which is what a file accepts."""
    if entry["assets"] != "sign":
        raise ValueError(f"catalog {entry['name']!r} does not need signed links "
                         f"(its files are {entry['assets']!r}); only Planetary Computer does")
    # a token is for one storage container, and a collection's own token can
    # be for another container than its files (MODIS's COGs refuse it)
    tokens = {c: _token(c)[0] for c in {_container(h) for h in hrefs if _needs_token(h)}}
    return [h + ("&" if "?" in h else "?") + tokens[_container(h)] if _needs_token(h) else h for h in hrefs]


def _access(entry: dict, collection: str) -> str:
    return (entry["collections"].get(collection) or {}).get("assets", entry["assets"])


def signer_for(catalog: str, collection: str, href: str):
    """A callable returning (a readable link to ``href``, when it expires as
    epoch seconds), signing afresh whenever it is called near the expiry; None
    when the catalog's files need no signing. georest's COG reader takes it,
    so a map left open keeps drawing after a token runs out."""
    entry = _resolve(catalog)
    if _access(entry, collection) != "sign":
        return None

    def signer():
        signed = _sign_hrefs([href], entry, collection)[0]
        return signed, (_TOKENS.get(_container(href), (None, None))[1] if _needs_token(href) else None)

    return signer


def gdal_env_for(catalog: str, collection: str, href: str | None = None) -> dict:
    """GDAL settings for reading this catalog's files: Earthdata's bearer token
    from ``EARTHDATA_TOKEN``; unsigned requests for open files in S3 (a public
    bucket refuses a request signed with credentials it does not know, such as
    a stale key on the machine); nothing else for open or signed files. Raises
    PermissionError, saying what is needed, for Earthdata without a token and
    for requester-pays buckets."""
    entry = _resolve(catalog)
    access = _access(entry, collection)
    if access == "earthdata":
        token = os.environ.get("EARTHDATA_TOKEN")
        if not token:
            raise PermissionError(f"{entry['name']}'s files need a NASA Earthdata Login token: set the "
                                  "EARTHDATA_TOKEN environment variable (https://urs.earthdata.nasa.gov).")
        return {"GDAL_HTTP_HEADERS": f"Authorization: Bearer {token}"}
    if access == "requester-pays":
        raise PermissionError(f"{collection} in {entry['name']} is in a requester-pays bucket: reading it "
                              "needs AWS credentials, and the reader pays the transfer. georest does not "
                              "read requester-pays files.")
    if access == "open" and href and str(href).startswith(("s3://", "/vsis3/")):
        return {"AWS_NO_SIGN_REQUEST": "YES"}
    return {}


def sign(href: Any, collection: str, *, catalog: str = "planetary-computer") -> Any:
    """Make Planetary Computer file links readable, with a short-lived token.

    A Planetary Computer file refuses to download until its link carries a
    token. The token lasts under an hour and grants read access to that
    collection's files, so treat a signed link like a password: use it, do not
    share or store it. Links that are not Planetary Computer storage, or are
    already signed, come back unchanged.

    Args:
        href: One link, or a list of links.
        collection: The collection the files belong to ("sentinel-2-l2a").
            The token itself is for each link's storage container, which is
            what the file accepts.
        catalog: The catalog; only "planetary-computer" signs.

    Returns:
        The same kind of value as ``href``: a string, or a list of strings.

    Raises:
        ValueError: If ``catalog`` does not use signed links.
        CloudError: If the token cannot be had.

    Example::

        from georest.cloud import stac

        scenes = stac.search("planetary-computer", "sentinel-2-l2a",
                             bbox=(-114.2, 46.8, -113.8, 47.1), max_items=1)
        row = scenes.iloc[0]
        files = stac.assets(row["catalog"], row["collection"], row["id"])
        stac.sign(files.loc[files["key"] == "B04", "href"].iloc[0], "sentinel-2-l2a")
    """
    entry = _resolve(catalog)
    if isinstance(href, str):
        return _sign_hrefs([href], entry, collection)[0]
    return _sign_hrefs([str(h) for h in href], entry, collection)


def assets(catalog: str, collection: str, item: str | None = None, *, sign: bool = False) -> Any:
    """The files of one scene, one row per file.

    Args:
        catalog: A name from :func:`catalogs`, or a STAC API root URL.
        collection: The scene's collection id (the ``collection`` column of a
            search).
        item: The scene's id (the ``id`` column of a search).
        sign: Add Planetary Computer's read token to each link so it
            downloads. Has no effect on catalogs whose links need none. See
            :func:`sign` for what a signed link is.

    Returns:
        A ``pandas.DataFrame``, one row per file: ``catalog``, ``collection``,
        ``item``, ``key`` (the file's name in the scene: "B04", "visual"),
        ``title``, ``type`` (media type), ``roles`` (comma-separated: "data",
        "thumbnail"), ``access`` (how the link is read; see :func:`catalogs`)
        and ``href``. ``s3://`` links are returned as given: they are not
        https and need an S3 reader.

    Raises:
        CloudError: If the scene is not found or the server cannot be reached.
        ValueError: If the server's reply is not a STAC item.

    Example::

        from georest.cloud import stac

        scenes = stac.search("earth-search", "sentinel-2-l2a",
                             bbox=(-114.2, 46.8, -113.8, 47.1), max_items=1)
        row = scenes.iloc[0]
        stac.assets(row["catalog"], row["collection"], row["id"])[["key", "href"]]
    """
    entry = _resolve(catalog)
    cid = str(collection).strip()
    iid = None if item is None else str(item).strip()
    if not cid or iid == "":
        raise ValueError("assets() needs the collection id and the item id of a scene "
                         "(or only the collection id, for the collection's own files)")
    if _is_static(entry):
        cdoc, curl = _static_collection(entry, cid)
        if iid is None:
            found, url = cdoc, curl
        else:
            found = url = None
            for doc, u in walk(curl, lambda x: fetch_json(x), want="items"):
                if doc.get("id") == iid:
                    found, url = doc, u
                    break
            if found is None:
                raise ValueError(f"no item {iid!r} in collection {cid!r} of {entry['url']}")
    else:
        parts = ["collections", urllib.parse.quote(cid, safe="")]
        if iid is not None:
            parts += ["items", urllib.parse.quote(iid, safe="")]
        url = _join(entry["url"], *parts)
        found = fetch_json(url)
    if not isinstance(found, dict) or not isinstance(found.get("assets"), dict):
        raise ValueError(f"{url} did not return a STAC {'item' if iid else 'collection'} with assets")
    base = self_url(found, url)
    access = (entry["collections"].get(cid) or {}).get("assets", entry["assets"])
    rows = []
    for key, asset in found["assets"].items():
        asset = asset if isinstance(asset, dict) else {}
        roles = asset.get("roles")
        href = absolute(asset.get("href"), base) if isinstance(asset.get("href"), str) else asset.get("href")
        rows.append({"catalog": entry["name"], "collection": cid, "item": iid, "key": key,
                     "title": asset.get("title"), "type": asset.get("type"),
                     "roles": ", ".join(map(str, roles)) if isinstance(roles, list) else None,
                     "access": access, "href": href, "opens_as": opens_as({**asset, "href": href})})
    if sign and access == "sign":
        hrefs = [r["href"] for r in rows if isinstance(r["href"], str)]
        signed = iter(_sign_hrefs(hrefs, entry, cid))
        for r in rows:
            if isinstance(r["href"], str):
                r["href"] = next(signed)
    df = frame(rows, _ASSET_COLUMNS)
    # a file georest does not open says None (pandas would make it NaN in a text column)
    df["opens_as"] = df["opens_as"].astype(object).where(df["opens_as"].notna(), None)
    df.attrs["assets"] = found["assets"]  # each file's whole STAC metadata (classes, bands), for open_asset
    df.attrs["properties"] = found.get("properties") or {}  # the item's, for open_asset (how its numbers read)
    return df
