"""Time georest.discover.search per source, cold and warm, and show what it finds.

Runs each query in a child process, twice: first with an empty cache folder
($GEOREST_CACHE), so the STAC collection lists, STAC Index's list and Source
Cooperative's catalog are fetched ("cold"); then again with what the first
pass left on disk ("warm"). Within the cold pass, the STAC collection lists a
query did not wait for keep being read in the background and are on disk for
the next query, as in real use.

Prints, for each query and pass, the seconds each source took, the total,
the sources that failed and the top rows.

Usage::

    python benchmarks/discover_benchmark.py
    python benchmarks/discover_benchmark.py --queries "treemap" "lidar" --top 5

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

QUERIES = ["treemap", "land cover", "wildfire perimeters", "sea surface temperature", "lidar"]


def one(query: str, top: int, timeout: float) -> dict:
    """Run in the child: one search, timings and the top rows as JSON."""
    from georest import discover
    t0 = time.time()
    df = discover.search(query, timeout=timeout)
    total = round(time.time() - t0, 2)
    cols = ["source", "title", "kind", "catalog", "collection", "id", "score"]
    rows = df[cols].head(top).to_dict("records")
    return {"query": query, "total": total, "seconds": df.attrs["seconds"], "failed": df.attrs["failed"],
            "partial": len(df.attrs["partial"]), "rows": len(df), "top": rows,
            "by_source": df["source"].value_counts().to_dict() if len(df) else {}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--queries", nargs="*", default=QUERIES)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--cache", default=None, help="cache folder (default: a new temporary one)")
    ap.add_argument("--child", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--json", default=None, help="also write the results here")
    args = ap.parse_args()

    if args.child is not None:
        print(json.dumps(one(args.child, args.top, args.timeout), default=str))
        return

    cache = args.cache or tempfile.mkdtemp(prefix="georest-bench-")
    env = dict(os.environ, GEOREST_CACHE=cache)
    results = []
    for phase in ("cold", "warm"):
        for q in args.queries:
            out = subprocess.run([sys.executable, __file__, "--child", q, "--top", str(args.top),
                                  "--timeout", str(args.timeout)],
                                 env=env, capture_output=True, text=True, check=True)
            r = json.loads(out.stdout.strip().splitlines()[-1])
            r["phase"] = phase
            results.append(r)
            secs = ", ".join(f"{k} {v:.1f}" for k, v in r["seconds"].items())
            print(f"\n[{phase}] {q!r}: {r['total']:.1f} s total ({secs}); {r['rows']} rows "
                  f"{r['by_source']}; failed {[f['source'] for f in r['failed']]}; "
                  f"STAC catalogs not yet read {r['partial']}")
            for row in r["top"]:
                print(f"    {row['score']:.2f}  {row['source']:11} {str(row['title'])!r}  [{row['kind']}]  "
                      f"catalog={row['catalog']} collection={row['collection']} id={row['id']}")
            for f in r["failed"]:
                print(f"    failed {f['source']}: {f['error']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1, default=str)


if __name__ == "__main__":
    main()
