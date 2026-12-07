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

#: How far upwind the shelter index looks, meters. Winstral et al. use about
#: 100 m for drifting snow and a few hundred meters for wind.
DEFAULT_SHELTER_DISTANCE = 300.0

#: Roughness length (m) for each class of Esri's 10 m land cover
#: (io-lulc-annual-v02, read from Planetary Computer): typical values
#: (Wieringa 1993; Stull 1988). Clouds and unknown classes take Z0_REF.
LANDCOVER_Z0 = {1: 0.0002, 2: 0.8, 4: 0.1, 5: 0.05, 7: 0.7, 8: 0.005, 9: 0.001, 11: 0.03}
LANDCOVER_NAMES = {1: "water", 2: "trees", 4: "flooded vegetation", 5: "crops", 7: "built area", 8: "bare ground",
                   9: "snow and ice", 10: "clouds", 11: "rangeland"}
LANDCOVER_COLLECTION = ("planetary-computer", "io-lulc-annual-v02")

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
                  curvature_weight=0.5, normalize_percentile=98, z0=None, z_ref=10.0, shelter_weight=0.0,
                  shelter_distance=DEFAULT_SHELTER_DISTANCE):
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

    ``shelter_weight`` (default 0, off) adds Winstral's shelter index
    (:func:`shelter_index`, within ``shelter_distance`` meters upwind),
    normalized like the other terms: cells behind higher ground upwind slow,
    exposed ones speed up. With it on, ``W`` is clamped to [0.5, 1.5].
    """
    import numpy as np
    u, v = np.asarray(u, "float64"), np.asarray(v, "float64")
    speed = np.hypot(u, v)
    theta = np.mod(np.arctan2(-u, -v), 2 * math.pi)  # where it blows from, as Liston's theta
    alpha, beta = slope_aspect(z, res)
    omega_s = _normalized(alpha * np.cos(beta - theta), normalize_percentile)
    omega_c = _normalized(curvature(z, res, curvature_radius), normalize_percentile)
    w = 1 + slope_weight * omega_s + curvature_weight * omega_c
    if shelter_weight:
        sx = shelter_index(z, res, theta, dmax=shelter_distance)
        w = np.clip(w - shelter_weight * _normalized(sx, normalize_percentile), 0.5, 1.5)
    speed = speed * w
    if z0 is not None:
        z0 = np.maximum(np.asarray(z0, "float64"), 1e-4)
        speed = speed * np.log(z_ref / z0) / math.log(z_ref / Z0_REF)
    theta = theta - 0.5 * omega_s * np.sin(2 * (beta - theta))
    return -np.sin(theta) * speed, -np.cos(theta) * speed


def _shifted(a, drow, dcol):
    """``a`` moved by whole cells (rows down, columns right), NaN where it
    had no value."""
    import numpy as np
    out = np.full(a.shape, np.nan)
    h, w = a.shape
    r0, r1 = max(drow, 0), min(h + drow, h)
    c0, c1 = max(dcol, 0), min(w + dcol, w)
    if r1 > r0 and c1 > c0:
        out[r0:r1, c0:c1] = a[r0 - drow:r1 - drow, c0 - dcol:c1 - dcol]
    return out


def shelter_index(z, res, direction_from, dmax=DEFAULT_SHELTER_DISTANCE, sectors=36):
    """Winstral's shelter index (Winstral, Elder and Davis 2002): the
    steepest angle, in radians, from each cell up to the ground within
    ``dmax`` meters upwind. Positive behind higher ground, negative where the
    ground falls away upwind (an exposed crest).

    ``direction_from`` is where the wind comes from, in radians clockwise
    from north: one value, or a grid like ``z`` (each cell uses the nearest
    of ``sectors`` directions).
    """
    import numpy as np
    z = np.asarray(z, "float64")
    steps = max(1, int(math.ceil(dmax / res)))
    d = np.broadcast_to(np.mod(np.asarray(direction_from, "float64"), 2 * math.pi), z.shape)
    sector = np.rint(d / (2 * math.pi / sectors)).astype(int) % sectors
    out = np.full(z.shape, np.nan)
    for k in np.unique(sector):
        ang = k * 2 * math.pi / sectors
        best = np.full(z.shape, -np.inf)
        for i in range(1, steps + 1):
            # the upwind point: toward where the wind comes from (east = sin, north = cos; rows run south)
            dcol, drow = int(round(math.sin(ang) * i)), int(round(-math.cos(ang) * i))
            if dcol == 0 and drow == 0:
                continue
            dist = math.hypot(dcol, drow) * res
            if dist > dmax + 1e-9:
                break
            up = _shifted(z, -drow, -dcol)  # the value dcol across and drow down from each cell
            with np.errstate(invalid="ignore"):
                best = np.fmax(best, np.arctan((up - z) / dist))
        out = np.where(sector == k, best, out)
    out[~np.isfinite(out)] = np.nan
    return out


def landcover_z0(classes):
    """Roughness lengths (m) for a grid of Esri land cover classes
    (:data:`LANDCOVER_Z0`)."""
    import numpy as np
    classes = np.asarray(classes)
    out = np.full(classes.shape, Z0_REF, "float64")
    for k, z0 in LANDCOVER_Z0.items():
        out[classes == k] = z0
    return out


def _landcover_classes(bbox, crs, tr, shape, year=None):
    """Esri's 10 m land cover on the output grid (nearest), read from
    Planetary Computer with georest.cloud."""
    import numpy as np
    from rasterio.transform import array_bounds

    from ..cloud import open as cloud_open
    from ..cloud import stac
    when = f"{year}-01-01/{year}-12-31" if year else None
    df = stac.search(*LANDCOVER_COLLECTION, bbox=list(bbox), datetime=when, max_items=50)
    if not len(df):
        raise ValueError(f"No land cover from {LANDCOVER_COLLECTION[1]} over {bbox}"
                         f"{' in ' + str(year) if year else ''}.")
    collection = list(cloud_open.to_collection(df, asset="data", by="year"))
    _label, src = collection[-1] if year is None else collection[0]  # the newest year, or the one asked for
    h, w = shape
    a = src.read_part(array_bounds(h, w, tr), crs, w, h, resampling="nearest")
    return np.ma.filled(np.ma.asarray(a)[0], 0)


def solar_position(when, lon, lat):
    """The sun's zenith and azimuth (radians; azimuth clockwise from north)
    at ``when`` (a naive UTC datetime) over ``lon``, ``lat`` (degrees,
    numbers or grids). NOAA's general solar position formulas: within a
    fraction of a degree, plenty for terrain lighting."""
    import numpy as np
    lon, lat = np.asarray(lon, "float64"), np.asarray(lat, "float64")
    doy = when.timetuple().tm_yday
    hour = when.hour + when.minute / 60 + when.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g)
                       - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    true_minutes = hour * 60 + eqtime + 4 * lon
    ha = np.radians(true_minutes / 4 - 180)
    phi = np.radians(lat)
    cos_z = np.sin(phi) * math.sin(decl) + np.cos(phi) * math.cos(decl) * np.cos(ha)
    zen = np.arccos(np.clip(cos_z, -1, 1))
    az = np.arctan2(np.sin(ha), np.cos(ha) * np.sin(phi) - np.tan(decl) * np.cos(phi))
    return zen, np.mod(az + math.pi, 2 * math.pi)


def illumination(slope, aspect, zenith, azimuth):
    """The cosine of the sun's angle to the ground (0 when it is behind the
    slope or below the horizon): direct sunlight on a slope relative to
    sunlight straight down. Cast shadows from other terrain are not traced."""
    import numpy as np
    cos_i = (np.cos(slope) * np.cos(zenith)
             + np.sin(slope) * np.sin(zenith) * np.cos(azimuth - aspect))
    return np.where(np.cos(zenith) > 0, np.clip(cos_i, 0, None), 0.0)


def solar_warming(t, slope, aspect, zenith, azimuth, weight):
    """``t + weight * (illumination on the slope - on flat ground)``: sunny
    slopes warmer and shaded ones cooler by day, nothing at night.
    ``weight`` is C per unit of that difference; it has no standard value
    (fit it, as the learned downscaler can)."""
    import numpy as np
    flat = illumination(0.0, 0.0, zenith, azimuth)
    return np.asarray(t, "float64") + weight * (illumination(slope, aspect, zenith, azimuth) - flat)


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

def _downscale_hour(kind, hour, dem_path, grid, params, store, tmp, status, aux=None):
    """Downscale one hour and keep it in ``store`` as a COG. ``aux`` holds
    what every hour shares: land cover roughness, the cells' longitudes and
    latitudes."""
    import numpy as np
    import rasterio
    tr, crs, shape = grid
    tag = hour["tag"]
    status.enter("downscaling")
    try:
        src = hour["hrrr_store"].fetch(hour["hrrr_name"], os.path.join(tmp, f"hrrr_{tag}.tif"))
        reads, bands = _KINDS[kind]
        fine, z, dz = _layers(src, ["u", "v"] if kind == "wind" else reads, dem_path, tr, crs, shape)
        aux = aux or {}
        if kind == "wind":
            p = {k: v for k, v in params.items() if k != "z0"}
            z0 = aux["z0"] if params.get("z0") == "landcover" else _z0(params.get("z0"), tr, crs, shape)
            out = micromet_wind(fine["u"], fine["v"], z, tr.a, z0=z0, **p)
        elif kind == "precipitation":
            out = [orographic(fine[reads[0]], dz, params["chi"], params["max_ratio"])]
        else:
            t = lapse(fine[reads[0]], dz, params["lapse_rate"])
            if params.get("solar_weight"):
                slope, aspect = slope_aspect(z, tr.a)
                lon, lat = aux["lonlat"]
                zen, az = solar_position(hour["valid_time"].to_pydatetime() if hasattr(hour["valid_time"],
                                         "to_pydatetime") else hour["valid_time"], lon, lat)
                t = solar_warming(t, slope, aspect, zen, az, params["solar_weight"])
            out = [t]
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


def _shared(kind, params, bbox, crs, tr, shape, verbose):
    """What every hour of one request shares, computed once."""
    import numpy as np
    from rasterio.warp import transform as warp_transform
    aux = {}
    if kind == "wind" and params.get("z0") == "landcover":
        if verbose:
            print(f"  roughness  Esri 10 m land cover ({LANDCOVER_COLLECTION[1]}, Planetary Computer)", flush=True)
        aux["z0"] = landcover_z0(_landcover_classes(bbox, crs, tr, shape))
    if params.get("solar_weight"):
        h, w = shape
        cols, rows = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = tr * (cols.ravel(), rows.ravel())
        lon, lat = warp_transform(crs, "EPSG:4326", xs, ys)
        aux["lonlat"] = (np.asarray(lon).reshape(shape), np.asarray(lat).reshape(shape))
    return aux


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
            aux = _shared(kind, params, bbox, crs, tr, (height, width), verbose)
            bar = hrrr._status_bar(len(todo), "Downscale") if verbose else None
            status = hrrr._Status(bar, STAGES, lambda st: f"{st.bar.n} of {st.bar.total} done")

            def work(h):
                started = time.time()
                _downscale_hour(kind, h, dem_path, (tr, crs, (height, width)), params, store, tmp, status, aux)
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
                  curvature_weight=0.5, normalize_percentile=98, z0=None, z_ref=10.0, shelter_weight=0.0,
                  shelter_distance=DEFAULT_SHELTER_DISTANCE, **windninja):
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
    ``normalize_percentile``, ``z0`` (roughness length in meters: a number,
    a raster path, or ``"landcover"`` for :data:`LANDCOVER_Z0` on Esri's 10 m
    land cover from Planetary Computer) and ``z_ref`` (the wind's height,
    10 m). ``shelter_weight`` (default 0, off) and ``shelter_distance``
    (meters) add Winstral's shelter index: slower behind ridges upwind.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) (default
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
    params = {"curvature_radius": float(curvature_radius), "slope_weight": float(slope_weight),
              "curvature_weight": float(curvature_weight), "normalize_percentile": float(normalize_percentile),
              "z0": z0, "z_ref": float(z_ref), "shelter_weight": float(shelter_weight),
              "shelter_distance": float(shelter_distance)}
    return _downscale("wind", region, start, end, params, resolution=resolution, out=out, hourStep=hourStep,
                      max_hours=72 if max_hours is None else max_hours, workers=workers, verbose=verbose)


def downscaleTemperature(region, start, end, resolution=100, lapse_rate=None, out=None, hourStep=1, max_hours=72,
                         workers=None, verbose=True, *, solar_weight=0.0):
    """HRRR's 2 m temperature (C) at each cell's own height: ``T + lapse_rate
    * (z - z_cell)``, where ``z_cell`` is the mean height of HRRR's cell.

    ``lapse_rate`` is in C per meter, negative (default
    :data:`DEFAULT_LAPSE_RATE`). A constant rate cannot express a valley
    inversion: on a clear winter night it warms the valley the cold air has
    pooled in.

    ``solar_weight`` (C, default 0, off) adds :func:`solar_warming`: by day,
    slopes facing the sun warmer and those facing away cooler, in
    proportion to the difference in direct sunlight. It has no standard
    value; 1 to 3 C is the size of midday slope differences on clear days.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature (its bounds). Lower 48 US states (HRRR).
        start, end: The window, as for :func:`georest.weather.hrrr.getHRRR`.
        resolution: Output cell size in meters (default 100; 3DEP is 30).
        out: A folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) (default
            ``$GEOREST_CACHE/hrrr``): HRRR, elevation and the results.
        hourStep: Take every Nth hour.
        max_hours: Refuse windows with more hours than this.
        workers: Hours downscaled at once (default up to 4).
        verbose: Print the plan and a status bar.

    Returns:
        :class:`georest.weather.hrrr.HRRRFiles` of ``temperature_2m``.
    """
    rate = DEFAULT_LAPSE_RATE if lapse_rate is None else float(lapse_rate)
    params = {"lapse_rate": rate, "solar_weight": float(solar_weight)}
    return _downscale("temperature", region, start, end, params, resolution=resolution, out=out,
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
        out: A folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) (default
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
        out: A folder or any store URL (``"gs://bucket/prefix"``, ``"s3://..."``; see ``georest.storage``) (default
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

