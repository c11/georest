"""HRRR winds downscaled over terrain by WindNinja, as Cloud Optimized GeoTIFFs.

WindNinja (USDA Forest Service, Missoula Fire Sciences Laboratory) is a
diagnostic wind model: it takes a coarse wind and works out how terrain
bends it, speeding it over ridges and channeling it down canyons, at
around 100 m. HRRR's 3 km grid cannot resolve that. :func:`getWindNinja`
chains the two:

1. :func:`georest.weather.hrrr.getHRRR` writes each hour's HRRR wind,
2. an elevation grid for the region comes from USGS 3DEP's public ArcGIS
   ImageServer (:data:`DEM_URL`), at about 30 m, reprojected onto a
   transverse Mercator grid centered on the region, so grid north is true
   north across it,
3. WindNinja runs once per hour on this computer, started from HRRR's wind
   field (``griddedInitialization``), several hours in parallel,
4. each hour's ``u`` and ``v`` are written as a Cloud Optimized GeoTIFF
   beside the HRRR files (a local folder or a ``gs://`` prefix), and the
   files come back as ``{valid time: file}`` with a table, as from
   ``getHRRR``.

Files are named by HRRR hour, region and settings, so asking again costs
nothing. geeViz's ``getWindNinja`` writes the same files, then reads them in
Earth Engine.

**Where it runs.** WindNinja is a program, not a Python package: install it
from https://github.com/firelab/windninja/releases (Windows installer) or
build it, and point ``WINDNINJA_CLI`` at ``WindNinja_cli`` if it is not on
the PATH or in its default Windows folder. It runs on the CPU only, and
extra threads barely help one run. Hours run in parallel, but on a laptop
several at once share memory bandwidth: 8 hours took about 2 minutes with
either 4 or 7 at once, so the default is 4.

**How big.** About 20 s for one hour of 55,000 cells (a 27 by 20 km area at
100 m) on a laptop, about 15 s per hour when several run. The domain is
limited to :data:`MAX_CELLS`; use a coarser ``resolution`` or a smaller
area. It is meant for a fire, a canyon or a county, not a state.

**What it is not.** WindNinja's default mass-conserving solver adjusts the
wind to the terrain; it does not model thermal (diurnal) winds, stability
or flow separation behind ridges. Treat it as the terrain's first-order
effect on HRRR's wind.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import concurrent.futures
import glob
import hashlib
import math
import os
import shutil
import subprocess
import tempfile
import time

from ..esri.services import exportImage
from . import hrrr

#: Part of every file name. v2: elevation from 3DEP's ImageServer (v1, in
#: geeViz, took it from Earth Engine).
CACHE_VERSION = "v2"
#: USGS 3DEP's seamless elevation, public.
DEM_URL = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer"
#: Meters per elevation cell given to WindNinja.
DEM_RESOLUTION = 30
#: Mesh cells allowed in the domain: about 50 by 50 km at 100 m, roughly a
#: minute and a half per hour.
MAX_CELLS = 250_000
#: How much wider than the region HRRR is fetched, in degrees (about 13 km).
HRRR_MARGIN_DEG = 0.12
VEGETATION = ("grass", "brush", "trees")
_SEARCH_GLOBS = [
    r"C:\WindNinja\*\bin\WindNinja_cli.exe",
    r"C:\Program Files\WindNinja*\bin\WindNinja_cli.exe",
    "/usr/local/bin/WindNinja_cli",
    "/opt/windninja*/bin/WindNinja_cli",
]


def find_windninja(path=None):
    """The ``WindNinja_cli`` executable: ``path``, ``WINDNINJA_CLI``, the
    PATH, or the default install folders. Raises FileNotFoundError saying
    how to install it."""
    for p in (path, os.environ.get("WINDNINJA_CLI")):
        if p and os.path.isfile(p):
            return p
    found = shutil.which("WindNinja_cli")
    if found:
        return found
    for pattern in _SEARCH_GLOBS:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    raise FileNotFoundError(
        "WindNinja is not installed or not found. Install it from "
        "https://github.com/firelab/windninja/releases, then put WindNinja_cli on the PATH "
        "or set WINDNINJA_CLI to its full path.")


def domain_crs(bbox):
    """A transverse Mercator grid on WGS84 centered on ``bbox``: grid north
    is true north along its central meridian, and within a few tenths of a
    degree across a domain WindNinja can run."""
    lon0 = (bbox[0] + bbox[2]) / 2
    lat0 = (bbox[1] + bbox[3]) / 2
    return (f"+proj=tmerc +lat_0={lat0:.4f} +lon_0={lon0:.4f} +k=1 +x_0=0 +y_0=0 "
            f"+datum=WGS84 +units=m +no_defs")


def check_size(bbox, resolution, max_cells=MAX_CELLS):
    """Raise when ``bbox`` at ``resolution`` meters has more mesh cells than
    ``max_cells``."""
    lat = math.radians((bbox[1] + bbox[3]) / 2)
    width = (bbox[2] - bbox[0]) * 111_320 * math.cos(lat)
    height = (bbox[3] - bbox[1]) * 110_570
    cells = (width / resolution) * (height / resolution)
    if cells > max_cells:
        raise ValueError(
            f"The region is {width / 1000:.0f} by {height / 1000:.0f} km: {cells:,.0f} cells at "
            f"{resolution} m, more than max_cells ({max_cells:,}). Use a coarser resolution, a "
            f"smaller region, or raise max_cells (time grows with the cells: about 20 s per 55,000).")
    return int(cells)


def speed_direction(u, v):
    """Speed and the direction the wind comes FROM (degrees clockwise from
    north), as WindNinja takes them."""
    import numpy as np

    return np.hypot(u, v), (np.degrees(np.arctan2(-u, -v)) + 360) % 360


def uv(speed, direction):
    """``u`` and ``v`` from speed and the direction the wind comes from."""
    import numpy as np

    rad = np.radians(direction)
    return -speed * np.sin(rad), -speed * np.cos(rad)


def command(cli, dem, speed_grid, dir_grid, out_dir, resolution, vegetation, height, threads):
    """The ``WindNinja_cli`` arguments for one hour started from gridded
    HRRR speed and direction (m/s, 10 m above the vegetation)."""
    if vegetation not in VEGETATION:
        raise ValueError(f"vegetation must be one of {VEGETATION}, not {vegetation!r}")
    return [
        cli, "--num_threads", str(threads),
        "--elevation_file", dem,
        "--initialization_method", "griddedInitialization",
        "--input_speed_grid", speed_grid, "--input_dir_grid", dir_grid,
        "--input_speed_units", "mps",
        "--input_wind_height", "10", "--units_input_wind_height", "m",
        "--output_wind_height", str(height), "--units_output_wind_height", "m",
        "--vegetation", vegetation,
        "--mesh_resolution", str(resolution), "--units_mesh_resolution", "m",
        "--output_speed_units", "mps",
        "--write_ascii_output", "true", "--ascii_out_uv", "true",
        "--output_path", out_dir,
    ]


def _sig(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:8]


def file_name(hrrr_name, bbox, resolution, vegetation, height):
    """One hour's WindNinja file, relative to ``out``: the HRRR file it came
    from plus everything that changes the result."""
    hrrr_tag = os.path.splitext(str(hrrr_name).replace("\\", "/").rsplit("/", 1)[-1])[0]
    region = _sig(*(f"{x:.4f}" for x in bbox))
    settings = _sig(resolution, vegetation, height, DEM_URL, DEM_RESOLUTION)
    return f"windninja/{CACHE_VERSION}/{hrrr_tag}_{region}_{settings}.tif"


def _dem(bbox, crs, store, tmp):
    """The region's elevation on ``crs`` at :data:`DEM_RESOLUTION`, from
    3DEP's ImageServer, kept in ``store``. Returns a local path."""
    import numpy as np
    import rasterio
    from rasterio.warp import Resampling, calculate_default_transform, reproject

    name = f"windninja/dem/{_sig(*(f'{x:.4f}' for x in bbox), crs, DEM_URL, DEM_RESOLUTION)}.tif"
    path = os.path.join(tmp, "dem.tif")
    if store.exists(name):
        return store.fetch(name, path)
    # pad 2 km so the mesh covers the region after WindNinja trims its edges
    pad = 2000 / 111_000
    w, s, e, n = bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad
    # about 1 arc-second (30 m) in degrees; reprojected here, where the grid is known exactly
    size = (max(int(round((e - w) * 3600)), 2), max(int(round((n - s) * 3600)), 2))
    raw = os.path.join(tmp, "dem_4326.tif")
    exportImage(DEM_URL, bbox=(w, s, e, n), bbox_sr=4326, size=size, out_sr=4326, image_format="tiff",
                pixel_type="F32", interpolation=None, out_path=raw)  # 3DEP answers 502 to some
    # requests that name an interpolation; the resampling that matters is the bilinear one below
    with rasterio.open(raw) as src:
        tr, width, height = calculate_default_transform(src.crs, crs, src.width, src.height, *src.bounds,
                                                        resolution=DEM_RESOLUTION)
        out = np.full((height, width), np.nan, "float32")
        reproject(rasterio.band(src, 1), out, dst_transform=tr, dst_crs=crs, src_nodata=src.nodata,
                  dst_nodata=np.nan, resampling=Resampling.bilinear)
    with rasterio.open(path, "w", driver="GTiff", width=width, height=height, count=1, dtype="float32", crs=crs,
                       transform=tr, nodata=float("nan")) as dst:
        dst.write(out, 1)
    store.put(path, name)
    return path


