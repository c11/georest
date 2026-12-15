"""Try every catalog STAC Index lists through georest, and say which work.

For each catalog in https://stacindex.org/api/catalogs, by its STAC Index
slug (falling back to its URL when georest does not take slugs): list its
collections with ``stac.collections``, then search (an API) or walk (a static
catalog) the first collection that has items for one item. Each catalog gets
a few requests, a short timeout, and at most ``--workers`` run at once.

Writes a table (CSV and Markdown) with: slug, kind, access, collections
found, the search or walk that worked, the failure class and the reason.
Failure classes:

``ok``
    Collections listed, and an item found (or, for a catalog that keeps its
    data as collection files, as Portolan's do, a collection's files).
``no-items``
    Collections listed, but none of the first three gave an item or a file.
``upstream-login``
    The server wants a login (401, 403) or STAC Index marks it private.
``upstream-dead``
    The host does not resolve or refuses, or the URL is gone (404, 410).
``upstream-error``
    The server answered with a 5xx, a timeout, or something that is not STAC.
``georest``
    Anything else: a Python error inside georest. These are bugs to fix.

Usage::

    python scripts/stac_index_sweep.py --out benchmarks/stac_index_sweep
    python scripts/stac_index_sweep.py --only earth-search,usgs-landsat

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import csv
import pathlib
import socket
import time
import traceback
import warnings

from georest.cloud import _http, _static, stac
from georest.cloud._http import CloudError, fetch_json

INDEX_URL = "https://stacindex.org/api/catalogs"
COLUMNS = ["slug", "kind", "access", "collections", "worked", "outcome", "reason", "seconds", "url"]


def classify(exc: BaseException) -> tuple[str, str]:
    """(failure class, reason) for an exception from georest."""
    text = " ".join(str(exc).split())
    status = getattr(exc, "status", None)
    if isinstance(exc, CloudError):
        if status in (401, 403):
            return "upstream-login", text
        if status in (404, 410):
            return "upstream-dead", text
        if status is not None and status >= 500:
            return "upstream-error", text
        if status is None:
            low = text.lower()
            if any(w in low for w in ("getaddrinfo", "name or service", "nodename", "refused",
                                      "no address", "unreachable", "certificate")):
                return "upstream-dead", text
            if "timed out" in low or "timeout" in low:
                return "upstream-error", text
            return "upstream-error", text
        return "upstream-error", text
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "upstream-error", f"timed out: {text}"
    if isinstance(exc, ValueError) and ("Expected JSON" in text or "did not return" in text):
        return "upstream-error", text
    return "georest", f"{type(exc).__name__}: {text}"


def try_catalog(entry: dict) -> dict:
    """One catalog: collections, then one item from the first collection that has one."""
    slug, url = entry.get("slug"), entry.get("url")
    kind = "api" if entry.get("isApi") else "static"
    row = {"slug": slug, "kind": kind, "access": entry.get("access"), "collections": None,
           "worked": "", "outcome": "", "reason": "", "url": url}
    t0 = time.time()
    name = slug
    resolve = getattr(stac, "_resolve", stac._registry.resolve)
    try:
        try:
            resolve(slug)
        except ValueError:
            name = url  # this georest does not take STAC Index slugs: use the URL
        walked = resolve(name).get("kind") == "static"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            cols = stac.collections(name, max_items=200)
            row["collections"] = len(cols)
            if not len(cols):
                row["outcome"], row["reason"] = "no-items", "no collections listed"
                return row
            last = None
            ids = list(cols["id"])[:3]
            for cid in ids:
                try:
                    hits = stac.search(name, cid, max_items=1)
                except Exception as e:  # try the next collection
                    last = e
                    continue
                if len(hits):
                    row["worked"] = f"{'walk' if walked else 'search'} {cid} -> {hits.iloc[0]['id']}"
                    row["outcome"] = "ok"
                    return row
            # Portolan and many static catalogs keep their data as collection
            # assets (a GeoParquet table, a PMTiles file), with no items.
            for cid in ids:
                try:
                    files = stac.assets(name, cid)
                except Exception:
                    continue
                if len(files):
                    row["worked"] = f"assets {cid} -> {len(files)} collection files"
                    row["outcome"] = "ok"
                    return row
            if last is not None:
                row["outcome"], row["reason"] = classify(last)
            else:
                row["outcome"], row["reason"] = "no-items", "the first collections have no items or files"
            return row
    except Exception as e:
        row["outcome"], row["reason"] = classify(e)
        if row["outcome"] == "georest":
            row["reason"] += " | " + " / ".join(
                line.strip() for line in traceback.format_exc().splitlines()[-4:-1])
        return row
    finally:
        if entry.get("isPrivate") and row["outcome"] not in ("ok", ""):
            row["outcome"] = "upstream-login"
            row["reason"] = f"STAC Index marks it {entry.get('access')}; " + row["reason"]
        row["seconds"] = round(time.time() - t0, 1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="benchmarks/stac_index_sweep", help="output path, no extension")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=20, help="seconds per request")
    ap.add_argument("--budget", type=int, default=40, help="documents walked per static catalog")
    ap.add_argument("--only", default="", help="comma-separated slugs")
    args = ap.parse_args()

    _http._TIMEOUT = args.timeout
    _http._RETRIES = 2
    _static.PAGE_BUDGET = args.budget

    listing = fetch_json(INDEX_URL)
    if args.only:
        keep = set(args.only.split(","))
        listing = [c for c in listing if c.get("slug") in keep]
    rows = []
    t0 = time.time()
    pool = cf.ThreadPoolExecutor(max_workers=args.workers)
    futures = {pool.submit(try_catalog, c): c for c in listing}
    for fut in cf.as_completed(futures):
        rows.append(fut.result())
        r = rows[-1]
        print(f"{r['outcome']:15} {r['slug']:40} {r['collections']} {r['worked']}", flush=True)
    pool.shutdown()
    rows.sort(key=lambda r: (r["outcome"] != "ok", r["outcome"], r["slug"] or ""))

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out.with_suffix(".csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    counts = collections.Counter(r["outcome"] for r in rows)
    by_kind = collections.Counter((r["kind"], r["outcome"]) for r in rows)
    lines = [f"# STAC Index sweep, {time.strftime('%Y-%m-%d')}", "",
             f"{len(rows)} catalogs in {round(time.time() - t0)} s.", "",
             "| outcome | catalogs | api | static |", "|---|---|---|---|"]
    for k, n in sorted(counts.items()):
        lines.append(f"| {k} | {n} | {by_kind[('api', k)]} | {by_kind[('static', k)]} |")
    lines += ["", "| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for r in rows:
        cells = [str(r.get(c) if r.get(c) is not None else "").replace("|", "/").replace("\n", " ") for c in COLUMNS]
        lines.append("| " + " | ".join(cells) + " |")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print()
    print("\n".join(lines[:4 + len(counts) + 2]))


if __name__ == "__main__":
    main()
