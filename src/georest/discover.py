"""One search across every place georest finds data.

Data is listed in many catalogs, each with its own search: georest's own
directory of services, ArcGIS Online and the Imagery portal (IIPP), the
Forest Service's Enterprise Data Warehouse (EDW), the STAC catalogs georest
knows and every catalog STAC Index lists, Source Cooperative, and USGS
ScienceBase. :func:`search` asks them all at once and returns one table,
best matches first, with what to pass next::

    from georest import discover
    from georest.cloud import stac

    found = discover.search("treemap")
    row = found.iloc[0]          # Source Cooperative's TreeMap, with its own STAC catalog
    stac.search(row, bbox=(-114.2, 46.8, -113.8, 47.1))

Every row has the same columns, whatever its source:

``source``
    Where it was found: "directory", "stac", "sourcecoop", "edw", "agol",
    "iipp" or "sciencebase".
``title``, ``kind``, ``summary``
    What it is: a STAC collection, a Feature Service, a dataset with a STAC
    catalog, a data release.
``url``
    Its address: a service, a collection, a dataset's folder, an item page.
``catalog``, ``collection``, ``id``
    What to pass next: ``catalog`` and ``collection`` for ``stac.search``
    (which also takes the row itself), the portal item ``id``, the Source
    Cooperative dataset ``id``, the ScienceBase item ``id``.
``reader``
    The georest function that reads it.
``score``
    How well the words matched: every word must appear (at the start of a
    word, ignoring case and plurals) in the title, summary or keywords;
    words in the title count most. What georest can open directly ranks
    up (a STAC collection, a service, a dataset with a STAC catalog or
    files georest reads), and what it cannot ranks down (a folder, an item
    with no files, a web map or app, anything deprecated). Rows are then
    mixed so one source does not fill the top when scores are close.

A source that fails or takes longer than ``timeout`` is listed in
``df.attrs["failed"]``, never raised; the others' rows are kept.

STAC collections are found in each catalog's list of collections. STAC Index
lists about 150 catalogs but has no search of their collections, so georest
reads each catalog's list once and keeps it on disk for a week
(``$GEOREST_CACHE/stac``); a first search reads them in the background and
uses those that answer in time (``df.attrs["partial"]`` names the rest).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any

__all__ = ["search", "SOURCES", "COLUMNS"]

#: Every source, in the order rows of equal score are listed.
SOURCES = ("directory", "stac", "sourcecoop", "edw", "agol", "iipp", "sciencebase")

COLUMNS = ("source", "title", "kind", "summary", "url", "catalog", "collection", "id", "reader", "score")

_STOP = frozenset("a an and the of in on for to by with from data dataset datasets".split())

#: per-thread state: the deadline a source has, the catalogs it did not reach
_local = threading.local()


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("sses"):
        return word[:-2]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _words(query: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", str(query or "").lower()) if w not in _STOP]
    return [_stem(w) for w in words]


def _hits(words: list[str], text: str) -> int:
    low = str(text or "").lower()
    return sum(1 for w in words if re.search(r"(?<![a-z0-9])" + re.escape(w), low))


def _score(query: str, title: Any, text: Any) -> float:
    """How well ``query`` matches a row: 0 when a word is missing from the
    title and text together; more when words are in the title, and more
    again when the whole query is."""
    words = _words(query)
    if not words:
        return 1.0
    title = str(title or "")
    in_title = _hits(words, title)
    if _hits(words, f"{title} {text}") < len(words):
        return 0.0
    phrase = " ".join(re.findall(r"[a-z0-9]+", str(query).lower()))
    flat = " ".join(re.findall(r"[a-z0-9]+", title.lower()))
    return round(1 + 2 * in_title / len(words) + (1 if phrase and phrase in flat else 0)
                 + (0.5 if phrase and flat == phrase else 0), 3)


# --------------------------------------------------------------------------
# Sources: each takes (query, bbox, datetime "a/b" or None, limit) and
# returns rows (dicts with any of COLUMNS, and "text": more words to match)
# --------------------------------------------------------------------------

def _from_directory(query, bbox, when, limit):
    from . import directory
    rows = []
    for r in directory.search("").to_dict("records"):
        rows.append({"title": r["title"], "kind": r["kind"], "summary": r["description"], "url": r["url"],
                     "id": r["id"], "reader": r["reader"], "text": f"{r['id']} {r['module']}"})
    return rows


def _portal(name):
    def search(query, bbox, when, limit):
        from .esri import portal
        filters = {}
        if bbox is not None:
            filters["bbox"] = ",".join(f"{v:g}" for v in bbox)
        items = portal.searchPortal(query, portal=name, limit=limit, **filters)
        base = portal._resolve_portal(name)
        rows = []
        for it in items:
            url = it.get("url") or it.get("data_url") or f"{base}/home/item.html?id={it.get('id', '')}"
            rows.append({"title": it.get("title"), "kind": it.get("type"), "summary": it.get("snippet"),
                         "url": url, "id": it.get("id"),
                         "reader": "georest.esri.portal.getServiceMetadata" if it.get("url") else None,
                         "text": " ".join(map(str, it.get("tags") or []))})
        return rows
    return search


def _edw_title(name: str) -> str:
    short = name.split("/", 1)[-1]
    short = re.sub(r"^EDW_", "", short)
    short = re.sub(r"_\d+$", "", short)
    return short.replace("_", " ")


def _from_edw(query, bbox, when, limit):
    from .usfs import edw
    found = {s["name"]: s for s in edw.search_edw_services("")}
    aliased = set()
    if str(query or "").lower().strip() in getattr(edw, "_KEYWORD_ALIASES", {}):
        aliased = {s["name"] for s in edw.search_edw_services(query)}
    rows = []
    for name, s in found.items():
        short = name.split("/", 1)[-1]
        rows.append({"title": _edw_title(name), "kind": s.get("type"), "summary": s.get("description") or None,
                     "url": s.get("url"), "id": short, "reader": "georest.usfs.edw.get_detail_layers",
                     "text": f"{short} {s.get('theme') or ''} {query if name in aliased else ''}"})
    return rows


def _from_sciencebase(query, bbox, when, limit):
    from .usgs import sciencebase
    df = sciencebase.search(query, limit=limit)
    return [{"title": r.get("title"), "kind": r.get("item_type"), "summary": r.get("summary"), "url": r.get("url"),
             "id": r.get("id"), "reader": "georest.usgs.sciencebase.files", "files": r.get("files")}
            for r in df.to_dict("records")]


def _overlaps(box, bbox) -> bool:
    return not (box[0] > bbox[2] or box[2] < bbox[0] or box[1] > bbox[3] or box[3] < bbox[1])


def _in_time(interval, when) -> bool:
    """Whether a [start, end] interval (either may be None) meets ``when`` ("a/b")."""
    if not when or not interval:
        return True
    a, b = when.split("/")
    start, end = (str(v)[:10] if v else None for v in (list(interval) + [None, None])[:2])
    if b != ".." and start and start > b[:10]:
        return False
    if a != ".." and end and end < a[:10]:
        return False
    return True


def _from_sourcecoop(query, bbox, when, limit):
    from concurrent.futures import ThreadPoolExecutor

    from .cloud import sourcecoop, stac
    scored = []
    for rec in sourcecoop._load():
        ds = f"{rec['account_id']}/{rec['product_id']}"
        box = sourcecoop._bbox_of(rec)
        if bbox is not None and (box is None or not _overlaps(box, bbox)):
            continue
        try:
            interval = rec["extent"]["temporal"]["interval"][0]
        except (KeyError, IndexError, TypeError):
            interval = None
        if not _in_time(interval, when):
            continue
        text = f"{ds} {rec.get('description') or ''} {' '.join(map(str, rec.get('keywords') or []))}"
        score = _score(query, rec.get("title"), text)
        if score > 0:
            scored.append((-score, -(rec.get("featured") or 0), len(scored), rec, ds, text))
    scored.sort(key=lambda t: t[:3])
    top = scored[:limit]
    with ThreadPoolExecutor(max_workers=8) as pool:
        catalogs = list(pool.map(lambda t: _quiet(sourcecoop.stac_catalog, t[4]), top))
    slugs = {}
    try:
        slugs = {str(e.get("url")): e.get("slug") for e in stac._index_list()}
    except Exception:
        pass
    rows = []
    for (_s, _f, _n, rec, ds, text), cat in zip(top, catalogs):
        fmt = sourcecoop._format_of(rec)
        rows.append({"title": rec.get("title"), "summary": sourcecoop._summary(rec.get("description")),
                     "kind": "dataset with a STAC catalog" if cat else f"dataset ({fmt})" if fmt else "dataset",
                     "url": sourcecoop._DATA_URL.format(account=rec["account_id"], product=rec["product_id"]),
                     "catalog": slugs.get(cat) or cat, "id": ds,
                     "reader": "georest.cloud.stac.search" if cat else "georest.cloud.sourcecoop.files",
                     "text": text, "format": fmt})
    return rows


def _quiet(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


# --------------------------------------------------------------------------
# STAC: every catalog's collections, read once and kept on disk
# --------------------------------------------------------------------------

#: catalog URL -> its collections (compact), or {"error": ...}; for the process
_HARVESTED: dict[str, Any] = {}
_IN_FLIGHT: set[str] = set()
_LOCK = threading.Lock()
#: catalogs read at once
_HARVEST_SLOTS = threading.Semaphore(12)
#: a list is kept for a week; a catalog that did not answer is asked again after a day
_KEEP_SECONDS = 7 * 86_400
_RETRY_SECONDS = 86_400
#: documents read from a static catalog, collections from an API, seconds per request
_WALK_BUDGET = 40
_MAX_COLLECTIONS = 2000
_REQUEST_SECONDS = 20


def _stac_catalogs() -> list[dict]:
    """The catalogs searched: the ones built into georest, then the public ones STAC Index lists."""
    from .cloud import catalogs as registry
    from .cloud import stac
    entries = [stac._resolve(n) for n in registry.names()]
    known = {e["url"].rstrip("/") for e in entries}
    try:
        listing = stac._index_list()
    except Exception:
        listing = []
    for record in listing:
        if record.get("isPrivate") or record.get("access") not in (None, "public"):
            continue
        entry = registry.from_index(record)
        if entry["url"] and entry["url"].rstrip("/") not in known:
            known.add(entry["url"].rstrip("/"))
            entries.append(entry)
    return entries


def _compact(doc: dict, url: str) -> dict:
    try:
        box = doc["extent"]["spatial"]["bbox"][0][:4]
    except (KeyError, IndexError, TypeError):
        box = None
    try:
        interval = doc["extent"]["temporal"]["interval"][0][:2]
    except (KeyError, IndexError, TypeError):
        interval = None
    return {"id": str(doc.get("id", "")), "title": doc.get("title"), "description": doc.get("description"),
            "keywords": [str(k) for k in doc.get("keywords") or []], "bbox": box, "interval": interval,
            "url": url}


def _read_collections(entry: dict) -> list[dict]:
    """A catalog's collections, a few requests at most."""
    from .cloud import stac
    from .cloud._static import walk

    def get(url, params=None):
        return stac.fetch_json(url, params, timeout=_REQUEST_SECONDS, retries=1)

    def walked():
        # quiet, not catch_warnings: this runs in a thread, and another
        # thread's catch_warnings ending restores the filters under it
        return [_compact(doc, u) for doc, u in walk(entry["url"], get, want="collections",
                                                     page_budget=_WALK_BUDGET, quiet=True)]

    if entry.get("kind") == "static":
        return walked()
    url, params, found, seen = stac._join(entry["url"], "collections"), {"limit": 100}, [], set()
    try:
        while url and url not in seen and len(found) < _MAX_COLLECTIONS:
            seen.add(url)
            page = get(url, params)
            if not isinstance(page, dict) or not isinstance(page.get("collections"), list):
                raise ValueError(f"{url} did not return a list of collections")
            found += [_compact(c, stac._join(entry["url"], "collections", str(c.get("id", ""))))
                      for c in page["collections"] if isinstance(c, dict)]
            url, params = stac._next_url(page, url), None
    except Exception:
        if found:
            return found
        return walked()  # a catalog of APIs, or a static catalog listed as an API
    return found