def _hrrr_grids(hrrr_path, dem_path, tmp, tag):
    """HRRR's u and v for the hour as WindNinja speed and direction grids
    (AAIGrid, m/s) on the DEM's CRS at 3 km, covering the DEM plus a margin."""
    import warnings

    import numpy as np
    import rasterio
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject

    with rasterio.open(dem_path) as d:
        crs, b = d.crs, d.bounds
    res, pad = 3000, 3000
    x0, y1 = b.left - pad, b.top + pad
    nx = int(math.ceil((b.right + pad - x0) / res))
    ny = int(math.ceil((y1 - (b.bottom - pad)) / res))
    tr = from_origin(x0, y1, res, res)
    with rasterio.open(hrrr_path) as h:
        bands = list(h.descriptions)
        out = {}
        for name in ("u", "v"):
            arr = np.full((ny, nx), np.nan, "float32")
            with warnings.catch_warnings():
                # plain arrays carry no georeferencing; both transforms are given
                warnings.simplefilter("ignore", NotGeoreferencedWarning)
                reproject(h.read(bands.index(name) + 1), arr, src_transform=h.transform, src_crs=h.crs,
                          dst_transform=tr, dst_crs=crs, src_nodata=np.nan, dst_nodata=np.nan,
                          resampling=Resampling.bilinear)
            out[name] = arr
    if np.isnan(out["u"]).any():
        raise ValueError(f"{hrrr_path} does not cover the WindNinja domain; ask getHRRR for a wider region.")
    speed, direction = speed_direction(out["u"], out["v"])
    paths = []
    for name, arr in (("speed", speed), ("dir", direction)):
        p = os.path.join(tmp, f"{name}_{tag}.asc")
        with rasterio.open(p, "w", driver="AAIGrid", width=nx, height=ny, count=1, dtype="float32", crs=crs,
                           transform=tr) as dst:
            dst.write(arr.astype("float32"), 1)
        paths.append(p)
    return paths


