"""Benchmark the view server's COG and Zarr routes: Query (point), Chart
area (stats), Sankey (transitions) and time-lapse tiles, before and after a
change.

Every measurement runs in a fresh worker process, so GDAL's and Python's
caches start cold, and the two code trees (``--old`` and ``--new``, each a
``src`` directory put first on PYTHONPATH) are run interleaved: old, new,
old, new ... The data is found with georest's own search, never typed in:
the sample data (``georest.sample_data``), Impact Observatory's annual land
cover on the Planetary Computer (``stac.search``) and NOAA's GFS analysis as
Zarr on Source Cooperative (``sourcecoop.search``).

    python benchmarks/bench_local_charts.py --old C:/RCR/georest/src --new src --rounds 5

Each worker drives the real route functions (georest.view._cogroutes.handle)
as the threaded view server calls them; tiles are asked six at a time, as a
browser does over HTTP/1.1. The report gives, per operation and side, the
median, min and max seconds, failures, read counts, and whether the answers
match. Stats asked with the map's pixel size (``scale``) are compared with
the native answer by class percentage, within ``--tolerance`` points.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TILE_THREADS = 6  # a browser's connections per host over HTTP/1.1
PAGE_LOAD_S = 1.0  # between registering the layers and the first request, as a map loads

#: the sample data's area (west of Fort Collins, in the files' extent) and the
#: Planetary Computer search area, from examples/cloud_native_examples.ipynb
LOCAL_AREA = [-105.155, 40.585, -105.035, 40.705]
LULC_AREA = [-105.20, 40.56, -105.06, 40.68]
#: a box over Colorado for the GFS analysis (0.25 degree cells)
GFS_AREA = [-109.0, 37.0, -102.0, 41.0]
GFS_HOURS = ("2025-07-01T00:00", "2025-07-01T23:00")


def mpp(lat, zoom):
    """Ground meters per map pixel at a latitude and zoom (as the map's
    charts compute it)."""
    return 156543.03392 * math.cos(math.radians(lat)) / 2 ** zoom


def polygon(box):
    w, s, e, n = box
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def tiles_for(box, zoom, cols=4, rows=3):
    """The tiles of a cols x rows tile view centered on a box."""
    lon, lat = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    n = 2 ** zoom
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    x0, y0 = int(x - cols / 2), int(y - rows / 2)
    return [(zoom, x0 + i, y0 + j) for j in range(rows) for i in range(cols)
            if 0 <= x0 + i < n and 0 <= y0 + j < n]


# ---------------------------------------------------------------- scenarios

def scenario(name, found):
    """(frames as [(label, source)], viz, area box, point (lon, lat), chart
    zooms, tile zooms) for a scenario."""
    if name == "local_landcover":
        from georest import sample_data
        from georest.cog import open_cog
        coll = open_cog(sample_data.paths()["landcover"])
        return list(coll), {}, LOCAL_AREA, (-105.09, 40.64), (12, 14), (12, 14)
    if name == "local_ndvi":
        from georest import sample_data
        from georest.cog import open_cog
        coll = open_cog(sample_data.paths()["ndvi"])
        return list(coll), {"min": 0, "max": 1}, LOCAL_AREA, (-105.09, 40.64), (12, 14), (12, 14)
    if name == "remote_lulc":
        from georest.cloud import stac, to_collection
        scenes = stac.search("planetary-computer", "io-lulc-annual-v02", bbox=LULC_AREA, newest_first=False)
        return list(to_collection(scenes, by="year")), {}, LULC_AREA, (-105.13, 40.62), (11, 13), (11, 13)
    if name == "remote_gfs":
        from georest.multidim import open_multidim
        air = open_multidim(found["gfs"], "temperature_2m", select={"time": slice(*GFS_HOURS)})
        return list(air), {"min": 5, "max": 40}, GFS_AREA, (-105.0, 39.7), (5, 7), (4, 6)
    raise SystemExit(f"no scenario {name}")


def find(names):
    """Data found by search, once, for the workers (the GFS store's address)."""
    found = {}
    if "remote_gfs" in names:
        from georest.cloud import sourcecoop
        hits = sourcecoop.search("NOAA GFS analysis")
        gfs = hits[hits["format"] == "zarr"].iloc[0]
        store = sourcecoop.files(gfs["id"], "*.zarr/zarr.json").iloc[0]
        found["gfs"] = store["url"].rsplit("/zarr.json", 1)[0]
    return found


def ops_for(name):
    zooms = {"local_landcover": (12, 14), "local_ndvi": (12, 14), "remote_lulc": (11, 13),
             "remote_gfs": (4, 6)}[name]
    chart = {"local_landcover": (12, 14), "local_ndvi": (12, 14), "remote_lulc": (11, 13),
             "remote_gfs": (5, 7)}[name]
    ops = ["point", "stats_native"] + [f"stats_z{z}" for z in chart]
    if name in ("local_landcover", "remote_lulc"):
        ops += ["transitions_native"] + [f"transitions_z{z}" for z in chart]
    for z in zooms:
        ops += [f"tiles_first_z{z}", f"tiles_all_z{z}"]
    return ops


# ---------------------------------------------------------------- the worker

COUNTS: dict = {}


def _count(name):
    COUNTS[name] = COUNTS.get(name, 0) + 1


def instrument():
    """Count file opens, COG reads and tile reads, Zarr store reads and grid
    reads, without changing what they do."""
    import rasterio

    real_open = rasterio.open

    def counted_open(*a, **k):
        _count("rasterio.open")
        return real_open(*a, **k)

    rasterio.open = counted_open
    from georest.cog import _source as cs

    for meth in ("read", "tile_array", "sample_points"):
        real = getattr(cs.COGSource, meth)

        def wrap(real=real, meth=meth):
            def f(self, *a, **k):
                _count(f"COGSource.{meth}")
                return real(self, *a, **k)
            return f

        setattr(cs.COGSource, meth, wrap())
    try:
        import zarr.storage
        real_get = zarr.storage.FsspecStore.get

        async def counted_get(self, *a, **k):
            _count("zarr.get")
            return await real_get(self, *a, **k)

        zarr.storage.FsspecStore.get = counted_get
        real_partial = getattr(zarr.storage.FsspecStore, "get_partial_values", None)
        if real_partial is not None:
            async def counted_partial(self, prototype, key_ranges):
                key_ranges = list(key_ranges)
                COUNTS["zarr.get"] = COUNTS.get("zarr.get", 0) + len(key_ranges)
                return await real_partial(self, prototype, key_ranges)

            zarr.storage.FsspecStore.get_partial_values = counted_partial
    except ImportError:
        pass
    from georest.multidim import _source as ms
    real_cells = ms._Grid.cells

    def counted_cells(self, *a, **k):
        _count("grid.cells")
        return real_cells(self, *a, **k)

    ms._Grid.cells = counted_cells


def run_op(op, frames, viz, box, pt):
    from georest.view import _cogroutes as cr
    ids = [cr.register(src, viz, label=lb) for lb, src in frames]
    time.sleep(PAGE_LOAD_S)  # the browser loads the map before the first click (not timed)
    lat = (box[1] + box[3]) / 2
    geometry = polygon(box)
    t0 = time.perf_counter()
    if op == "point":
        q = f"ids={','.join(ids)}&lon={pt[0]}&lat={pt[1]}"
        status, body, _ct, _h = cr.handle("GET", "/cog/point", q)
        out = json.loads(body) if status == 200 else body.decode()
    elif op.startswith("stats_") or op.startswith("transitions_"):
        kind, which = op.split("_", 1)
        req = {"ids": ids, "geometry": geometry}
        if kind == "stats":
            info = frames[0][1].describe()
            req["stat"] = "histogram" if info.classes else "mean"
        if which != "native":
            req["scale"] = mpp(lat, int(which[1:]))
        status, body, _ct, _h = cr.handle("POST", f"/cog/{kind}", "", json.dumps(req).encode())
        out = json.loads(body) if status == 200 else body.decode()
    elif op.startswith("tiles_"):
        _t, which, z = op.split("_")
        # a 4 x 3 tile view; 2 x 2 for the GFS (each of its 24 frames reads
        # chunks of 1440 hours, so a larger view takes minutes a run before)
        tiles = tiles_for(box, int(z[1:]), *((2, 2) if box == GFS_AREA else (4, 3)))
        use = ids[:1] if which == "first" else ids

        def one(job):
            sid, (tz, tx, ty) = job
            st, png, _c, _hh = cr.handle("GET", f"/cog/{sid}/{tz}/{tx}/{ty}.png", "")
            return st, hashlib.sha256(png).hexdigest()

        jobs = [(sid, t) for sid in use for t in tiles]
        with ThreadPoolExecutor(TILE_THREADS) as pool:
            got = list(pool.map(one, jobs))
        status = 200 if all(s == 200 for s, _ in got) else max(s for s, _ in got)
        out = [h for _, h in got]
    else:
        raise SystemExit(f"no op {op}")
    seconds = time.perf_counter() - t0
    for sid in ids:
        cr.REGISTRY.pop(sid, None)
    return {"seconds": seconds, "status": status, "result": out}


def worker(args):
    import georest
    found = json.loads(args.found or "{}")
    instrument()
    frames, viz, box, pt, _cz, _tz = scenario(args.scenario, found)
    for _lb, src in frames:  # what registering a layer does: describe each frame once
        src.describe()
    COUNTS.clear()
    res = run_op(args.op, frames, viz, box, pt)
    res["counts"] = dict(COUNTS)
    # the same request again in the same process: a map's second click (warm
    # threads, GDAL's block cache, the Zarr chunk cache)
    again = run_op(args.op, frames, viz, box, pt)
    res["warm"] = again["seconds"] if again["status"] == 200 else None
    res["georest"] = os.path.dirname(georest.__file__)
    print("RESULT " + json.dumps(res))


# ---------------------------------------------------------------- the parent

def spawn(src, scenario_name, op, found, timeout):
    env = dict(os.environ)
    env["PYTHONPATH"] = src
    # a copy of the code outside a git checkout reads the sample data beside it, as a checkout does
    env["GEOREST_VIEW_ASSETS"] = "local"
    cmd = [sys.executable, os.path.abspath(__file__), "--worker", "--scenario", scenario_name, "--op", op,
           "--found", json.dumps(found)]
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, cwd=HERE)
    except subprocess.TimeoutExpired:
        return {"seconds": None, "status": "timeout", "result": None, "counts": {}}
    for line in p.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    return {"seconds": None, "status": "crash", "result": p.stderr.strip().splitlines(), "counts": {}}


