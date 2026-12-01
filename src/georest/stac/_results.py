"""Search results: plain dicts, as georest's portal search returns.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import urllib.parse

from ._assets import opens_as

COLUMNS = ["kind", "catalog", "collection", "id", "title", "datetime", "interval", "bbox", "license", "keywords",
           "description", "url", "assets"]


class Results(list):
    """A list of result dicts, with ``failed`` (catalogs that did not answer,
    and why) and ``to_frame()``."""

    def __init__(self, rows=(), failed=None):
        super().__init__(rows)
        self.failed = list(failed or [])

    def to_frame(self):
        """A DataFrame, one row per result; ``attrs["failed"]`` as ``failed``."""
        import pandas as pd
        df = pd.DataFrame([{k: r.get(k) for k in COLUMNS} for r in self], columns=COLUMNS)
        df.attrs["failed"] = list(self.failed)
        return df

    def __repr__(self):
        note = f", {len(self.failed)} catalog(s) failed" if self.failed else ""
        return f"<Results: {len(self)} {'result' if len(self) == 1 else 'results'}{note}>"


def absolute(href, base) -> str:
    """``href`` resolved against the document it came from."""
    if not href:
        return href
    return urllib.parse.urljoin(base, str(href)) if base else str(href)


def self_url(doc, fallback) -> str:
    for link in doc.get("links") or []:
        if link.get("rel") == "self" and link.get("href"):
            return absolute(link["href"], fallback)
    return fallback


def _assets(doc, base) -> dict:
    out = {}
    for key, a in (doc.get("assets") or {}).items():
        a = dict(a)
        a["href"] = absolute(a.get("href"), base)
        out[key] = {"href": a["href"], "type": a.get("type"), "roles": list(a.get("roles") or []),
                    "title": a.get("title"), "opens_as": opens_as(a), "_raw": a}
    return out


def _bbox(doc):
    b = doc.get("bbox")
    if b is None:
        sp = (doc.get("extent") or {}).get("spatial") or {}
        boxes = sp.get("bbox") or []
        b = boxes[0] if boxes else None
    if b is None:
        return None
    return [float(v) for v in (b[:2] + b[3:5] if len(b) == 6 else b)]


def _interval(doc):
    t = ((doc.get("extent") or {}).get("temporal") or {}).get("interval") or []
    return list(t[0]) if t else None


def row_from_item(item, catalog, url) -> dict:
    p = item.get("properties") or {}
    base = self_url(item, url)
    return {"kind": "item", "catalog": catalog, "collection": item.get("collection"), "id": item.get("id"),
            "title": p.get("title") or item.get("id"), "description": p.get("description"),
            "datetime": p.get("datetime") or p.get("start_datetime"), "interval": None,
            "bbox": _bbox(item), "license": p.get("license"), "keywords": p.get("keywords") or [],
            "cloud_cover": p.get("eo:cloud_cover"), "url": base, "assets": _assets(item, base), "_raw": item}


def row_from_collection(coll, catalog, url) -> dict:
    base = self_url(coll, url)
    return {"kind": "collection", "catalog": catalog, "collection": coll.get("id"), "id": coll.get("id"),
            "title": coll.get("title") or coll.get("id"), "description": coll.get("description"),
            "datetime": None, "interval": _interval(coll), "bbox": _bbox(coll), "license": coll.get("license"),
            "keywords": coll.get("keywords") or [], "url": base, "assets": _assets(coll, base), "_raw": coll}


def row_from_catalog(cat, catalog, url) -> dict:
    base = self_url(cat, url)
    return {"kind": "catalog", "catalog": catalog, "collection": None, "id": cat.get("id"),
            "title": cat.get("title") or cat.get("id"), "description": cat.get("description") or cat.get("summary"),
            "datetime": None, "interval": None, "bbox": None, "license": cat.get("license"),
            "keywords": cat.get("keywords") or [], "url": base, "assets": {}, "_raw": cat}
