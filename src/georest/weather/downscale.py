"""Coarse weather sharpened with the terrain the model could not see.

HRRR is 3 km. Inside one of its cells a ridge and the valley under it get the
same wind, the same temperature and the same rain. These functions
redistribute HRRR's values within its own cells using a fine elevation grid,
on your own disk, as :mod:`geeViz.weather` does in Earth Engine. Each writes
one Cloud Optimized GeoTIFF per hour, like :func:`georest.weather.hrrr.getHRRR`.

==============================  =============================================
function                        what the terrain changes
==============================  =============================================
:func:`downscaleWind`           ``method="micromet"`` (the default): speed by
                                slope in the wind's direction and by
                                curvature, direction turned along the
                                terrain. ``method="windninja"``: WindNinja's
                                mass-conserving solver
                                (:func:`georest.weather.windninja.getWindNinja`)
:func:`downscaleTemperature`    lapse rate on height above the cell's mean
:func:`downscaleDewpoint`       the same, at a shallower rate
:func:`downscalePrecipitation`  orographic enhancement with height
==============================  =============================================

The MicroMet methods are Liston, G. E. and Elder, K. (2006), *A Meteorological
Distribution System for High-Resolution Terrestrial Modeling (MicroMet)*,
J. Hydrometeorology 7(2), 217-234; the rain form is Thornton et al. (1997)'s,
which MicroMet adopts. They are fast (seconds an hour) and need nothing
installed, but they add no information about the atmosphere: they move the
model's own values around within its cells. WindNinja solves for the flow
over the terrain (mass conserving) and takes minutes an hour; use it where
the wind itself matters, as for fire spread.

Two things get the reference right, and both are geeViz's:

* **Height above the cell's mean, not above sea level.** HRRR's 2 m
  temperature is a value for its cell's mean height. Measuring from zero
  gives every mountain a large, smooth, plausible cold bias.
* **The cell mean is interpolated as the field is.** HRRR's field is
  interpolated (bilinear) onto the fine grid; a cell mean left blocky would
  print HRRR's grid onto the result as a checkerboard.

Everything here is numpy and rasterio. Elevation is USGS 3DEP (30 m, as for
WindNinja), so the lower 48 only, as HRRR is.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import concurrent.futures
import math
import os
import tempfile
import time

from . import hrrr
from . import windninja as _wn

#: Bump to make every cached downscaled file stale.
CACHE_VERSION = "v1"

#: Environmental lapse rate, degrees C per meter (negative: air cools with
#: height). -6.5 C/km is the standard atmosphere's mean; MicroMet varies it
#: by month, from about -4 C/km in midwinter (inversions flatten it) to
#: -8 C/km in summer. Pass ``lapse_rate`` for a season.
DEFAULT_LAPSE_RATE = -0.0065

#: Dewpoint lapse rate, degrees C per meter. Shallower than temperature's,
#: so relative humidity rises with height: downscaling temperature and not
#: dewpoint makes a mountain drier than the model said.
DEFAULT_DEWPOINT_LAPSE_RATE = -0.0020

#: Orographic precipitation factor per meter (Thornton et al. 1997, as
#: MicroMet uses it). About 1.6x over 1000 m of relief.
DEFAULT_PRECIP_CHI = 3.0e-4

#: Roughness length the 10 m wind is reported over (open short grass), m.
Z0_REF = 0.03

#: Curvature is elevation minus its mean within this radius, meters: whole
#: landforms rather than gullies (geeViz's default, 4 x its 500 m scale).
DEFAULT_CURVATURE_RADIUS = 2000.0

#: The largest output grid, in cells; a bigger region or a finer resolution
#: is refused before anything is fetched (memory: a few float arrays of it).
MAX_CELLS = 25_000_000

#: The hours each downscaled hour passes through, as its status bar counts.
STAGES = ("downscaling", "writing")

METHODS = ("micromet", "windninja")

# what each kind reads from HRRR, and the bands it writes
_KINDS = {
    "wind": (["wind"], ["u", "v"]),
    "temperature": (["temperature_2m"], ["temperature_2m"]),
    "dewpoint": (["dewpoint_2m"], ["dewpoint_2m"]),
    "precipitation": (["precipitation"], ["precipitation"]),
}


# ---------------------------------------------------------------- the methods, on arrays

def slope_aspect(z, res):
    """Slope and aspect, in radians, of an elevation grid whose rows run
    north to south at ``res`` meters. Aspect is the way a slope faces
    (downhill), clockwise from north: a slope rising to the east faces west,
    3 pi / 2."""
    import numpy as np
    gy, gx = np.gradient(np.asarray(z, "float64"), res)
    dz_east, dz_north = gx, -gy  # rows run south
    slope = np.arctan(np.hypot(dz_east, dz_north))
    aspect = np.mod(np.arctan2(-dz_east, -dz_north), 2 * math.pi)
    return slope, aspect


def curvature(z, res, radius=DEFAULT_CURVATURE_RADIUS):
    """Elevation minus its mean within ``radius`` meters: positive on ridges,
    negative in valleys. Cells with no elevation are left out of the means
    and stay empty."""
    import numpy as np
    z = np.asarray(z, "float64")
    valid = np.isfinite(z)
    r = max(1, int(round(radius / res)))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    disk = (yy * yy + xx * xx <= r * r).astype("float64")
    shape = (z.shape[0] + 2 * r, z.shape[1] + 2 * r)  # no wrap-around
    k = np.fft.rfft2(disk, shape)

    def smooth(a):
        return np.fft.irfft2(np.fft.rfft2(a, shape) * k, shape)[r:r + z.shape[0], r:r + z.shape[1]]

    total = smooth(np.where(valid, z, 0.0))
    count = smooth(valid.astype("float64"))
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = total / count
    return np.where(valid, z - mean, np.nan)


def _normalized(a, percentile):
    """``a`` scaled so the domain's strong terrain reaches +/-0.5, clamped
    there. A percentile rather than the paper's maximum: one canyon can run
    twice the 98th percentile, and normalizing by it flattens everything
    else (geeViz measured it over the Colorado Rockies)."""
    import numpy as np
    vals = np.abs(a[np.isfinite(a)])
    mx = float(np.percentile(vals, percentile)) if vals.size else 0.0
    if not math.isfinite(mx) or mx <= 1e-9:  # flat: no terrain signal to scale up
        mx = 1.0
    return np.clip(a / (2 * mx), -0.5, 0.5)


def micromet_wind(u, v, z, res, *, curvature_radius=DEFAULT_CURVATURE_RADIUS, slope_weight=0.5,
                  curvature_weight=0.5, normalize_percentile=98, z0=None, z_ref=10.0):
    """MicroMet's terrain adjustment of a wind field (u east, v north, any
    speed unit) over elevation ``z`` (meters, rows north to south, ``res``
    meters a cell). Returns the adjusted ``(u, v)``.

    Speed is scaled by ``W = 1 + slope_weight * omega_s + curvature_weight *
    omega_c``: ``omega_s`` the slope in the wind's direction, ``omega_c`` the
    curvature, each normalized to [-0.5, 0.5] over the grid, so with weights
    summing to 1, ``W`` stays in [0.5, 1.5]. Direction turns toward the
    terrain by ``-0.5 omega_s sin(2 (aspect - direction))``, at most 0.25
    rad. ``z0`` (meters, a number or a grid like ``z``) adds a log wind
    profile: rougher ground than open grass slows the wind.
    """
    import numpy as np
    u, v = np.asarray(u, "float64"), np.asarray(v, "float64")
    speed = np.hypot(u, v)
    theta = np.mod(np.arctan2(-u, -v), 2 * math.pi)  # where it blows from, as Liston's theta
    alpha, beta = slope_aspect(z, res)
    omega_s = _normalized(alpha * np.cos(beta - theta), normalize_percentile)
    omega_c = _normalized(curvature(z, res, curvature_radius), normalize_percentile)
    w = 1 + slope_weight * omega_s + curvature_weight * omega_c
    speed = speed * w
    if z0 is not None:
        z0 = np.maximum(np.asarray(z0, "float64"), 1e-4)
        speed = speed * np.log(z_ref / z0) / math.log(z_ref / Z0_REF)
    theta = theta - 0.5 * omega_s * np.sin(2 * (beta - theta))
    return -np.sin(theta) * speed, -np.cos(theta) * speed


def lapse(field, dz, rate):
    """``field + rate * dz``: temperature or dewpoint at ``dz`` meters above
    the cell's mean height."""
    import numpy as np
    return np.asarray(field, "float64") + rate * np.asarray(dz, "float64")