def _harvest(entry: dict, slots: Any = None) -> None:
    from .cloud import _cache
    key = "collections-" + entry["url"]
    try:
        with slots or _HARVEST_SLOTS:
            _READING.add(entry["url"])
            try:
                value: Any = _read_collections(entry)
            except Exception as e:
                value = {"error": " ".join(str(e).split())}
            finally:
                _READING.discard(entry["url"])
        if isinstance(value, dict):
            _cache.put("failed-" + key, value)
        else:
            _cache.put(key, value)
            _cache.forget("failed-" + key)  # it was slow, not failing
        with _LOCK:
            _HARVESTED[entry["url"]] = value
    finally:
        with _LOCK:
            _IN_FLIGHT.discard(entry["url"])


def _collections_of(entries: list[dict], deadline: float) -> tuple[dict, list[str]]:
    """{catalog url: collections} for every catalog read by ``deadline``, and
    the names of those still being read (they finish in the background).

    The calling thread's ``_local.workers`` caps how many catalogs are read
    at once (default 12), and ``_local.progress``, when set, is called as
    the reading goes with (catalogs read, catalogs, names being read)."""
    from .cloud import _cache
    workers = getattr(_local, "workers", None)
    slots = threading.Semaphore(workers) if workers else _HARVEST_SLOTS
    progress = getattr(_local, "progress", None)
    start = []
    with _LOCK:
        for e in entries:
            url = e["url"]
            if url in _HARVESTED or url in _IN_FLIGHT:
                continue
            kept = _cache.get("collections-" + url, _KEEP_SECONDS)
            if kept is None:
                kept = _cache.get("failed-collections-" + url, _RETRY_SECONDS)
            if kept is not None:
                _HARVESTED[url] = kept
                continue
            _IN_FLIGHT.add(url)
            start.append(e)
    for e in start:
        threading.Thread(target=_harvest, args=(e, slots), daemon=True, name=f"georest-stac-{e['name']}").start()
    while True:
        if progress is not None:
            with _LOCK:
                read = sum(1 for e in entries if e["url"] not in _IN_FLIGHT)
                reading = [e["name"] for e in start if e["url"] in _IN_FLIGHT and _reading(e["url"])]
            progress(read, len(entries), reading)  # outside the lock: drawing may be slow
        with _LOCK:
            pending = [e["name"] for e in entries if e["url"] in _IN_FLIGHT]
            if not pending or time.time() >= deadline:
                for e in entries:
                    if e["url"] in _IN_FLIGHT:
                        # A second search that runs out of time on the same
                        # catalog marks it slow: not waited for again for a
                        # day, unless it finishes first (its list is kept).
                        if _cache.get("slow-collections-" + e["url"], _RETRY_SECONDS) is not None:
                            _cache.put("failed-collections-" + e["url"],
                                       {"error": "still being read when two searches' time ran out"})
                        else:
                            _cache.put("slow-collections-" + e["url"], {"at": time.time()})
                return {e["url"]: _HARVESTED.get(e["url"]) for e in entries}, pending
        time.sleep(0.05)