#: The stages of one WindNinja hour, as its status bar counts them.
STAGES = ("preparing", "running", "writing")


def _run_hour(hour, dem_path, cli, settings, store, tmp, status):
    """Run WindNinja for one hour and write its u and v as a COG."""
    import numpy as np
    import rasterio

    tag = hour["tag"]
    status.enter("preparing")
    try:
        hrrr_path = hour["hrrr_store"].fetch(hour["hrrr_name"], os.path.join(tmp, f"hrrr_{tag}.tif"))
        speed_grid, dir_grid = _hrrr_grids(hrrr_path, dem_path, tmp, tag)
    finally:
        status.leave("preparing")
    out_dir = os.path.join(tmp, f"out_{tag}")
    os.makedirs(out_dir, exist_ok=True)
    args = command(cli, dem_path, speed_grid, dir_grid, out_dir, threads=1, **settings)
    status.enter("running")
    try:
        proc = subprocess.run(args, capture_output=True, text=True)
    finally:
        status.leave("running")
    us = glob.glob(os.path.join(out_dir, "*_u.asc"))
    if proc.returncode != 0 or not us:
        tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-8:])
        raise RuntimeError(f"WindNinja failed for {tag}:\n{tail}")
    with rasterio.open(us[0]) as u, rasterio.open(us[0][:-6] + "_v.asc") as v:
        stack = np.stack([u.read(1), v.read(1)]).astype("float32")
        crs, tr = u.crs, u.transform
    out = os.path.join(tmp, f"wn_{tag}.tif")
    status.enter("writing")
    try:
        with rasterio.open(out, "w", driver="COG", width=stack.shape[2], height=stack.shape[1], count=2,
                           dtype="float32", crs=crs, transform=tr, compress="DEFLATE", predictor=3,
                           nodata=float("nan")) as dst:
            dst.write(stack)
            dst.descriptions = ("u", "v")
        store.put(out, hour["name"])
    finally:
        status.leave("writing")