def orographic(precip, dz, chi=DEFAULT_PRECIP_CHI, max_ratio=5.0):
    """Precipitation scaled by ``(1 + chi dz) / (1 - chi dz)`` (Thornton et
    al. 1997): wetter above the cell's mean, drier below, reciprocally.

    The formula has a pole at ``chi dz = 1`` (about 3300 m at the default
    chi) past which it turns negative, so ``chi dz`` is kept within +/-0.9
    and the ratio within ``[1 / max_ratio, max_ratio]``. It has no wind in
    it: windward and lee slopes are wetted alike.
    """
    import numpy as np
    x = np.clip(chi * np.asarray(dz, "float64"), -0.9, 0.9)
    ratio = np.clip((1 + x) / (1 - x), 1.0 / max_ratio, max_ratio)
    return np.maximum(np.asarray(precip, "float64") * ratio, 0.0)


# ---------------------------------------------------------------- grids

def _grid(bbox, crs, resolution):
    """The output grid over ``bbox`` on ``crs``: (transform, width, height)."""
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    w, s, e, n = transform_bounds("EPSG:4326", crs, *bbox, densify_pts=21)
    x0, y1 = math.floor(w / resolution) * resolution, math.ceil(n / resolution) * resolution
    width = int(math.ceil((e - x0) / resolution))
    height = int(math.ceil((y1 - s) / resolution))
    return from_origin(x0, y1, resolution, resolution), width, height