def class_percent(rows):
    """{(frame position, class value): percent} from stats rows."""
    order = {}
    out = {}
    for r in rows:
        k = order.setdefault(r["id"], len(order))
        out[(k, r["value"])] = r.get("percent") or 0.0
    return out


def transition_percent(rows):
    """{(step, from, to): percent of that step's area}."""
    steps = {}
    for r in rows:
        steps.setdefault((r["from_label"], r["to_label"]), []).append(r)
    out = {}
    for k, (_key, rs) in enumerate(steps.items()):
        total = sum(r["area_m2"] for r in rs) or 1.0
        for r in rs:
            out[(k, r["from_value"], r["to_value"])] = 100.0 * r["area_m2"] / total
    return out


def strip_ids(result):
    """An answer without the per-process ids (and labels kept), for comparing."""
    if not isinstance(result, dict):
        return result
    out = json.loads(json.dumps(result))
    order = {}
    for r in out.get("rows", []):
        for key in ("id", "from_id", "to_id"):
            if key in r:
                r[key] = order.setdefault(r[key], len(order))
    return out


def compare(op, old, new, native_new, tolerance):
    """How the answers agree: "identical", or for a scaled chart the largest
    class percentage difference from the native answer."""
    if old is None or new is None:
        return "n/a"
    if strip_ids(old) == strip_ids(new):
        return "identical"
    if op.startswith(("stats_z", "transitions_z")) and isinstance(new, dict):
        ref = native_new if native_new is not None else old
        if op.startswith("stats_z"):
            if new["rows"] and "percent" not in new["rows"][0]:
                a = {(i, r["band"]): r["mean"] for i, r in enumerate(ref["rows"])}
                b = {(i, r["band"]): r["mean"] for i, r in enumerate(new["rows"])}
                d = max(abs((a.get(k) or 0) - (b.get(k) or 0)) for k in set(a) | set(b))
                return f"mean differs by at most {d:.4g} (scale {new['scale_m']:.1f} m vs {ref['scale_m']:.1f} m)"
            a, b = class_percent(ref["rows"]), class_percent(new["rows"])
        else:
            a, b = transition_percent(ref["rows"]), transition_percent(new["rows"])
        d = max(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b))
        verdict = "within" if d <= tolerance else "OVER"
        return (f"{verdict} {tolerance} pt: largest class difference {d:.3f} pt "
                f"(scale {new['scale_m']:.1f} m vs {ref['scale_m']:.1f} m)")
    return "DIFFERENT"