#: catalog URL -> True while its list is being read (it holds a slot), not
#: just waiting for one
_READING: set[str] = set()


def _reading(url: str) -> bool:
    return url in _READING


def _from_stac(query, bbox, when, limit):
    from .cloud import stac
    entries = _stac_catalogs()
    lists, pending = _collections_of(entries, getattr(_local, "deadline", time.time() + 25))
    _local.partial = pending
    rows, seen = [], set()
    for e in entries:
        rows.append({"title": e.get("title") or e["name"], "kind": f"STAC catalog ({e.get('kind', 'api')})",
                     "summary": stac._summary(e.get("notes")), "url": e["url"], "catalog": e["name"], "collection": None,
                     "id": e["name"], "reader": "georest.cloud.stac.collections", "text": e["name"]})
        found = lists.get(e["url"])
        if not isinstance(found, list):
            continue
        for c in found:
            if bbox is not None and c.get("bbox") and len(c["bbox"]) == 4:
                try:
                    if not _overlaps([float(v) for v in c["bbox"]], bbox):
                        continue
                except (TypeError, ValueError):
                    pass
            if not _in_time(c.get("interval"), when) or (e["name"], c["id"]) in seen:
                continue
            seen.add((e["name"], c["id"]))
            rows.append({"title": c.get("title") or c["id"], "kind": "STAC collection",
                         "summary": stac._summary(c.get("description")), "url": c.get("url"),
                         "catalog": e["name"], "collection": c["id"], "id": c["id"],
                         "reader": "georest.cloud.stac.search",
                         "text": f"{c['id']} {c.get('description') or ''} {' '.join(c.get('keywords') or [])}"})
    return rows