def _onto(src, src_tr, src_crs, tr, crs, shape, how):
    import warnings

    import numpy as np
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.warp import Resampling, reproject
    out = np.full(shape, np.nan, "float64")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)  # plain arrays, transforms given
        reproject(np.asarray(src, "float64"), out, src_transform=src_tr, src_crs=src_crs, dst_transform=tr,
                  dst_crs=crs, src_nodata=np.nan, dst_nodata=np.nan, resampling=getattr(Resampling, how))
    return out


def _layers(hrrr_path, bands, dem_path, tr, crs, shape):
    """On the output grid: the HRRR bands (bilinear), the elevation and its
    height above HRRR's own cell means."""
    import rasterio
    with rasterio.open(dem_path) as d:
        dem, dem_tr, dem_crs, dem_res = d.read(1).astype("float64"), d.transform, d.crs, d.res[0]
    with rasterio.open(hrrr_path) as h:
        names = list(h.descriptions)
        fields = {b: h.read(names.index(b) + 1).astype("float64") for b in bands}
        h_tr, h_crs, h_shape = h.transform, h.crs, (h.height, h.width)
    fine_how = "average" if tr.a >= dem_res else "bilinear"
    z = _onto(dem, dem_tr, dem_crs, tr, crs, shape, fine_how)
    # each HRRR cell's mean elevation, then interpolated as the field is
    cell_mean = _onto(dem, dem_tr, dem_crs, h_tr, h_crs, h_shape, "average")
    z_ref = _onto(cell_mean, h_tr, h_crs, tr, crs, shape, "bilinear")
    fine = {b: _onto(a, h_tr, h_crs, tr, crs, shape, "bilinear") for b, a in fields.items()}
    return fine, z, z - z_ref


def _z0(z0, tr, crs, shape):
    """A roughness length on the output grid: a number, or any raster path."""
    if z0 is None or isinstance(z0, (int, float)):
        return z0
    import rasterio
    with rasterio.open(z0) as d:
        return _onto(d.read(1).astype("float64"), d.transform, d.crs, tr, crs, shape, "average")


# ---------------------------------------------------------------- one hour, and the hours