def summarize(times):
    ok = [t for t in times if t is not None]
    if not ok:
        return "-", "-", "-"
    return f"{statistics.median(ok):.3f}", f"{min(ok):.3f}", f"{max(ok):.3f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--worker", action="store_true")
    ap.add_argument("--scenario")
    ap.add_argument("--op")
    ap.add_argument("--found")
    ap.add_argument("--old", default=None, help="the src directory of the code before the change")
    ap.add_argument("--new", default=None, help="the src directory of the code after the change")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--scenarios", default="local_landcover,local_ndvi,remote_lulc,remote_gfs")
    ap.add_argument("--ops", default=None, help="only these operations (comma separated)")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--tolerance", type=float, default=1.0, help="class percentage points a scaled chart may differ")
    ap.add_argument("--json", default=None, help="also write every measurement here (JSON lines)")
    args = ap.parse_args()
    if args.worker:
        return worker(args)
    sides = [("old", os.path.abspath(args.old)), ("new", os.path.abspath(args.new))]
    names = args.scenarios.split(",")
    found = find(names)
    only = set(args.ops.split(",")) if args.ops else None
    if args.json:  # one line per measurement, written as it is made (a long run can be stopped)
        open(args.json, "w", encoding="utf-8").close()
    for name in names:
        ops = [o for o in ops_for(name) if only is None or o in only]
        runs = {(side, op): [] for side, _ in sides for op in ops}
        for rnd in range(args.rounds):
            for op in ops:
                order = sides if rnd % 2 == 0 else sides[::-1]
                for side, src in order:
                    r = spawn(src, name, op, found, args.timeout)
                    runs[(side, op)].append(r)
                    if args.json:
                        with open(args.json, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps({"scenario": name, "op": op, "side": side, "round": rnd, **r}) + "\n")
                    print(f"  {name} {op} {side} round {rnd}: {r['seconds']} s, status {r['status']}",
                          file=sys.stderr, flush=True)
        print(f"\n### {name}\n")
        print("| operation | side | median s | min s | max s | warm median s | failures | reads (first run) | answers |")
        print("|---|---|---|---|---|---|---|---|---|")
        for op in ops:
            native = next((r["result"] for r in runs[("new", op.replace(op.split("_", 1)[1], "native"))]
                           if r["status"] == 200), None) if op.startswith(("stats_z", "transitions_z")) else None
            old_ok = next((r["result"] for r in runs[("old", op)] if r["status"] == 200), None)
            new_ok = next((r["result"] for r in runs[("new", op)] if r["status"] == 200), None)
            # every run of a side gives the same answer
            stable = {side: len({json.dumps(strip_ids(r["result"]), sort_keys=True)
                                 for r in runs[(side, op)] if r["status"] == 200}) <= 1 for side, _ in sides}
            verdict = compare(op, old_ok, new_ok, native, args.tolerance)
            for side, _ in sides:
                rs = runs[(side, op)]
                med, lo, hi = summarize([r["seconds"] if r["status"] == 200 else None for r in rs])
                warm = summarize([r.get("warm") if r["status"] == 200 else None for r in rs])[0]
                fails = sum(1 for r in rs if r["status"] != 200)
                counts = ", ".join(f"{k} {v}" for k, v in sorted((rs[0].get("counts") or {}).items()))
                note = verdict if side == "new" else ("" if stable[side] else "unstable answers")
                if side == "new" and not stable[side]:
                    note += "; unstable answers"
                print(f"| {op} | {side} | {med} | {lo} | {hi} | {warm} | {fails} | {counts} | {note} |")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
