"""Walking a static STAC catalog: plain JSON files linked to each other, as
Portolan catalogs and many object-store catalogs are published.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import collections
import ipaddress
import urllib.parse
import warnings

#: documents fetched in one walk, at most
PAGE_BUDGET = 200


def absolute(href, base):
    """``href`` resolved against the document it came from; GDAL ``/vsi``
    paths are kept as they are."""
    if not href or not base or str(href).startswith("/vsi"):
        return href
    return urllib.parse.urljoin(base, str(href))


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


def walk(url, fetch, *, want="collections", page_budget=None, report=None):
    """(document, url) for each Collection (``want="collections"``) or Item
    (``want="items"``) at or under ``url``, breadth first. ``fetch(url)``
    returns parsed JSON. Each document is fetched once, so links that point
    back up are harmless; past ``page_budget`` documents (default
    PAGE_BUDGET) the walk stops with a warning, and ``report["stopped"]``
    (when a dict is given) says so. Only public web links are followed: a
    catalog cannot send georest to local files or internal addresses."""
    budget = PAGE_BUDGET if page_budget is None else page_budget
    queue = collections.deque([url])
    seen = {url}
    fetched = 0
    while queue:
        if fetched >= budget:
            if report is not None:
                report["stopped"] = True
            warnings.warn(f"Stopped walking {url} after {budget} documents; the catalog is larger "
                          "(georest.cloud._static.PAGE_BUDGET sets the limit).", UserWarning, stacklevel=3)
            return
        here = queue.popleft()
        fetched += 1
        try:
            doc = fetch(here)
        except Exception as e:
            if here == url:
                raise  # the catalog itself: nothing to walk
            # one broken or unreachable child does not sink the whole catalog
            warnings.warn(f"Skipped {here} while walking {url}: {e}", UserWarning, stacklevel=3)
            continue
        if not isinstance(doc, dict):
            continue
        kind = doc.get("type")
        if kind == "Feature":
            if want == "items":
                yield doc, here
            continue
        if kind == "Collection" and want == "collections":
            yield doc, here
        rels = ("child", "item") if want == "items" else ("child",)
        for link in doc.get("links") or []:
            if link.get("rel") in rels and link.get("href"):
                nxt = absolute(link["href"], here)
                why = not_public(nxt)
                if why and nxt not in seen:
                    seen.add(nxt)
                    warnings.warn(f"Not following {nxt} from {here}: {why}.", UserWarning, stacklevel=3)
                    continue
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)


def is_static_url(url) -> bool:
    """A URL to a catalog file (``.../catalog.json``, ``collection.json``)
    rather than a STAC API root."""
    return urllib.parse.urlsplit(str(url)).path.lower().endswith(".json")