_SOURCES = {
    "directory": _from_directory,
    "stac": _from_stac,
    "sourcecoop": _from_sourcecoop,
    "edw": _from_edw,
    "agol": _portal("agol"),
    "iipp": _portal("iipp"),
    "sciencebase": _from_sciencebase,
}


# --------------------------------------------------------------------------
# The search
# --------------------------------------------------------------------------

#: fields an adapter may add for ranking, not shown
_HIDDEN = ("files", "format")

#: what georest opens from Source Cooperative (the dataset's main file type);
#: not Icechunk, whose repositories georest.multidim does not read
_OPENS = frozenset("tif tiff cog parquet geoparquet pmtiles fgb flatgeobuf zarr copc laz las gpkg "
                   "geojson json nc nc4 h5 hdf5 csv shp zip".split())
#: ArcGIS item types that show data but are not it
_NOT_DATA = ("web map", "web mapping application", "application", "storymap", "dashboard", "web scene",
             "document link", "pdf", "image", "map document", "layer package", "experience")
#: ArcGIS file items georest reads (georest.esri.portal.FILE_TYPES)
_FILE_ITEMS = ("shapefile", "csv", "kml", "geojson", "geopackage", "file geodatabase")
#: how much one more row from the same source costs, when the top rows are chosen
_SAME_SOURCE_COST = 0.3


