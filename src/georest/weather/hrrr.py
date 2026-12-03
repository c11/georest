"""HRRR (High-Resolution Rapid Refresh) weather as Cloud Optimized GeoTIFFs.

HRRR is NOAA's 3 km, hourly-updating model for the lower 48 states,
published as GRIB2 in the public bucket ``gs://high-resolution-rapid-refresh``
(2014-07-30 to now). :func:`getHRRR` turns it into something any GIS reads:
for a region and a time window it

1. works out which HRRR runs and forecast hours cover the window,
2. downloads only the fields asked for, using each file's ``.idx`` byte
   index (about 1.5 MB per field per hour instead of a 160 MB file),
3. crops them to the region, converts units, rotates the wind to true
   north, resamples them onto a WGS84 grid (see Pitfalls) and writes one
   small Cloud Optimized GeoTIFF per hour, to a local folder or a
   ``gs://`` prefix, and
4. returns the files as ``{valid time: file}``, with a table of each
   hour's run, lead and source. That goes straight to
   ``Map.addWindTimeLapse`` / ``Map.addTimeLapse`` and to
   ``georest.cog.point_values`` / ``zonal_stats``.

Files are named by run, forecast hour, variables and region, so asking
again costs nothing. geeViz's ``getHRRR`` writes the same files, with the
same names, then reads them in Earth Engine.

Values follow geeViz.weather's conventions, so an HRRR hour compares with a
GFS or ECMWF one: the label is the **valid** time, not the run time; bands
are named for the variable (:data:`VARIABLES` keys; ``"wind"`` gives ``u``
and ``v``); values are in canonical units (``units`` on the result).

Which data each hour comes from
===============================

For every hour in ``[start, end)``:

* **Hours that have passed** use the run that started at that hour, at
  forecast hour 0: HRRR's own analysis, the best estimate of what
  happened. Precipitation has no hour-0 value, so it comes from the
  previous run's first forecast hour (the hour ending at that time).
* **Hours still ahead** come from ONE run, the newest that reaches the
  end of the window. Most runs reach 18 hours; the 00, 06, 12 and 18 UTC
  runs reach 48. Hours before that run's start come from analyses.
* A window that ends beyond 48 hours from the newest long run raises,
  saying where coverage ends.

Pitfalls
========

**HRRR's u and v are relative to its grid, not to north.** The GRIB2
component flag says so and GDAL does not correct for it. On HRRR's
Lambert grid the error grows with distance from 97.5 W: about 5 degrees at
Denver and 15 at Seattle. :func:`rotate_to_earth` turns them to
east/north.

**HRRR's grid is on a sphere.** HRRR is a Lambert conformal grid on a
6371229 m sphere. NOAA and GDAL treat the sphere's latitudes as WGS84
latitudes; software that converts them through the Earth's center (Earth
Engine does) puts a native file about 0.19 degrees (21 km) too far north at
40 N. Each hour is therefore resampled onto :data:`OUTPUT_CRS` (the same
Lambert parameters on WGS84, 3 km) with NOAA's convention before it is
written (:func:`to_output_grid`).

**GRIB units are read raw.** GDAL's GRIB driver converts kelvin to Celsius
unless told not to; the table's offsets assume raw values.

Requires the ``cog`` extra (``rasterio``, with GDAL's GRIB driver, which its
wheels include). Writing to ``gs://`` needs ``google-cloud-storage``.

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
import pathlib
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request

SOURCE_URL = "https://storage.googleapis.com/high-resolution-rapid-refresh"
ARCHIVE_START = datetime.datetime(2014, 7, 30, 18)
#: Part of every file name. v2: files on a WGS84 grid (OUTPUT_CRS); v1 files,
#: on HRRR's sphere grid, sit about 0.19 degrees too far north in Earth
#: Engine and are never reused.
CACHE_VERSION = "v2"
LONG_RUN_HOURS = (0, 6, 12, 18)
LONG_HORIZON = 48
SHORT_HORIZON = 18
#: One worker's time per hour, measured: fetch ~3 s, decode and write ~3 s
#: (plus ~4 s to upload to gs://), whatever the area.
SECONDS_PER_HOUR_ESTIMATE = 8

#: The Lambert conformal grid HRRR is published on: standard parallel
#: 38.5 N, central meridian 97.5 W. The wind rotation depends on both.
STANDARD_PARALLEL = 38.5
CENTRAL_MERIDIAN = -97.5

#: The grid files are written on: HRRR's Lambert conformal parameters on
#: WGS84 instead of HRRR's 6371229 m sphere, at HRRR's 3 km.
OUTPUT_CRS = (f"+proj=lcc +lat_1={STANDARD_PARALLEL} +lat_2={STANDARD_PARALLEL} "
              f"+lat_0={STANDARD_PARALLEL} +lon_0={CENTRAL_MERIDIAN} +x_0=0 +y_0=0 "
              f"+datum=WGS84 +units=m +no_defs")
OUTPUT_RES = 3000

VARIABLES = {
    "temperature_2m": {"grib": ("TMP", "2 m above ground"), "units": "C",
                       "scale": 1.0, "offset": -273.15, "label": "2 m temperature"},
    "dewpoint_2m": {"grib": ("DPT", "2 m above ground"), "units": "C",
                    "scale": 1.0, "offset": -273.15, "label": "2 m dewpoint"},
    "relative_humidity_2m": {"grib": ("RH", "2 m above ground"), "units": "%",
                             "label": "2 m relative humidity"},
    "u": {"grib": ("UGRD", "10 m above ground"), "units": "m/s", "label": "10 m wind, eastward"},
    "v": {"grib": ("VGRD", "10 m above ground"), "units": "m/s", "label": "10 m wind, northward"},
    "wind_gust": {"grib": ("GUST", "surface"), "units": "m/s", "label": "Surface wind gust"},
    # a one-hour accumulation in kg/m^2, which is mm of water in the hour
    # ending at the valid time: numerically mm/hr
    "precipitation": {"grib": ("APCP", "surface"), "units": "mm/hr", "accumulated": True,
                      "label": "Precipitation"},
    "total_cloud_cover": {"grib": ("TCDC", "entire atmosphere"), "units": "%", "label": "Total cloud cover"},
    # HRRR-Smoke near-surface concentration of wildfire smoke
    "smoke_near_surface": {"grib": ("MASSDEN", "8 m above ground"), "units": "ug/m3", "scale": 1e9,
                           "label": "Near-surface smoke"},
}
"""What :func:`getHRRR` can return. ``"wind"`` is shorthand for ``u`` and ``v``."""

DEFAULT_VARIABLES = ("temperature_2m", "relative_humidity_2m", "wind", "wind_gust")


# --------------------------------------------------------------------------
# Time handling
# --------------------------------------------------------------------------

def _to_utc(value):
    """A naive UTC datetime from a str, datetime, date or epoch ms."""
    if isinstance(value, (int, float)):
        return datetime.datetime.fromtimestamp(value / 1000.0, datetime.timezone.utc).replace(tzinfo=None)
    if isinstance(value, str):
        value = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    elif isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        value = datetime.datetime(value.year, value.month, value.day)
    if not isinstance(value, datetime.datetime):
        raise TypeError(f"Expected a date string, datetime or epoch ms, got {type(value).__name__}")
    if value.tzinfo is not None:
        value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return value


def _ceil_hour(t):
    floor = t.replace(minute=0, second=0, microsecond=0)
    return floor if floor == t else floor + datetime.timedelta(hours=1)


def valid_hours(start, end, hourStep=1):
    """Every whole UTC hour in ``[start, end)``, ``hourStep`` apart."""
    start, end = _to_utc(start), _to_utc(end)
    if end <= start:
        raise ValueError(f"end ({end}) must be after start ({start}).")
    if int(hourStep) != hourStep or hourStep < 1:
        raise ValueError(f"hourStep must be a whole number of hours, 1 or more, got {hourStep}.")
    out, t = [], _ceil_hour(start)
    while t < end:
        out.append(t)
        t += datetime.timedelta(hours=int(hourStep))
    if not out:
        raise ValueError(f"No whole hour falls in [{start}, {end}).")
    return out


def horizon(run):
    """How many forecast hours an HRRR run reaches."""
    return LONG_HORIZON if run.hour in LONG_RUN_HOURS else SHORT_HORIZON


# --------------------------------------------------------------------------
# NOAA's bucket
# --------------------------------------------------------------------------

def grib_url(run, fhour):
    return f"{SOURCE_URL}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsfcf{fhour:02d}.grib2"


def _get(url, byte_range=None, retries=4):
    headers = {"Range": f"bytes={byte_range[0]}-{'' if byte_range[1] is None else byte_range[1]}"} \
        if byte_range else {}
    for attempt in range(retries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60).read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise FileNotFoundError(url) from None
            if attempt == retries - 1:
                raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(1 + attempt)


def published(run, fhour):
    """True when NOAA has published this run's forecast hour."""
    try:
        urllib.request.urlopen(urllib.request.Request(grib_url(run, fhour) + ".idx", method="HEAD"), timeout=30)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def latest_run(now, search_hours=6):
    """The newest run whose hour 0 is published, at or before ``now``."""
    run = now.replace(minute=0, second=0, microsecond=0)
    for _ in range(search_hours + 1):
        if published(run, 0):
            return run
        run -= datetime.timedelta(hours=1)
    raise RuntimeError(f"No HRRR run published in the {search_hours} hours before {now:%Y-%m-%d %H:%M} UTC.")


