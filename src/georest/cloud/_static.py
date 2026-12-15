"""Walking a static STAC catalog: plain JSON files linked to each other, as
Portolan catalogs and many object-store catalogs are published.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import heapq
import ipaddress
import urllib.parse
import warnings

#: documents fetched in one walk, at most
PAGE_BUDGET = 200


#: characters left as they are when a link is encoded (a link already
#: percent-encoded is not encoded twice)
_URL_SAFE = ":/?#[]@!$&'()*+,;=%~"


def absolute(href, base):
    """``href`` resolved against the document it came from, with spaces and
    other characters a URL cannot hold percent-encoded (JRC LUCAS links
    ``./AT (NUTS 0 region)/collection.json``); GDAL ``/vsi`` paths are kept
    as they are."""
    if not href or not base or str(href).startswith("/vsi"):
        return href
    joined = urllib.parse.urljoin(base, str(href))
    if urllib.parse.urlsplit(joined).scheme in ("http", "https"):
        return urllib.parse.quote(joined, safe=_URL_SAFE)
    return joined


def not_public(url):
    """Why a link is not one georest follows or opens from a catalog (not an
    http(s) link, or a local, private or internal address), or None.
    Host names are not resolved here: only the name and a literal address
    are checked."""
    parts = urllib.parse.urlsplit(str(url))
    if parts.scheme not in ("http", "https"):
        return f"it is not a web link ({parts.scheme or 'a local path'})"
    host = (parts.hostname or "").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return "it names this machine or a local network"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        return "it is a private or internal address"
    return None


def self_url(doc, fallback):
    for link in doc.get("links") or []:
        if link.get("rel") == "self" and link.get("href"):
            return absolute(link["href"], fallback)
    return fallback


def kind_of(doc) -> str | None:
    """"Feature", "Collection", "Catalog" or "FeatureCollection" for a STAC
    document. Before STAC 1.0 catalogs and collections had no ``type``: a
    collection is told by its ``extent`` and ``license``, an item by its
    ``geometry`` and ``properties``."""
    if not isinstance(doc, dict):
        return None
    kind = doc.get("type")
    if kind in ("Feature", "Collection", "Catalog", "FeatureCollection"):
        return kind
    if "features" in doc and isinstance(doc.get("features"), list):
        return "FeatureCollection"
    if "properties" in doc and "geometry" in doc:
        return "Feature"
    if "extent" in doc and "license" in doc:
        return "Collection"
    if "links" in doc and ("stac_version" in doc or "id" in doc):
        return "Catalog"
    return None


def walk(url, fetch, *, want="collections", page_budget=None, report=None, quiet=False):
    """(document, url) for each Collection (``want="collections"``) or Item
    (``want="items"``) at or under ``url``, a document's items before its
    child catalogs. ``fetch(url)`` returns parsed
    JSON. Each document is fetched once, so links that point back up are
    harmless; past ``page_budget`` documents (default PAGE_BUDGET) the walk
    stops with a warning, and ``report["stopped"]`` (when a dict is given)
    says so. ``quiet`` leaves out the warnings (a stop, a skipped child, a link not followed),
    for a caller that walks in a thread: ``warnings.catch_warnings`` there
    is undone by any other thread's. Only public web links are followed: a catalog cannot send
    georest to local files or internal addresses.

    What it copes with, found walking the catalogs STAC Index lists:

    * STAC before 1.0, with no ``type`` (see :func:`kind_of`).
    * A Catalog that holds items and is under no Collection (USGS 3DEP's
      lidar catalog is one Catalog with 2,285 item links): with
      ``want="collections"`` it is yielded as a collection, so it can be
      searched like one.
    * ``rel="items"`` links to pages of a FeatureCollection, with ``next``
      links (a STAC API collection, an OGC API Records collection): each
      feature is an item.

    Links are followed in order of their place among their siblings plus
    their depth, so the walk goes down and across at once. A wide catalog (Earth Engine's has 135 provider catalogs) still reaches
    collections within a budget, where breadth first only listed the
    providers; and one deep branch (MSC GeoMet's first child is a tree of
    dates) cannot spend the whole budget, as depth first did."""
    budget = PAGE_BUDGET if page_budget is None else page_budget
    heap = [(0, 0, url, 0, False)]  # (place among siblings + depth, order seen, url, depth, under a collection)
    pushed = 1
    seen = {url}
    fetched = 0
    while heap:
        if fetched >= budget:
            if report is not None:
                report["stopped"] = True
            if not quiet:
                warnings.warn(f"Stopped walking {url} after {budget} documents; the catalog is larger "
                              "(georest.cloud._static.PAGE_BUDGET sets the limit).", UserWarning, stacklevel=3)
            return
        _key, _n, here, depth, inside = heapq.heappop(heap)
        fetched += 1
        try:
            doc = fetch(here)
        except Exception as e:
            if here == url:
                raise  # the catalog itself: nothing to walk
            # one broken or unreachable child does not sink the whole catalog
            if not quiet:
                warnings.warn(f"Skipped {here} while walking {url}: {e}", UserWarning, stacklevel=3)
            continue
        kind = kind_of(doc)
        if kind is None:
            continue
        links = [link for link in doc.get("links") or [] if isinstance(link, dict) and link.get("href")]
        if kind == "Feature":
            if want == "items":
                yield doc, here
            continue
        if kind == "FeatureCollection":
            if want == "items":
                for feature in doc.get("features") or []:
                    if kind_of(feature) == "Feature":
                        yield feature, here
            rels = ("next",)
        elif want == "items":
            rels = ("item", "items", "child")
        else:
            rels = ("child",)
            if kind == "Collection" or (not inside and any(link.get("rel") in ("item", "items") for link in links)):
                yield doc, here
        under = inside or kind == "Collection"
        follow = []
        for rel in rels:  # items before children
            for link in links:
                if link.get("rel") != rel:
                    continue
                nxt = absolute(link["href"], here)
                if nxt in seen:
                    continue
                seen.add(nxt)
                why = not_public(nxt)
                if why:
                    if not quiet:
                        warnings.warn(f"Not following {nxt} from {here}: {why}.", UserWarning, stacklevel=3)
                    continue
                follow.append((nxt, under))
        for place, (nxt, flag) in enumerate(follow):
            heapq.heappush(heap, (place + depth + 1, pushed, nxt, depth + 1, flag))
            pushed += 1


def is_static_url(url) -> bool:
    """A URL to a catalog file (``.../catalog.json``, ``collection.json``)
    rather than a STAC API root."""
    return urllib.parse.urlsplit(str(url)).path.lower().endswith(".json")
