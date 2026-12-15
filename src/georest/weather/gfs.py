"""NOAA's GFS (Global Forecast System) as one Cloud Optimized GeoTIFF per hour.

GFS is NOAA's global model: 0.25 degrees (about 28 km), runs at 00, 06, 12
and 18 UTC, hourly out to 5 days and every 3 hours out to 16. NOAA
publishes it as GRIB2 in the public bucket ``gs://global-forecast-system``
(from 2021-01-01; GFS has no STAC catalog), with a ``.idx`` byte index per
file, so :func:`getGFS` downloads only the fields asked for, as
:func:`georest.weather.hrrr.getHRRR` does for HRRR, and writes them on GFS's
own grid, cropped to the region.

Which file serves each hour: a past hour comes from the run at or before
it (an analysis at 00/06/12/18, otherwise that run's 1 to 5 hour
forecast); hours ahead come from the newest published run.

GFS against HRRR, for the things that differ:

* **The grid is the model's.** Files keep GFS's 0.25 degree cells on
  WGS84 latitude and longitude (written in -180 to 180, though NOAA's
  grid runs 0 to 360). Nothing is resampled: a GFS cell is a GFS cell.
* **Winds are earth-relative already.** No rotation, unlike HRRR's.
* **``surface_height``** is the model's own terrain, the height its 2 m
  temperature belongs to: the reference a terrain downscaler measures from.
* **No precipitation.** GFS accumulates it over 0-to-6-hour buckets and
  has none at analysis time; one-hour amounts are not offered here.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import concurrent.futures
import datetime
import hashlib
import os
import tempfile
import time
import urllib.error
import urllib.request

from . import hrrr

SOURCE_URL = "https://storage.googleapis.com/global-forecast-system"
#: The first run in the bucket.
ARCHIVE_START = datetime.datetime(2021, 1, 1, 0)
#: GFS v16: files moved into an ``atmos/`` folder from this run on.
ATMOS_FROM = datetime.datetime(2021, 3, 22, 12)
#: Bump to make every cached GFS file stale.
CACHE_VERSION = "v1"
RUN_HOURS = (0, 6, 12, 18)
#: Hourly out to here, then every 3 hours.
HOURLY_HORIZON = 120
HORIZON = 384
RES = 0.25

VARIABLES = {
    "temperature_2m": {"grib": ("TMP", "2 m above ground"), "units": "C", "offset": -273.15,
                       "label": "2 m temperature"},
    "dewpoint_2m": {"grib": ("DPT", "2 m above ground"), "units": "C", "offset": -273.15, "label": "2 m dewpoint"},
    "relative_humidity_2m": {"grib": ("RH", "2 m above ground"), "units": "%", "label": "2 m relative humidity"},
    "u": {"grib": ("UGRD", "10 m above ground"), "units": "m/s", "label": "10 m wind, eastward"},
    "v": {"grib": ("VGRD", "10 m above ground"), "units": "m/s", "label": "10 m wind, northward"},
    "wind_gust": {"grib": ("GUST", "surface"), "units": "m/s", "label": "Surface wind gust"},
    "surface_height": {"grib": ("HGT", "surface"), "units": "m", "label": "Model terrain height"},
}
"""What :func:`getGFS` can return. ``"wind"`` is shorthand for ``u`` and ``v``."""

DEFAULT_VARIABLES = ("temperature_2m", "relative_humidity_2m", "wind", "wind_gust")

# fetched through this name so tests can stand in for NOAA
_get = hrrr._get


def grib_url(run, fhour):
    folder = "atmos/" if run >= ATMOS_FROM else ""
    return f"{SOURCE_URL}/gfs.{run:%Y%m%d}/{run:%H}/{folder}gfs.t{run:%H}z.pgrb2.0p25.f{fhour:03d}"


def published(run, fhour):
    """True when NOAA has published this run's forecast hour."""
    try:
        urllib.request.urlopen(urllib.request.Request(grib_url(run, fhour) + ".idx", method="HEAD"), timeout=30)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def latest_run(now, search_runs=4):
    """The newest run whose analysis is published, at or before ``now``."""
    run = now.replace(hour=now.hour - now.hour % 6, minute=0, second=0, microsecond=0)
    for _ in range(search_runs + 1):
        if published(run, 0):
            return run
        run -= datetime.timedelta(hours=6)
    raise RuntimeError(f"No GFS run published in the {6 * search_runs} hours before {now:%Y-%m-%d %H:%M} UTC.")