def parse_idx(text):
    """``.idx`` lines as dicts with byte ``start`` and ``end`` (inclusive; None at EOF)."""
    rows = [line.split(":") for line in text.splitlines() if line.strip()]
    out = []
    for i, p in enumerate(rows):
        end = int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None
        out.append({"start": int(p[1]), "end": end, "var": p[3], "level": p[4], "step": p[5]})
    return out


def find_field(idx, var, level, step=None):
    """The idx entry for one field. ``step`` pins e.g. ``"2-3 hour acc fcst"``."""
    for row in idx:
        if row["var"] == var and row["level"] == level and (step is None or row["step"] == step):
            return row
    return None


# --------------------------------------------------------------------------
# Planning: which file serves each hour
# --------------------------------------------------------------------------

def plan(hours, latest, check_published=published):
    """For each valid hour, the run and forecast hour that serve it.

    Returns a list of dicts: ``valid``, ``run``, ``fhour``, ``source``
    (``"analysis"`` or ``"forecast"``) and ``precip_run``/``precip_fhour``,
    the file whose one-hour accumulation ends at ``valid``.
    """
    end = hours[-1]
    forecast_run = None
    if end > latest:
        candidates = [latest - datetime.timedelta(hours=k) for k in range(0, 24)]
        for run in candidates:
            lead = int((end - run).total_seconds() // 3600)
            if lead <= horizon(run) and check_published(run, lead):
                forecast_run = run
                break
        if forecast_run is None:
            reach = max((r + datetime.timedelta(hours=horizon(r)) for r in candidates
                         if r.hour in LONG_RUN_HOURS), default=latest)
            raise ValueError(
                f"HRRR does not reach {end:%Y-%m-%d %H:%M} UTC yet. The newest published "
                f"run is {latest:%Y-%m-%d %H}z; the newest long run reaches "
                f"{reach:%Y-%m-%d %H:%M} UTC at most (48 hours from 00/06/12/18z, 18 from "
                f"other runs). End the window earlier, or use a global model such as GFS, which "
                f"reaches 16 days (geeViz.weather.getForecastData).")
    split = forecast_run if forecast_run is not None else latest
    out = []
    for t in hours:
        if t < ARCHIVE_START:
            raise ValueError(f"HRRR's archive on Google Cloud starts {ARCHIVE_START:%Y-%m-%d %H}z; "
                             f"{t:%Y-%m-%d %H}z is earlier.")
        if t <= split:
            out.append({"valid": t, "run": t, "fhour": 0, "source": "analysis",
                        "precip_run": t - datetime.timedelta(hours=1), "precip_fhour": 1})
        else:
            lead = int((t - split).total_seconds() // 3600)
            out.append({"valid": t, "run": split, "fhour": lead, "source": "forecast",
                        "precip_run": split, "precip_fhour": lead})
    return out


# --------------------------------------------------------------------------
# Grid work
# --------------------------------------------------------------------------

def rotate_to_earth(u, v, lon):
    """Rotate HRRR's grid-relative ``u``/``v`` to eastward/northward.

    On a Lambert conformal grid, grid north turns away from true north by
    ``sin(standard parallel) * (lon - central meridian)``. The same
    rotation as NCL's ``wrf_uvmet`` and NCEP's ``wgrib2 -new_grid_winds earth``.
    """
    import numpy as np

    alpha = np.deg2rad(np.sin(np.deg2rad(STANDARD_PARALLEL)) * (lon - CENTRAL_MERIDIAN))
    cos, sin = np.cos(alpha), np.sin(alpha)
    return u * cos + v * sin, v * cos - u * sin


def bounds_of(region):
    """``(west, south, east, north)`` in degrees from ``[west, south, east,
    north]`` or a GeoJSON geometry or Feature."""
    if isinstance(region, (list, tuple)) and len(region) == 4:
        return tuple(float(x) for x in region)
    if isinstance(region, dict):
        geom = region.get("geometry") if region.get("type") == "Feature" else region
        pts = []

        def walk(c):
            if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
                pts.append(c)
            elif isinstance(c, (list, tuple)):
                for x in c:
                    walk(x)

        walk((geom or {}).get("coordinates"))
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            return min(xs), min(ys), max(xs), max(ys)
    raise TypeError("region must be [west, south, east, north] in degrees, or a GeoJSON geometry or Feature.")


def grid_window(src, bbox, pad=4):
    """The HRRR grid window (col0, row0, col1, row1) covering ``bbox``, padded by ``pad`` cells.

    Wider than :func:`to_output_grid`'s margin (1 cell, plus up to 1 for
    snapping), so the resampled grid never reaches past the data read."""
    import numpy as np
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds

    b = transform_bounds("EPSG:4326", src.crs, *bbox, densify_pts=21)
    w = from_bounds(*b, transform=src.transform)
    col0 = max(int(np.floor(w.col_off)) - pad, 0)
    row0 = max(int(np.floor(w.row_off)) - pad, 0)
    col1 = min(int(np.ceil(w.col_off + w.width)) + pad, src.width)
    row1 = min(int(np.ceil(w.row_off + w.height)) + pad, src.height)
    if col1 <= col0 or row1 <= row0:
        raise ValueError(f"Region {bbox} is outside HRRR's CONUS domain.")
    return col0, row0, col1, row1


def to_output_grid(stack, src_crs, src_transform, bbox, pad=1):
    """Resample ``stack`` (bands, rows, cols) from HRRR's native grid onto
    :data:`OUTPUT_CRS` at :data:`OUTPUT_RES`, covering ``bbox`` plus ``pad``
    cells. Bilinear. Returns ``(array, transform)``.

    The grid is snapped to multiples of :data:`OUTPUT_RES`, so the same
    region always gives the same grid. GDAL maps HRRR's sphere to WGS84 with
    no datum shift, which is NOAA's convention.
    """
    import math
    import warnings

    import numpy as np
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject, transform_bounds

    w, s, e, n = transform_bounds("EPSG:4326", OUTPUT_CRS, *bbox, densify_pts=21)
    x0 = (math.floor(w / OUTPUT_RES) - pad) * OUTPUT_RES
    y1 = (math.ceil(n / OUTPUT_RES) + pad) * OUTPUT_RES
    x1 = (math.ceil(e / OUTPUT_RES) + pad) * OUTPUT_RES
    y0 = (math.floor(s / OUTPUT_RES) - pad) * OUTPUT_RES
    nx, ny = int(round((x1 - x0) / OUTPUT_RES)), int(round((y1 - y0) / OUTPUT_RES))
    dst_transform = from_origin(x0, y1, OUTPUT_RES, OUTPUT_RES)
    out = np.full((stack.shape[0], ny, nx), np.nan, dtype="float32")
    for i in range(stack.shape[0]):
        # plain arrays carry no georeferencing of their own, so rasterio warns
        # even though both transforms are given here
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", NotGeoreferencedWarning)
            reproject(stack[i], out[i], src_transform=src_transform, src_crs=src_crs,
                      dst_transform=dst_transform, dst_crs=OUTPUT_CRS,
                      src_nodata=np.nan, dst_nodata=np.nan, resampling=Resampling.bilinear)
    return out, dst_transform


def _expand(variables):
    if variables is None:
        variables = DEFAULT_VARIABLES
    if isinstance(variables, str):
        variables = [variables]
    bands = []
    for name in variables:
        for b in (("u", "v") if name == "wind" else (name,)):
            if b not in VARIABLES:
                raise ValueError(f"Unknown HRRR variable {name!r}. Choose from 'wind' or "
                                 f"{', '.join(repr(k) for k in VARIABLES)}.")
            if b not in bands:
                bands.append(b)
    return bands


def file_name(step, bands, bbox):
    """The file one planned hour is written to, relative to ``out``: every
    input that changes the file is in its name (run, forecast hour, the
    precipitation file, the bands, the region, :data:`CACHE_VERSION`), so a
    name never changes meaning. The same names as geeViz's."""
    band_sig = hashlib.sha1(",".join(bands).encode()).hexdigest()[:8]
    bbox_sig = hashlib.sha1(",".join(f"{x:.4f}" for x in bbox).encode()).hexdigest()[:8]
    tag = f"{step['run']:%Y%m%d%H}_f{step['fhour']:02d}"
    if "precipitation" in bands:
        tag += f"_p{step['precip_run']:%Y%m%d%H}f{step['precip_fhour']:02d}"
    return f"{CACHE_VERSION}/{tag}_{band_sig}_{bbox_sig}.tif"


# --------------------------------------------------------------------------
# Where files go: a local folder or a gs:// prefix
# --------------------------------------------------------------------------

def default_out() -> pathlib.Path:
    """Where files go without ``out``: $GEOREST_CACHE/hrrr, else ~/.cache/georest/hrrr."""
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    return pathlib.Path(root) / "hrrr"


_CLIENT = []


def _storage_bucket(name):
    """A Cloud Storage bucket, from one client per process (resolving
    credentials takes seconds)."""
    if not _CLIENT:
        try:
            from google.cloud import storage
        except ImportError:
            raise ImportError("Writing to gs:// needs google-cloud-storage: pip install google-cloud-storage") from None
        # project=None: reading and writing objects needs no project, and
        # looking one up is most of the client's start-up time
        _CLIENT.append(storage.Client(project=None))
    return _CLIENT[0].bucket(name)


class Store:
    """A local folder or a ``gs://bucket/prefix``: where an hour's file is,
    whether it is there yet, and putting it there."""

    def __init__(self, out):
        text = str(out)
        if text.startswith("s3://"):
            raise ValueError("Writing HRRR files to s3:// is not supported yet; use a local folder or gs://.")
        if text.startswith("gs://"):
            name, _, prefix = text[len("gs://"):].partition("/")
            self.bucket_name, self.prefix, self.root = name, prefix.strip("/"), None
            self._bucket = None
        else:
            self.bucket_name, self.prefix, self.root = None, "", pathlib.Path(out)

    @property
    def bucket(self):
        if self._bucket is None:
            self._bucket = _storage_bucket(self.bucket_name)
        return self._bucket

    def key(self, name):
        return f"{self.prefix}/{name}" if self.prefix else name

    def path(self, name) -> str:
        if self.root is not None:
            return str(self.root / name)
        return f"gs://{self.bucket_name}/{self.key(name)}"

    def exists(self, name) -> bool:
        if self.root is not None:
            return (self.root / name).exists()
        return self.bucket.blob(self.key(name)).exists()

    def put(self, local, name):
        if self.root is not None:
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(dst.name + ".part")
            shutil.copyfile(local, part)
            os.replace(part, dst)  # never a half-written file under the final name
        else:
            self.bucket.blob(self.key(name)).upload_from_filename(str(local))

    def fetch(self, name, local):
        """A local copy of a stored file."""
        if self.root is not None:
            return str(self.root / name)
        self.bucket.blob(self.key(name)).download_to_filename(str(local))
        return str(local)


# --------------------------------------------------------------------------
# One hour: fetch, decode, crop, write
# --------------------------------------------------------------------------

def _messages(step, bands, idx_cache):
    """Byte ranges to fetch for one planned hour, grouped by file."""
    groups = {}
    for b in bands:
        spec = VARIABLES[b]
        var, level = spec["grib"]
        if spec.get("accumulated"):
            run, fh = step["precip_run"], step["precip_fhour"]
            want = f"{fh - 1}-{fh} hour acc fcst"
        else:
            run, fh, want = step["run"], step["fhour"], None
        url = grib_url(run, fh)
        if url not in idx_cache:
            idx_cache[url] = parse_idx(_get(url + ".idx").decode())
        row = find_field(idx_cache[url], var, level, want)
        if row is None:
            raise ValueError(f"{run:%Y-%m-%d %H}z f{fh:02d} has no {var} at {level}"
                             f"{' (' + want + ')' if want else ''}, needed for {b!r}. "
                             f"HRRR's fields changed over its versions; this one may "
                             f"not exist that far back.")
        groups.setdefault(url, []).append((b, row))
    return groups


def _in_notebook():
    try:
        from IPython import get_ipython

        shell = get_ipython()
        return shell is not None and "IPKernelApp" in shell.config
    except Exception:
        return False


class _NotebookBar:
    """A status bar drawn as a display that updates in place. Unlike a
    widget, the saved notebook keeps its final state, so the file shows what
    happened rather than a bar stuck at 0%."""

    def __init__(self, total, desc):
        from IPython.display import display

        self.total, self.desc, self.n = total, desc, 0
        self.postfix = ""
        self.start = time.time()
        self.handle = display(self, display_id=True)

    def update(self, n=1):
        self.n += n

    def set_postfix_str(self, text, refresh=True):
        self.postfix = text
        if refresh:
            self.handle.update(self)

    def close(self):
        self.handle.update(self)

    def _numbers(self):
        elapsed = time.time() - self.start
        left = elapsed / self.n * (self.total - self.n) if self.n else None
        timing = f"{elapsed:.1f} s" + (f", about {left:.0f} s left" if left else "")
        return f"{self.n}/{self.total} hours, {timing}"

    def __repr__(self):
        filled = int(round(20 * self.n / max(self.total, 1)))
        return f"{self.desc} [{'#' * filled}{'.' * (20 - filled)}] {self._numbers()} | {self.postfix}"

    def _repr_html_(self):
        from html import escape

        return (f'<div style="font-family:monospace;font-size:12px;line-height:1.6">'
                f'<b>{escape(self.desc)}</b> <progress value="{self.n}" max="{self.total}" '
                f'style="width:220px;vertical-align:middle"></progress> {escape(self._numbers())}'
                f'<br>{escape(self.postfix)}</div>')


class _PrintBar(_NotebookBar):
    """Outside a notebook: one line per finished hour."""

    def __init__(self, total, desc):
        self.total, self.desc, self.n = total, desc, 0
        self.postfix = ""
        self.start = time.time()
        self._printed = 0

    def set_postfix_str(self, text, refresh=True):
        self.postfix = text
        if self.n > self._printed:
            self._printed = self.n
            print(f"  {self._numbers()} | {text}", flush=True)

    def close(self):
        pass


def _status_bar(total, desc="HRRR"):
    return _NotebookBar(total, desc) if _in_notebook() else _PrintBar(total, desc)


class _Status:
    """Counts shown in the status bar, shared by the worker threads: how many
    hours are in each stage, the totals ``summary`` describes, and the hour
    done last. WindNinja's runs use it with their own stages and summary."""

    def __init__(self, bar, stages=("fetching", "decoding", "writing"), summary=None):
        self.bar = bar
        self.lock = threading.Lock()
        self.stage = {s: 0 for s in stages}
        self.fetched = self.written = 0
        self.last = ""
        self.summary = summary or (lambda st: f"{st.fetched / 1e6:.1f} MB fetched, {st.written / 1e6:.2f} MB written")

    def enter(self, stage):
        with self.lock:
            self.stage[stage] += 1
            self._show()

    def leave(self, stage):
        with self.lock:
            self.stage[stage] -= 1

    def done(self, note, fetched=0, written=0):
        with self.lock:
            self.fetched += fetched
            self.written += written
            self.last = note
            if self.bar is not None:
                self.bar.update(1)
            self._show()

    def _show(self):
        if self.bar is None:
            return
        busy = ", ".join(f"{k} {v}" for k, v in self.stage.items() if v)
        self.bar.set_postfix_str(f"{busy or 'idle'} | {self.summary(self)} | last done: {self.last or 'none yet'}",
                                 refresh=True)


def _prepare_hour(step, bands, bbox, store, name, idx_cache, status):
    """Fetch one hour's fields, decode them (units raw, then converted once),
    rotate the wind, resample onto OUTPUT_CRS and write the COG to ``store``.
    Returns (bytes fetched, bytes written)."""
    import numpy as np
    import rasterio
    from rasterio.warp import transform as warp_transform
    from rasterio.windows import Window

    status.enter("fetching")
    try:
        groups = _messages(step, bands, idx_cache)
        payload = {url: [(b, _get(url, (row["start"], row["end"]))) for b, row in rows]
                   for url, rows in groups.items()}
    finally:
        status.leave("fetching")
    fetched = sum(len(data) for rows in payload.values() for _, data in rows)

    with tempfile.TemporaryDirectory() as tmp:
        status.enter("decoding")
        try:
            layers = {}
            # GDAL's GRIB driver converts K to C by default; the table's
            # offsets would then be applied twice
            with rasterio.Env(GRIB_NORMALIZE_UNITS="NO"):
                for k, (url, rows) in enumerate(payload.items()):
                    path = os.path.join(tmp, f"{k}.grib2")
                    with open(path, "wb") as f:
                        f.write(b"".join(data for _, data in rows))
                    with rasterio.open(path) as src:
                        col0, row0, col1, row1 = grid_window(src, bbox)
                        win = Window(col0, row0, col1 - col0, row1 - row0)
                        arr = src.read(window=win).astype("float32")
                        crs, transform = src.crs, src.window_transform(win)
                    for i, (b, _) in enumerate(rows):
                        spec = VARIABLES[b]
                        layers[b] = arr[i] * spec.get("scale", 1.0) + spec.get("offset", 0.0)
            if "u" in layers and "v" in layers:
                h, w = layers["u"].shape
                cols, rows_ = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
                xs, ys = transform * (cols.ravel(), rows_.ravel())
                lon = np.array(warp_transform(crs, "EPSG:4326", xs, ys)[0]).reshape(h, w)
                layers["u"], layers["v"] = rotate_to_earth(layers["u"], layers["v"], lon)
            stack = np.stack([layers[b] for b in bands]).astype("float32")
            stack, transform = to_output_grid(stack, crs, transform, bbox)
            out = os.path.join(tmp, "hour.tif")
            # DEFLATE: Earth Engine's loadGeoTIFF refuses ZSTD and LERC
            profile = dict(driver="COG", width=stack.shape[2], height=stack.shape[1], count=len(bands),
                           dtype="float32", crs=OUTPUT_CRS, transform=transform, nodata=float("nan"),
                           compress="DEFLATE", zlevel=1, predictor=3, num_threads="ALL_CPUS")
            with rasterio.open(out, "w", **profile) as dst:
                dst.write(stack)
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


# --------------------------------------------------------------------------
# The entry point
# --------------------------------------------------------------------------

class HRRRFiles(dict):
    """``{valid time: file}`` in time order, labeled like ``"2021-12-30T18:00Z"``:
    a time series ``Map.addTimeLapse`` / ``Map.addWindTimeLapse``,
    ``georest.cog.point_values`` and ``zonal_stats`` take as it is.

    ``table`` is a pandas DataFrame, one row per hour: ``label``,
    ``valid_time``, ``run_time`` (naive UTC), ``lead_hours``, ``source``
    (``"analysis"`` or ``"forecast"``), ``file`` and ``name`` (the file
    relative to ``out``). ``units`` maps each band
    to its units; ``bands`` lists them in file order.
    """

    table = None
    units: dict = {}
    bands: list = []


def _duration(seconds):
    return f"{seconds:.0f} seconds" if seconds < 90 else f"{seconds / 60:.0f} minutes"


def getHRRR(region, start, end, variables=None, out=None, hourStep=1, now=None, max_hours=72, workers=8,
            verbose=True) -> HRRRFiles:
    """HRRR weather for a region and time window, one COG per hour.

    Downloads only the fields and area asked for from NOAA's public HRRR
    bucket and writes one Cloud Optimized GeoTIFF per hour to ``out``. See
    the module docstring for how each hour's data is chosen.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Only this area (plus a few
            cells) is written, which keeps a request to seconds.
        start, end: The window, ``[start, end)``. A date string,
            ``datetime`` or epoch ms; UTC unless the value carries an offset
            (``"2026-08-07T12:00-06:00"``).
        variables: :data:`VARIABLES` keys, ``"wind"`` (``u`` and ``v``),
            or a list. Defaults to temperature, relative humidity, wind and
            gusts.
        out: A local folder or ``"gs://bucket/prefix"``. Defaults to
            :func:`default_out` (``$GEOREST_CACHE/hrrr``).
        hourStep: Take every Nth hour of the window.
        now: Override the clock (UTC), for replaying a past forecast.
        max_hours: Refuse windows with more hours than this.
        workers: Hours prepared in parallel.
        verbose: Print the plan and progress.

    Returns:
        :class:`HRRRFiles`: ``{valid time: file}`` with a ``table`` of each
        hour's run, lead and source.

    Example::

        from georest.weather.hrrr import getHRRR
        from georest.view import Map

        marshall = [-105.40, 39.88, -105.08, 40.06]
        wind = getHRRR(marshall, "2021-12-30T15:00", "2021-12-31T00:00", "wind")
        Map.addWindTimeLapse(wind, {"units": "mph"}, "HRRR wind")
        Map.view()
    """
    import pandas as pd

    t_start = time.time()
    store = Store(default_out() if out is None else out)
    bands = _expand(variables)
    bbox = bounds_of(region)
    hours = valid_hours(start, end, hourStep)
    if len(hours) > max_hours:
        raise ValueError(
            f"{len(hours)} hours requested; max_hours is {max_hours}. That would take about "
            f"{_duration(len(hours) * SECONDS_PER_HOUR_ESTIMATE / max(workers, 1))}. To fetch them all, pass "
            f"max_hours={len(hours)}; or take every few hours with hourStep (hourStep=3 fetches "
            f"{len(hours[::3])}).")

    clock = _to_utc(datetime.datetime.now(datetime.timezone.utc) if now is None else now)
    latest = latest_run(clock)
    steps = plan(hours, latest)
    for s in steps:
        s["name"] = file_name(s, bands, bbox)
        s["note"] = f"{s['valid']:%m-%d %H}Z ({s['source']}, {s['run']:%H}z run f{s['fhour']:02d})"

    if verbose:
        analyses = [s for s in steps if s["source"] == "analysis"]
        forecasts = [s for s in steps if s["source"] == "forecast"]
        print(f"HRRR: {len(steps)} hour(s), {hours[0]:%Y-%m-%d %H:%M} to {hours[-1]:%Y-%m-%d %H:%M} UTC, "
              f"every {hourStep} h")
        print(f"  region   {bbox[0]:.3f}, {bbox[1]:.3f}, {bbox[2]:.3f}, {bbox[3]:.3f} (W, S, E, N)")
        print(f"  bands    {', '.join(bands)}")
        print(f"  newest   {latest:%Y-%m-%d %H}z run published")
        if analyses:
            print(f"  past     {len(analyses)} hour(s) from each hour's own analysis (f00)")
        if forecasts:
            r = forecasts[0]["run"]
            print(f"  ahead    {len(forecasts)} hour(s) from the {r:%Y-%m-%d %H}z run, "
                  f"f{forecasts[0]['fhour']:02d} to f{forecasts[-1]['fhour']:02d}")

    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        cached = list(ex.map(lambda s: store.exists(s["name"]), steps))
    todo = [s for s, hit in zip(steps, cached) if not hit]
    if verbose:
        print(f"  files    {store.path('')}")
        print(f"  cache    {len(steps) - len(todo)} of {len(steps)} hour(s) already written; {len(todo)} to fetch")

    bar = _status_bar(len(todo)) if verbose and todo else None
    status = _Status(bar)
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

    files = HRRRFiles()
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
        print(f"Done in {time.time() - t_start:.1f} s: {len(todo)} hour(s) written, "
              f"{len(steps) - len(todo)} from cache; fetched {status.fetched / 1e6:.1f} MB of GRIB2, "
              f"wrote {status.written / 1e6:.2f} MB.")
    return files


# --------------------------------------------------------------------------
# Values at points
# --------------------------------------------------------------------------

def _decode_full(step, bands, idx_cache):
    """One hour's fields on HRRR's whole native grid, units converted and
    winds turned to true north: ({band: array}, crs, transform, bytes)."""
    import numpy as np
    import rasterio
    from rasterio.warp import transform as warp_transform

    groups = _messages(step, bands, idx_cache)
    payload = {url: [(b, _get(url, (row["start"], row["end"]))) for b, row in rows] for url, rows in groups.items()}
    fetched = sum(len(d) for rows in payload.values() for _, d in rows)
    layers, crs, transform = {}, None, None
    with tempfile.TemporaryDirectory() as tmp, rasterio.Env(GRIB_NORMALIZE_UNITS="NO"):
        for k, (url, rows) in enumerate(payload.items()):
            path = os.path.join(tmp, f"{k}.grib2")
            with open(path, "wb") as f:
                f.write(b"".join(d for _, d in rows))
            with rasterio.open(path) as src:
                arr = src.read().astype("float32")
                crs, transform = src.crs, src.transform
            for i, (b, _) in enumerate(rows):
                spec = VARIABLES[b]
                layers[b] = arr[i] * spec.get("scale", 1.0) + spec.get("offset", 0.0)
    if "u" in layers and "v" in layers:
        h, w = layers["u"].shape
        cols, rows_ = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = transform * (cols.ravel(), rows_.ravel())
        lon = np.array(warp_transform(crs, "EPSG:4326", xs, ys)[0]).reshape(h, w)
        layers["u"], layers["v"] = rotate_to_earth(layers["u"], layers["v"], lon)
    return layers, crs, transform, fetched


def _bilinear_at(arr, transform, xs, ys):
    """``arr`` interpolated at map coordinates (bilinear between cell
    centers); NaN outside the grid."""
    import numpy as np
    cols, rows = ~transform * (np.asarray(xs, "float64"), np.asarray(ys, "float64"))
    c, r = np.asarray(cols) - 0.5, np.asarray(rows) - 0.5
    c0, r0 = np.floor(c).astype(int), np.floor(r).astype(int)
    fc, fr = c - c0, r - r0
    h, w = arr.shape
    ok = (c0 >= 0) & (r0 >= 0) & (c0 + 1 < w) & (r0 + 1 < h)
    out = np.full(c.shape, np.nan)
    c0, r0, fc, fr = c0[ok], r0[ok], fc[ok], fr[ok]
    out[ok] = (arr[r0, c0] * (1 - fc) * (1 - fr) + arr[r0, c0 + 1] * fc * (1 - fr)
               + arr[r0 + 1, c0] * (1 - fc) * fr + arr[r0 + 1, c0 + 1] * fc * fr)
    return out


def sample_points(lons, lats, start, end, variables=None, hourStep=1, now=None, max_hours=72, workers=8,
                  verbose=True):
    """HRRR's values at points, hour by hour, without writing files.

    Each hour is chosen as for :func:`getHRRR` (analyses for past hours,
    one forecast run ahead), downloaded by byte range, decoded on HRRR's
    whole grid (winds turned to true north) and interpolated (bilinear) at
    the points. Points outside HRRR get NaN.

    Args:
        lons, lats: Point coordinates in degrees (WGS84).
        start, end, variables, hourStep, now, max_hours, workers, verbose:
            As for :func:`getHRRR`.

    Returns:
        A pandas DataFrame, one row per hour and point: ``valid_time``,
        ``point`` (the point's position in ``lons``), ``lon``, ``lat`` and
        one column per band.
    """
    import numpy as np
    import pandas as pd
    from rasterio.warp import transform as warp_transform

    lons, lats = np.asarray(lons, "float64"), np.asarray(lats, "float64")
    bands = _expand(variables)
    hours = valid_hours(start, end, hourStep)
    if len(hours) > max_hours:
        raise ValueError(f"{len(hours)} hours requested; max_hours is {max_hours}. To sample them all, pass "
                         f"max_hours={len(hours)}; or take every few hours with hourStep.")
    clock = _to_utc(datetime.datetime.now(datetime.timezone.utc) if now is None else now)
    steps = plan(hours, latest_run(clock))
    bar = _status_bar(len(steps), "HRRR points") if verbose else None
    status = _Status(bar)
    idx_cache: dict = {}
    frames = {}

    def work(s):
        layers, crs, transform, fetched = _decode_full(s, bands, idx_cache)
        xs, ys = warp_transform("EPSG:4326", crs, lons.tolist(), lats.tolist())
        df = pd.DataFrame({"valid_time": s["valid"], "point": np.arange(len(lons)), "lon": lons, "lat": lats})
        for b in bands:
            df[b] = _bilinear_at(layers[b], transform, xs, ys)
        frames[s["valid"]] = df
        status.done(f"{s['valid']:%m-%d %H}Z", fetched, 0)

    try:
        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for f in concurrent.futures.as_completed([ex.submit(work, s) for s in steps]):
                f.result()
    finally:
        if bar is not None:
            bar.close()
    return pd.concat([frames[t] for t in sorted(frames)], ignore_index=True)