def _openness(source: str, row: dict) -> float:
    """How directly georest can open what a row points to, as a score
    adjustment: up for a STAC collection, a service, a dataset with a STAC
    catalog or files georest reads; down for a folder, an item with no
    files, a web map or app, anything marked deprecated."""
    text = f"{row.get('title') or ''} {row.get('summary') or ''}".lower()
    kind = str(row.get("kind") or "").lower()
    adjust = -1.5 if "deprecated" in text or "superseded" in text else 0.0
    if source in ("directory", "edw"):
        return adjust + 0.5
    if source == "stac":
        return adjust + (0.5 if kind == "stac collection" else 0.0)
    if source == "sourcecoop":
        if row.get("catalog"):
            return adjust + 0.5
        return adjust + (0.25 if str(row.get("format") or "").lower() in _OPENS else -0.25)
    if source in ("agol", "iipp"):
        if "service" in kind:
            return adjust + 0.5
        if kind in _FILE_ITEMS:
            return adjust + 0.25
        if kind in _NOT_DATA:
            return adjust - 1.0
        return adjust
    if source == "sciencebase":
        files = row.get("files")
        if "folder" in kind.split(", ") or not files:
            return adjust - 1.0
        return adjust + 0.25
    return adjust


def _interleave(rows: list[dict]) -> list[dict]:
    """``rows`` (best first) reordered so one source does not fill the top
    when another's scores are close: each pick costs its source's next row
    :data:`_SAME_SOURCE_COST`. ``score`` keeps the row's own value."""
    left, picked, used = list(rows), [], {}
    while left:
        best = max(range(len(left)), key=lambda i: (
            left[i]["score"] - _SAME_SOURCE_COST * used.get(left[i]["source"], 0), -i))
        row = left.pop(best)
        used[row["source"]] = used.get(row["source"], 0) + 1
        picked.append(row)
    return picked