def _downscale_hour(kind, hour, dem_path, grid, params, store, tmp, status):
    """Downscale one hour and keep it in ``store`` as a COG."""
    import numpy as np
    import rasterio
    tr, crs, shape = grid
    tag = hour["tag"]
    status.enter("downscaling")
    try:
        src = hour["hrrr_store"].fetch(hour["hrrr_name"], os.path.join(tmp, f"hrrr_{tag}.tif"))
        reads, bands = _KINDS[kind]
        fine, z, dz = _layers(src, ["u", "v"] if kind == "wind" else reads, dem_path, tr, crs, shape)
        if kind == "wind":
            p = {k: v for k, v in params.items() if k != "z0"}
            out = micromet_wind(fine["u"], fine["v"], z, tr.a, z0=_z0(params.get("z0"), tr, crs, shape), **p)
        elif kind == "precipitation":
            out = [orographic(fine[reads[0]], dz, params["chi"], params["max_ratio"])]
        else:
            out = [lapse(fine[reads[0]], dz, params["lapse_rate"])]
        stack = np.stack(out).astype("float32")
        stack[:, ~np.isfinite(z)] = np.nan
    finally:
        status.leave("downscaling")
    path = os.path.join(tmp, f"ds_{tag}.tif")
    status.enter("writing")
    try:
        with rasterio.open(path, "w", driver="COG", width=shape[1], height=shape[0], count=len(bands),
                           dtype="float32", crs=crs, transform=tr, compress="DEFLATE", predictor=3,
                           nodata=float("nan")) as dst:
            dst.write(stack)
            dst.descriptions = tuple(bands)
        store.put(path, hour["name"])
    finally:
        status.leave("writing")


def file_name(kind, hrrr_name, bbox, resolution, params):
    """One downscaled hour's file, relative to ``out``: the HRRR file it came
    from plus everything that changes the result."""
    hrrr_tag = os.path.splitext(str(hrrr_name).replace("\\", "/").rsplit("/", 1)[-1])[0]
    region = _wn._sig(*(f"{x:.4f}" for x in bbox))
    settings = _wn._sig(resolution, sorted((k, repr(v)) for k, v in params.items()), _wn.DEM_URL,
                        _wn.DEM_RESOLUTION)
    return f"downscale/{CACHE_VERSION}/{kind}/{hrrr_tag}_{region}_{settings}.tif"


def _downscale(kind, region, start, end, params, *, resolution, out, hourStep, max_hours, workers, verbose):
    t0 = time.time()
    bbox = hrrr.bounds_of(region)
    crs = _wn.domain_crs(bbox)
    tr, width, height = _grid(bbox, crs, resolution)
    if width * height > MAX_CELLS:
        raise ValueError(f"{width} x {height} cells at {resolution} m is more than MAX_CELLS ({MAX_CELLS:,}); "
                         f"use a coarser resolution or a smaller region.")
    hours_n = len(hrrr.valid_hours(start, end, hourStep))
    if hours_n > max_hours:
        raise ValueError(f"{hours_n} hours requested; max_hours is {max_hours}. To downscale them all, pass "
                         f"max_hours={hours_n}; or take every few hours with hourStep (hourStep=3 downscales "
                         f"{len(range(0, hours_n, 3))}).")
    store = hrrr.Store(hrrr.default_out() if out is None else out)
    p = _wn.HRRR_MARGIN_DEG  # so the edge cells interpolate between real HRRR cells
    source = hrrr.getHRRR([bbox[0] - p, bbox[1] - p, bbox[2] + p, bbox[3] + p], start, end,
                          variables=_KINDS[kind][0], out=out, hourStep=hourStep, max_hours=max_hours,
                          verbose=verbose)
    hours = []
    for _, r in source.table.iterrows():
        name = file_name(kind, r["name"], bbox, resolution, params)
        hours.append({**r.to_dict(), "hrrr_name": r["name"], "hrrr_file": r["file"], "hrrr_store": store,
                      "name": name, "tag": os.path.splitext(name.rsplit("/", 1)[-1])[0]})
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        cached = list(ex.map(lambda h: store.exists(h["name"]), hours))
    todo = [h for h, hit in zip(hours, cached) if not hit]
    workers = workers or min(4, os.cpu_count() or 1)
    if verbose:
        print(f"Downscale {kind} (MicroMet): {len(hours)} hour(s) at {resolution} m; "
              f"{len(hours) - len(todo)} already done, {len(todo)} to do")
    if todo:
        with tempfile.TemporaryDirectory() as tmp:
            if verbose:
                print(f"  elevation  USGS 3DEP at {_wn.DEM_RESOLUTION} m, for HRRR's cell means and the "
                      f"fine grid (kept with the files after the first run)", flush=True)
            # wide enough to average whole HRRR cells at the region's edge
            q = 0.05
            dem_path = _wn._dem([bbox[0] - q, bbox[1] - q, bbox[2] + q, bbox[3] + q], crs, store, tmp)
            bar = hrrr._status_bar(len(todo), "Downscale") if verbose else None
            status = hrrr._Status(bar, STAGES, lambda st: f"{st.bar.n} of {st.bar.total} done")

            def work(h):
                started = time.time()
                _downscale_hour(kind, h, dem_path, (tr, crs, (height, width)), params, store, tmp, status)
                status.done(f"{h['valid_time']:%m-%d %H}Z, {time.time() - started:.1f} s")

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
                     "name": h["name"], "hrrr_file": h["hrrr_file"], "method": "micromet",
                     "resolution": resolution, **{k: v for k, v in params.items() if not hasattr(v, "shape")}})
    files.table = pd.DataFrame(rows)
    bands = _KINDS[kind][1]
    files.units = {b: hrrr.VARIABLES[b]["units"] for b in bands}
    files.bands = list(bands)
    if verbose:
        print(f"Done in {time.time() - t0:.1f} s.")
    return files