def plan(hours, latest):
    """For each valid hour, the run and forecast hour that serve it: dicts
    with ``valid``, ``run``, ``fhour`` and ``source`` (``"analysis"`` at a
    run's own hour, otherwise ``"forecast"``)."""
    out = []
    for t in hours:
        if t < ARCHIVE_START:
            raise ValueError(f"GFS's archive on Google Cloud starts {ARCHIVE_START:%Y-%m-%d}; "
                             f"{t:%Y-%m-%d %H}z is earlier.")
        run = t.replace(hour=t.hour - t.hour % 6) if t <= latest else latest
        run = min(run, latest)
        fhour = int((t - run).total_seconds() // 3600)
        if fhour > HORIZON:
            raise ValueError(f"GFS reaches 384 hours (16 days); {t:%Y-%m-%d %H}z is {fhour} hours past the "
                             f"newest run ({latest:%Y-%m-%d %H}z).")
        if fhour > HOURLY_HORIZON and fhour % 3:
            raise ValueError(f"Past 120 hours GFS is every 3 hours; {t:%Y-%m-%d %H}z is f{fhour:03d}. Take "
                             f"every third hour (hourStep=3) from a 3-hourly start, or end the window by "
                             f"{latest + datetime.timedelta(hours=HOURLY_HORIZON):%Y-%m-%d %H}z.")
        out.append({"valid": t, "run": run, "fhour": fhour, "source": "analysis" if fhour == 0 else "forecast"})
    return out


def _expand(variables):
    if variables is None:
        variables = DEFAULT_VARIABLES
    if isinstance(variables, str):
        variables = [variables]
    bands = []
    for name in variables:
        if name == "precipitation":
            raise ValueError("GFS precipitation is not offered: GFS accumulates it over 0-to-6-hour buckets and "
                             "has none at analysis time. Use HRRR (getHRRR) for hourly precipitation.")
        for b in (("u", "v") if name == "wind" else (name,)):
            if b not in VARIABLES:
                raise ValueError(f"Unknown GFS variable {name!r}. Choose from 'wind' or "
                                 f"{', '.join(repr(k) for k in VARIABLES)}.")
            if b not in bands:
                bands.append(b)
    return bands


def file_name(step, bands, bbox):
    """The file one planned hour is written to, relative to ``out``."""
    band_sig = hashlib.sha1(",".join(bands).encode()).hexdigest()[:8]
    bbox_sig = hashlib.sha1(",".join(f"{x:.4f}" for x in bbox).encode()).hexdigest()[:8]
    return f"gfs/{CACHE_VERSION}/{step['run']:%Y%m%d%H}_f{step['fhour']:03d}_{band_sig}_{bbox_sig}.tif"


def _window(src, bbox, pad=2):
    """(col0, row0, col1, row1) of ``src`` covering ``bbox`` plus ``pad``
    cells, and the longitude shift (0 or 360) between the two: NOAA's grid
    runs 0 to 360."""
    import math
    t = src.transform
    west, east = bbox[0], bbox[2]
    shift = 360.0 if src.bounds.right > 180 and west < 0 else 0.0
    col0 = math.floor((west + shift - t.c) / t.a) - pad
    col1 = math.ceil((east + shift - t.c) / t.a) + pad
    row0 = math.floor((bbox[3] - t.f) / t.e) - pad
    row1 = math.ceil((bbox[1] - t.f) / t.e) + pad
    col0, row0 = max(col0, 0), max(row0, 0)
    col1, row1 = min(col1, src.width), min(row1, src.height)
    if col1 <= col0 or row1 <= row0:
        raise ValueError(f"Region {bbox} is outside the GFS grid read.")
    return (col0, row0, col1, row1), shift


def _messages(step, bands, idx_cache):
    url = grib_url(step["run"], step["fhour"])
    if url not in idx_cache:
        try:
            idx_cache[url] = hrrr.parse_idx(_get(url + ".idx").decode())
        except FileNotFoundError:
            raise FileNotFoundError(f"GFS {step['run']:%Y-%m-%d %H}z f{step['fhour']:03d} is not in NOAA's bucket "
                                    f"({url}); the 2021 archive has gaps.") from None
    rows = []
    for b in bands:
        var, level = VARIABLES[b]["grib"]
        row = hrrr.find_field(idx_cache[url], var, level)
        if row is None:
            raise ValueError(f"{step['run']:%Y-%m-%d %H}z f{step['fhour']:03d} has no {var} at {level}, "
                             f"needed for {b!r}.")
        rows.append((b, row))
    return url, rows


def _prepare_hour(step, bands, bbox, store, name, idx_cache, status):
    """Fetch, decode and crop one hour; write the COG to ``store``. Returns
    (bytes fetched, bytes written)."""
    import numpy as np
    import rasterio
    from rasterio.transform import Affine
    from rasterio.windows import Window

    status.enter("fetching")
    try:
        url, rows = _messages(step, bands, idx_cache)
        payload = [(b, _get(url, (row["start"], row["end"]))) for b, row in rows]
    finally:
        status.leave("fetching")
    fetched = sum(len(d) for _, d in payload)
    with tempfile.TemporaryDirectory() as tmp:
        status.enter("decoding")
        try:
            path = os.path.join(tmp, "hour.grib2")
            with open(path, "wb") as f:
                f.write(b"".join(d for _, d in payload))
            # longitudes as NOAA wrote them (0 to 360), whatever the grid's extent: _window shifts them
            with rasterio.Env(GRIB_NORMALIZE_UNITS="NO", GRIB_ADJUST_LONGITUDE_RANGE="NO"),                     rasterio.open(path) as src:
                (col0, row0, col1, row1), shift = _window(src, bbox)
                win = Window(col0, row0, col1 - col0, row1 - row0)
                arr = src.read(window=win).astype("float32")
                tr = src.window_transform(win)
            tr = Affine(tr.a, tr.b, tr.c - shift, tr.d, tr.e, tr.f)
            for i, b in enumerate(bands):
                spec = VARIABLES[b]
                arr[i] = arr[i] * spec.get("scale", 1.0) + spec.get("offset", 0.0)
            out = os.path.join(tmp, "hour.tif")
            profile = {"driver": "COG", "width": arr.shape[2], "height": arr.shape[1], "count": len(bands),
                       "dtype": "float32", "crs": "EPSG:4326", "transform": tr, "nodata": float("nan"),
                       "compress": "DEFLATE", "zlevel": 1, "predictor": 3}
            with rasterio.open(out, "w", **profile) as dst:
                dst.write(np.asarray(arr, "float32"))
                dst.descriptions = tuple(bands)
            written = os.path.getsize(out)
        finally:
            status.leave("decoding")
        status.enter("writing")
        try:
            store.put(out, name)
        finally:
            status.leave("writing")
    return fetched, written


def getGFS(region, start, end, variables=None, out=None, hourStep=1, now=None, max_hours=72, workers=8,
           verbose=True) -> hrrr.HRRRFiles:
    """GFS weather for a region and time window, one COG per hour on GFS's
    0.25 degree grid.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Anywhere not crossing 180.
        start, end: The window, ``[start, end)``, as for ``getHRRR``.
        variables: :data:`VARIABLES` keys, ``"wind"`` (``u`` and ``v``), or
            a list. Defaults to temperature, relative humidity, wind and
            gusts. ``"surface_height"`` is the model's terrain.
        out: A local folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) (default
            ``$GEOREST_CACHE/hrrr``; files go under ``gfs/``).
        hourStep: Take every Nth hour (6 gives only analyses, for past
            windows starting at 00, 06, 12 or 18).
        now: Override the clock (UTC).
        max_hours: Refuse windows with more hours than this.
        workers: Hours prepared in parallel.
        verbose: Print the plan and progress.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles`: ``{valid time: file}``
        with a ``table`` of each hour's run, lead and source.

    Example::

        from georest.weather.gfs import getGFS

        gfs = getGFS([-105.40, 39.88, -105.08, 40.06], "2021-12-30T12:00", "2021-12-31T00:00", "wind",
                     hourStep=6)
    """
    import pandas as pd

    t_start = time.time()
    bands = _expand(variables)
    bbox = hrrr.bounds_of(region)
    if bbox[0] > bbox[2]:
        raise ValueError("A region crossing 180 degrees is not supported; split it in two.")
    hours = hrrr.valid_hours(start, end, hourStep)
    if len(hours) > max_hours:
        raise ValueError(f"{len(hours)} hours requested; max_hours is {max_hours}. To fetch them all, pass "
                         f"max_hours={len(hours)}; or take every few hours with hourStep (hourStep=6 fetches "
                         f"{len(hours[::6])}, the analyses when the window starts at a run hour).")
    store = hrrr.Store(hrrr.default_out() if out is None else out)
    clock = hrrr._to_utc(datetime.datetime.now(datetime.timezone.utc) if now is None else now)
    latest = latest_run(clock)
    steps = plan(hours, latest)
    for s in steps:
        s["name"] = file_name(s, bands, bbox)
        s["note"] = f"{s['valid']:%m-%d %H}Z ({s['run']:%H}z f{s['fhour']:03d})"
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        cached = list(ex.map(lambda s: store.exists(s["name"]), steps))
    todo = [s for s, hit in zip(steps, cached) if not hit]
    if verbose:
        n_an = sum(s["source"] == "analysis" for s in steps)
        print(f"GFS: {len(steps)} hour(s), {hours[0]:%Y-%m-%d %H:%M} to {hours[-1]:%Y-%m-%d %H:%M} UTC; "
              f"{n_an} analyses, {len(steps) - n_an} forecast hours; newest run {latest:%Y-%m-%d %H}z")
        print(f"  bands    {', '.join(bands)}")
        print(f"  cache    {len(steps) - len(todo)} of {len(steps)} hour(s) already written; {len(todo)} to fetch")
    bar = hrrr._status_bar(len(todo), "GFS") if verbose and todo else None
    status = hrrr._Status(bar)
    idx_cache: dict = {}

    def work(s):
        fetched, written = _prepare_hour(s, bands, bbox, store, s["name"], idx_cache, status)
        status.done(f"{s['note']}, {written / 1e3:.0f} KB", fetched, written)

    try:
        if todo:
            with concurrent.futures.ThreadPoolExecutor(workers) as ex:
                for f in concurrent.futures.as_completed([ex.submit(work, s) for s in todo]):
                    f.result()
    finally:
        if bar is not None:
            bar.close()

    files = hrrr.HRRRFiles()
    rows = []
    for s in steps:
        label = f"{s['valid']:%Y-%m-%dT%H:%M}Z"
        files[label] = store.path(s["name"])
        rows.append({"label": label, "valid_time": s["valid"], "run_time": s["run"], "lead_hours": s["fhour"],
                     "source": s["source"], "file": files[label], "name": s["name"]})
    files.table = pd.DataFrame(rows, columns=["label", "valid_time", "run_time", "lead_hours", "source", "file",
                                              "name"])
    files.units = {b: VARIABLES[b]["units"] for b in bands}
    files.bands = list(bands)
    if verbose:
        print(f"Done in {time.time() - t_start:.1f} s: fetched {status.fetched / 1e6:.1f} MB of GRIB2, "
              f"wrote {status.written / 1e6:.2f} MB.")
    return files