#: the modules each source reads with, imported before the sources' threads
#: start: two threads importing one package at once can deadlock
#: (Python's _DeadlockError)
_MODULES = {
    "directory": ("georest.directory",),
    "stac": ("georest.cloud.stac", "georest.cloud.catalogs", "georest.cloud._static"),
    "sourcecoop": ("georest.cloud.sourcecoop", "georest.cloud.stac"),
    "edw": ("georest.usfs.edw",),
    "agol": ("georest.esri.portal",),
    "iipp": ("georest.esri.portal",),
    "sciencebase": ("georest.usgs.sciencebase",),
}


def _prepare(names) -> None:
    import importlib
    for name in names:
        for module in _MODULES.get(name, ()):
            importlib.import_module(module)
    if "directory" in names:
        from . import directory
        for _ident, _title, _kind, source, _reader, _desc in directory._ENTRIES:
            importlib.import_module(source.rsplit(".", 1)[0])
        for module in directory._READER_MODULE.values():
            importlib.import_module(module)
    import pandas  # noqa: F401 - every source builds or reads a DataFrame


class _Progress:
    """What :func:`search` shows while it runs: which sources are still
    working, how far the STAC catalogs' lists are read and which are being
    read, and how long each finished source took. Source threads report;
    only the calling thread draws."""

    def __init__(self, names, verbose):
        from ._progress import in_notebook, status_bar
        self.names, self.lock = list(names), threading.Lock()
        self.finished: dict[str, str] = {}
        self.catalogs: tuple | None = None
        show = in_notebook() if verbose is None else bool(verbose)
        self.bar = status_bar(len(self.names), "discover.search", "sources", eta=False) if show else None

    def catalog_lists(self, read, total, reading):
        with self.lock:
            self.catalogs = (read, total, list(reading))

    def done(self, name, seconds, error, matches):
        with self.lock:
            self.finished[name] = (f"{name} failed ({error})" if error else
                                   f"{name} {matches} match{'' if matches == 1 else 'es'}, {seconds:g} s")
        if self.bar is not None:
            self.bar.update(1)
        self.draw()

    def _stac(self):
        if not self.catalogs:
            return "stac (listing catalogs)"
        read, total, reading = self.catalogs
        return f"stac (catalogs {read} of {total} read" + (f"; reading {', '.join(reading)})" if reading else ")")

    def text(self):
        with self.lock:
            running = [self._stac() if n == "stac" else n for n in self.names if n not in self.finished]
            done = [self.finished[n] for n in self.names if n in self.finished]
            if "stac" in self.finished and self.catalogs:
                done = [d + f", {self.catalogs[0]} catalogs read" if d.startswith("stac ") else d for d in done]
        return (f"working: {', '.join(running)}" if running else "all sources answered") + (
            f" | done: {'; '.join(done)}" if done else "")

    def draw(self):
        if self.bar is not None:
            self.bar.set_postfix_str(self.text(), refresh=True)

    def close(self):
        if self.bar is not None:
            self.draw()
            self.bar.close()