# ---------------------------------------------------------------- the four



def downscaleWind(region, start, end, method="micromet", resolution=100, out=None, hourStep=1, max_hours=None,
                  workers=None, verbose=True, *, curvature_radius=DEFAULT_CURVATURE_RADIUS, slope_weight=0.5,
                  curvature_weight=0.5, normalize_percentile=98, z0=None, z_ref=10.0, **windninja):
    """HRRR's wind sharpened with the terrain: one COG of ``u`` and ``v``
    (m/s) per hour.

    ``method="micromet"`` (the default) is :func:`micromet_wind` on HRRR's
    wind over 3DEP elevation: seconds an hour, nothing to install.
    ``method="windninja"`` runs :func:`georest.weather.windninja.getWindNinja`
    (WindNinja installed separately; minutes an hour), and takes its
    settings (``vegetation``, ``height``, ``max_cells``, ``windninja``).

    MicroMet settings (see :func:`micromet_wind`): ``curvature_radius``
    (meters), ``slope_weight`` and ``curvature_weight`` (summing to 1 keeps
    speed within half to one and a half times HRRR's),
    ``normalize_percentile``, ``z0`` (roughness length in meters: a number
    or a raster path) and ``z_ref`` (the wind's height, 10 m).

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or ``"gs://bucket/prefix"`` (default
            ``$GEOREST_CACHE/hrrr``): HRRR, elevation and the results.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours than this.
        workers: Hours downscaled at once (default up to 4).
        verbose: Print the plan and a status bar.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``u`` and ``v``, with
        ``getHRRR``'s table plus ``method``, ``resolution``, ``hrrr_file``
        and the settings. ``Map.addWindTimeLapse`` draws it.

    Example::

        from georest.weather.downscale import downscaleWind
        from georest.view import Map

        marshall = [-105.40, 39.88, -105.08, 40.06]
        wind = downscaleWind(marshall, "2021-12-30T17:00", "2021-12-30T20:00")
        Map.addWindTimeLapse(wind, {"units": "mph"}, "HRRR, MicroMet 100 m")
        Map.view()
    """
    if method not in METHODS:
        raise ValueError(f"method is micromet or windninja; got {method!r}.")
    if method == "windninja":
        extra = {k: v for k, v in (("max_hours", max_hours), ("workers", workers)) if v is not None}
        return _wn.getWindNinja(region, start, end, resolution=resolution, out=out, hourStep=hourStep,
                                verbose=verbose, **extra, **windninja)
    if windninja:
        raise TypeError(f"{', '.join(sorted(windninja))} {'is a' if len(windninja) == 1 else 'are'} WindNinja "
                        f"setting(s); pass method='windninja' to use them.")
    params = dict(curvature_radius=float(curvature_radius), slope_weight=float(slope_weight),
                  curvature_weight=float(curvature_weight), normalize_percentile=float(normalize_percentile),
                  z0=z0, z_ref=float(z_ref))
    return _downscale("wind", region, start, end, params, resolution=resolution, out=out, hourStep=hourStep,
                      max_hours=72 if max_hours is None else max_hours, workers=workers, verbose=verbose)