def getWindNinja(region, start, end, resolution=100, vegetation="grass", height=10, out=None, hourStep=1,
                 max_hours=24, max_cells=MAX_CELLS, workers=None, windninja=None, verbose=True):
    """HRRR's wind downscaled over the terrain by WindNinja: one COG of
    ``u`` and ``v`` (m/s, toward east and north) per hour.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states only (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`
            (``[start, end)``, UTC unless the value has an offset).
        resolution: WindNinja's mesh resolution in meters (default 100).
        vegetation: ``"grass"``, ``"brush"`` or ``"trees"``: the surface
            roughness WindNinja assumes everywhere.
        height: Output wind height above the vegetation, meters (HRRR's is
            10; fire behavior models often use 6.1, which is 20 ft).
        out: A local folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``), as for ``getHRRR``
            (default ``$GEOREST_CACHE/hrrr``). HRRR files, the elevation grid
            and WindNinja's files all go there.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours (each is a WindNinja run).
        max_cells: Refuse domains with more mesh cells (see :data:`MAX_CELLS`).
        workers: WindNinja runs at once; default 4 (more rarely helps: the
            runs compete for memory bandwidth).
        windninja: Path to ``WindNinja_cli``; see :func:`find_windninja`.
        verbose: Print the plan and progress.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``u`` and ``v``, with ``getHRRR``'s
        table plus ``resolution``, ``vegetation``, ``height`` and
        ``hrrr_file`` (the HRRR hour it started from).

    Example::

        from georest.weather.windninja import getWindNinja
        from georest.view import Map

        marshall = [-105.40, 39.88, -105.08, 40.06]
        wind = getWindNinja(marshall, "2021-12-30T17:00", "2021-12-30T20:00")
        Map.addWindTimeLapse(wind, {"units": "mph"}, "WindNinja")
        Map.view()
    """
    t0 = time.time()
    bbox = hrrr.bounds_of(region)
    check_size(bbox, resolution, max_cells)
    settings = dict(resolution=resolution, vegetation=vegetation, height=height)
    command("x", "d", "s", "d", "o", threads=1, **settings)  # checks vegetation before anything runs
    hours_n = len(hrrr.valid_hours(start, end, hourStep))
    if hours_n > max_hours:
        raise ValueError(f"{hours_n} hours requested; max_hours is {max_hours}. Each hour is a WindNinja run "
                         f"(about 15 to 20 s for an area like the examples'). To run them all, pass "
                         f"max_hours={hours_n}; or take every few hours with hourStep (hourStep=3 runs "
                         f"{len(range(0, hours_n, 3))}).")
    cli = find_windninja(windninja)
    store = hrrr.Store(hrrr.default_out() if out is None else out)

    # HRRR for a wider area: the elevation grid adds 2 km, the HRRR grids
    # given to WindNinja another 3 km plus a cell of snapping
    p = HRRR_MARGIN_DEG
    hrrr_bbox = [bbox[0] - p, bbox[1] - p, bbox[2] + p, bbox[3] + p]
    source = hrrr.getHRRR(hrrr_bbox, start, end, variables=["wind"], out=out, hourStep=hourStep,
                          max_hours=max_hours, verbose=verbose)
    hrrr_store = store
    hours = []
    for _, r in source.table.iterrows():
        name = file_name(r["name"], bbox, **settings)
        hours.append({**r.to_dict(), "hrrr_name": r["name"], "hrrr_file": r["file"], "hrrr_store": hrrr_store,
                      "name": name, "tag": os.path.splitext(name.rsplit("/", 1)[-1])[0]})
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        cached = list(ex.map(lambda h: store.exists(h["name"]), hours))
    todo = [h for h, hit in zip(hours, cached) if not hit]
    workers = workers or min(4, os.cpu_count() or 1)
    if verbose:
        running = f", {min(workers, len(todo))} at once" if todo else ""
        print(f"WindNinja: {len(hours)} hour(s) at {resolution} m, {vegetation}, {height} m above it; "
              f"{len(hours) - len(todo)} already run, {len(todo)} to run{running}")
    if todo:
        with tempfile.TemporaryDirectory() as tmp:
            if verbose:
                print(f"  elevation  USGS 3DEP at {DEM_RESOLUTION} m, on a grid centered on the region "
                      f"(kept with the files after the first run)", flush=True)
            dem_path = _dem(bbox, domain_crs(bbox), store, tmp)
            bar = hrrr._status_bar(len(todo), "WindNinja") if verbose else None
            # the bar counts finished hours (under the status lock)
            status = hrrr._Status(bar, STAGES, lambda st: f"{st.bar.n} of {st.bar.total} run")

            def work(h):
                started = time.time()
                _run_hour(h, dem_path, cli, settings, store, tmp, status)
                status.done(f"{h['valid_time']:%m-%d %H}Z, {time.time() - started:.0f} s")

            try:
                with concurrent.futures.ThreadPoolExecutor(workers) as ex:
                    for f in concurrent.futures.as_completed([ex.submit(work, h) for h in todo]):
                        f.result()
            finally:
                if bar is not None:
                    bar.close()

    import pandas as pd
    files = hrrr.HRRRFiles()
    rows = []
    for h in hours:
        files[h["label"]] = store.path(h["name"])
        rows.append({"label": h["label"], "valid_time": h["valid_time"], "run_time": h["run_time"],
                     "lead_hours": h["lead_hours"], "source": h["source"], "file": files[h["label"]],
                     "name": h["name"], "hrrr_file": h["hrrr_file"], **settings})
    files.table = pd.DataFrame(rows)
    files.units, files.bands = {"u": "m/s", "v": "m/s"}, ["u", "v"]
    if verbose:
        print(f"Done in {time.time() - t0:.1f} s.")
    return files
