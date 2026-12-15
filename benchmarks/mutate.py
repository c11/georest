"""Mutation check: take a fix away, run the tests that should catch it, put
the fix back. Each mutation is (file, text in the fix, text without it); every
occurrence of the text is replaced.

    python benchmarks/mutate.py <name> -- <pytest args>

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MUTATIONS = {
    # the frames of a point or stats request read one after another again
    "frames-serial": ("src/georest/view/_cogroutes.py",
                      "return batched(sources, one, many, FRAME_WORKERS, executor=_frame_pool())",
                      "return batched(sources, one, many, 1)"),
    # a new pool of threads for every request again
    "frames-fresh-threads": ("src/georest/view/_cogroutes.py", "FRAME_WORKERS, executor=_frame_pool())",
                             "FRAME_WORKERS)"),
    # the frame threads start on the first request, not when a layer is registered
    "frames-cold-start": ("src/georest/view/_cogroutes.py", "_frame_pool()  # its threads get ready while the map loads",
                          "pass"),
    # local frames handed to the threads too
    "frames-local-threaded": ("src/georest/view/_cogroutes.py",
                              "if not any(getattr(s, \"reads_remote\", True) for s in sources):", "if False:"),
    # stats ignore the chart's pixel size again
    "stats-no-scale": ("src/georest/view/_cogroutes.py", "e.source.reduce(body[\"geometry\"], stat, scale=scale)",
                       "e.source.reduce(body[\"geometry\"], stat)"),
    # transitions ignore the chart's pixel size again
    "transitions-no-scale": ("src/georest/view/_cogroutes.py", "scale=_scale(body), band=", "band="),
    # a bad scale is taken as is
    "scale-unchecked": ("src/georest/view/_cogroutes.py", "if not math.isfinite(v) or v <= 0:", "if False:"),
    # every pair reads its second period again
    "transitions-reread": ("src/georest/sources/_base.py", "if w2 is not None and sb.grid_reads_match and",
                           "if False and"),
    # class pixels are sorted again rather than counted in a table
    "classes-sorted": ("src/georest/sources/_base.py", "if size <= _MAX_CODES and all(", "if False and all("),
    # Zarr steps are read one at a time again
    "steps-one-at-a-time": ("src/georest/multidim/_source.py", "if len(steps) == 1 or len(vary) != 1:", "if True:"),
    # the routes no longer group a store's steps
    "steps-route-unbatched": ("src/georest/sources/_base.py", "key = key_of() if key_of is not None else None",
                              "key = None"),
    # every step in one read, however large
    "steps-no-cell-budget": ("src/georest/multidim/_source.py",
                             "per = max(1, STEPS_READ_CELLS // max(1, len(rows) * len(cols) * len(variables)))",
                             "per = len(sources)"),
    # tiles go back through Reader.tile and its per-tile bounds check
    "tiles-recheck": ("src/georest/cog/_source.py", "bbox = r.tms.xy_bounds(int(x), int(y), int(z))",
                      "r.tile_exists(int(x), int(y), int(z)); bbox = r.tms.xy_bounds(int(x), int(y), int(z))"),
    # a remote Zarr store's chunks are fetched again for every frame and tile
    "zarr-no-cache": ("src/georest/multidim/__init__.py", "ZARR_CACHE_BYTES = 512 * 1024 * 1024",
                      "ZARR_CACHE_BYTES = 0"),
    # chunks inside shards (read by byte range) skip the cache again
    "zarr-ranges-uncached": ("src/georest/multidim/_open.py",
                             "async def get_ranges(self, key, byte_ranges, *, prototype, **options):",
                             "async def _get_ranges_unused(self, key, byte_ranges, *, prototype, **options):"),
    # a chunk being fetched for one tile is fetched again for another
    "zarr-no-wait": ("src/georest/multidim/_open.py", "if fut is not None and fut.get_loop() is loop:",
                     "if False:"),
    # a period is reused even when its own grid differs
    "transitions-any-grid": ("src/georest/sources/_base.py", "and grid(w2) == grid(w1):", ":"),
}


def main():
    name = sys.argv[1]
    rest = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    path, fixed, broken = MUTATIONS[name]
    full = os.path.join(ROOT, path)
    with open(full, encoding="utf-8", newline="") as fh:
        original = fh.read()
    if original.count(fixed) < 1:
        raise SystemExit(f"{name}: the fix's text is not in {path}")
    try:
        with open(full, "w", encoding="utf-8", newline="") as fh:
            fh.write(original.replace(fixed, broken))
        code = subprocess.call([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", *rest],
                               cwd=ROOT)
    finally:
        with open(full, "w", encoding="utf-8", newline="") as fh:
            fh.write(original)
    print(f"MUTATION {name}: {'caught' if code != 0 else 'NOT CAUGHT'}")
    sys.exit(0 if code != 0 else 1)


if __name__ == "__main__":
    main()