def downscaleTemperature(region, start, end, resolution=100, lapse_rate=None, out=None, hourStep=1, max_hours=72,
                         workers=None, verbose=True):
    """HRRR's 2 m temperature (C) at each cell's own height: ``T + lapse_rate
    * (z - z_cell)``, where ``z_cell`` is the mean height of HRRR's cell.

    ``lapse_rate`` is in C per meter, negative (default
    :data:`DEFAULT_LAPSE_RATE`). A constant rate cannot express a valley
    inversion: on a clear winter night it warms the valley the cold air has
    pooled in.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or ``"gs://bucket/prefix"`` (default
            ``$GEOREST_CACHE/hrrr``): HRRR, elevation and the results.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours than this.
        workers: Hours downscaled at once (default up to 4).
        verbose: Print the plan and a status bar.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``temperature_2m``.
    """
    rate = DEFAULT_LAPSE_RATE if lapse_rate is None else float(lapse_rate)
    return _downscale("temperature", region, start, end, {"lapse_rate": rate}, resolution=resolution, out=out,
                      hourStep=hourStep, max_hours=max_hours, workers=workers, verbose=verbose)


def downscaleDewpoint(region, start, end, resolution=100, lapse_rate=None, out=None, hourStep=1, max_hours=72,
                      workers=None, verbose=True):
    """HRRR's 2 m dewpoint (C) at each cell's own height, as
    :func:`downscaleTemperature` at the dewpoint's shallower rate (default
    :data:`DEFAULT_DEWPOINT_LAPSE_RATE`), so relative humidity rises with
    height as it should.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or ``"gs://bucket/prefix"`` (default
            ``$GEOREST_CACHE/hrrr``): HRRR, elevation and the results.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours than this.
        workers: Hours downscaled at once (default up to 4).
        verbose: Print the plan and a status bar.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``dewpoint_2m``.
    """
    rate = DEFAULT_DEWPOINT_LAPSE_RATE if lapse_rate is None else float(lapse_rate)
    return _downscale("dewpoint", region, start, end, {"lapse_rate": rate}, resolution=resolution, out=out,
                      hourStep=hourStep, max_hours=max_hours, workers=workers, verbose=verbose)


def downscalePrecipitation(region, start, end, resolution=100, chi=None, max_ratio=5.0, out=None, hourStep=1,
                           max_hours=72, workers=None, verbose=True):
    """HRRR's hourly precipitation (mm/hr) redistributed by height:
    :func:`orographic`, wetter above the cell's mean and drier below.

    ``chi`` is the factor per meter (default :data:`DEFAULT_PRECIP_CHI`);
    ``max_ratio`` caps the multiplier both ways. It has no wind in it, so it
    cannot tell a windward slope from a rain shadow: read it as wetter up
    high within each HRRR cell.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or ``"gs://bucket/prefix"`` (default
            ``$GEOREST_CACHE/hrrr``): HRRR, elevation and the results.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours than this.
        workers: Hours downscaled at once (default up to 4).
        verbose: Print the plan and a status bar.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``precipitation``.
    """
    params = {"chi": DEFAULT_PRECIP_CHI if chi is None else float(chi), "max_ratio": float(max_ratio)}
    return _downscale("precipitation", region, start, end, params, resolution=resolution, out=out,
                      hourStep=hourStep, max_hours=max_hours, workers=workers, verbose=verbose)