def search(query: str = "", *, bbox: Any = None, datetime: Any = None, sources: Any = None,
           limit: int = 10, timeout: float = 30.0, workers: int = 12, verbose: Any = None) -> Any:
    """Find data by words across georest's sources at once, best matches first.

    Args:
        query: Words to look for ("land cover", "wildfire perimeters",
            "lidar"). Every word must match, at the start of a word,
            ignoring case and plurals.
        bbox: Keep what overlaps ``(west, south, east, north)`` in decimal
            degrees, where the source records a place (STAC collections,
            Source Cooperative, the portals).
        datetime: Keep what covers this time, where the source records one
            (STAC collections, Source Cooperative): ``"2020/2023"``,
            ``"2023-07-01"``, a ``(start, end)`` pair.
        sources: Which of :data:`SOURCES` to ask (default all).
        limit: The most rows from each source.
        timeout: Seconds to wait for the sources. One still working then is
            listed in ``df.attrs["failed"]`` and left out.
        workers: The most STAC catalogs read at once (their lists of
            collections; each catalog is a different host, and each is read
            once a week). The sources themselves always run together.
        verbose: Show a status bar of what each source is doing: ``None``
            (the default) shows it in a notebook only, ``True`` everywhere
            (printed lines outside a notebook), ``False`` never.

    Returns:
        A ``pandas.DataFrame`` with :data:`COLUMNS` (see the module's
        description), best match first. ``df.attrs["failed"]`` lists
        ``{"source", "error"}`` for each source that failed or timed out,
        ``df.attrs["seconds"]`` how long each source took, and
        ``df.attrs["partial"]`` the STAC catalogs whose collections were not
        read yet (a first search; they are read in the background and kept).

    Raises:
        ValueError: If ``sources`` names one georest does not have, or
            ``bbox`` or ``datetime`` cannot be read.

    Example::

        from georest import discover
        from georest.cloud import stac

        found = discover.search("treemap")
        found[["source", "title", "kind", "catalog", "id"]]
        stac.search(found.iloc[0], bbox=(-114.2, 46.8, -113.8, 47.1))
    """
    from .cloud._frames import check_bbox, frame
    from .cloud.stac import _datetime_range

    names = list(SOURCES) if sources is None else [sources] if isinstance(sources, str) else list(sources)
    unknown = [s for s in names if s not in _SOURCES]
    if unknown:
        raise ValueError(f"unknown sources {unknown}; sources are {', '.join(SOURCES)}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a whole number, at least 1")
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers must be a whole number, at least 1")
    box = check_bbox(bbox) if bbox is not None else None
    when = _datetime_range(datetime) if datetime is not None else None

    _prepare(names)
    started = time.time()
    deadline = started + float(timeout)
    done: queue.Queue = queue.Queue()
    progress = _Progress(names, verbose)

    def run(name):
        t0 = time.time()
        _local.deadline = deadline - 1.0
        _local.partial = []
        _local.workers = workers
        _local.progress = progress.catalog_lists
        try:
            rows, error = _SOURCES[name](query, box, when, limit), None
        except Exception as e:  # one source never sinks the others
            rows, error = [], f"{type(e).__name__}: {' '.join(str(e).split())}"
        done.put((name, rows, error, round(time.time() - t0, 2), list(getattr(_local, "partial", []))))

    for name in names:
        threading.Thread(target=run, args=(name,), daemon=True, name=f"georest-discover-{name}").start()
    results: dict[str, tuple] = {}
    progress.draw()
    while len(results) < len(names) and time.time() < deadline:
        try:
            name, rows, error, seconds, partial = done.get(timeout=max(0.0, min(0.25, deadline - time.time())))
        except queue.Empty:
            progress.draw()
            continue
        results[name] = (rows, error, seconds, partial)
        if progress.bar is not None:
            progress.done(name, seconds, error, sum(1 for r in rows if _score(
                query, r.get("title"), f"{r.get('summary') or ''} {r.get('text') or ''}") > 0))
    progress.close()

    failed, seconds, partial, out = [], {}, [], []
    order = {s: i for i, s in enumerate(SOURCES)}
    for name in names:
        if name not in results:
            failed.append({"source": name, "error": f"timed out after {timeout:g} s"})
            seconds[name] = round(time.time() - started, 2)
            continue
        rows, error, secs, more = results[name]
        seconds[name] = secs
        partial += more
        if error:
            failed.append({"source": name, "error": error})
        kept = []
        for rank, row in enumerate(rows):
            text = f"{row.get('summary') or ''} {row.pop('text', '') or ''}"
            score = _score(query, row.get("title"), text)
            if score > 0:
                if not row.get("summary"):
                    score -= 0.5  # an undescribed row says less than a described one
                score = round(score + _openness(name, row), 3)
                for k in _HIDDEN:
                    row.pop(k, None)  # used for ranking only
                kept.append((-score, rank, {**row, "source": name, "score": score}))
        kept.sort(key=lambda t: t[:2])
        out += [(s, order[name], r, row) for s, r, row in kept[:limit]]
    out.sort(key=lambda t: t[:3])
    df = frame(_interleave([row for *_k, row in out]), COLUMNS)
    df = df.astype(object).where(df.notna(), None)
    if len(df):
        df["score"] = df["score"].astype(float)
    df.attrs.update(failed=failed, seconds=seconds, partial=partial)
    return df
