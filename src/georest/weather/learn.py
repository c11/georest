"""A model of HRRR from GFS, learned from the two at the same hours.

HRRR (3 km, the lower 48) is sharper than GFS (0.25 degree, global) and
assimilates more observations. Where both exist, their difference can be
learned: :func:`trainDownscaler` pairs GFS's analyses (00, 06, 12 and 18 UTC)
with HRRR's analyses at the same hours over a region, describes each HRRR
cell by GFS's values there and the terrain, fits a model of HRRR's value,
and scores it on dates it did not see against GFS simply interpolated.
:meth:`Downscaler.predict` then turns GFS hours into HRRR-like files.

Two methods:

``"regression"``
    Multiple linear regression (numpy least squares) on terms with a
    physical reading: GFS's values, the height above GFS's own terrain (its
    coefficient is a lapse rate), slope, aspect, curvature, and the hour and
    day of year. Fast, and its coefficients say what it learned.
``"random_forest"``
    scikit-learn's random forest on those terms plus elevation, latitude and
    longitude: nonlinear terrain effects and place-specific biases, at the
    cost of being a black box that cannot extrapolate past what it saw.

Read the skill table before trusting a model. HRRR is not the truth (it is
a model too), a model trained on analyses is optimistic when fed forecasts,
and a model trained on one region and season knows only that region and
season.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import datetime
import math
import os
import tempfile
import time

from . import gfs as _gfs
from . import hrrr
from . import windninja as _wn

METHODS = ("regression", "random_forest")

#: Bump to make every cached learned file stale.
CACHE_VERSION = "v1"

#: Variables a model can learn (both GFS and HRRR have them at analysis
#: time); ``"wind"`` is ``u`` and ``v``.
VARIABLES = ("temperature_2m", "dewpoint_2m", "relative_humidity_2m", "wind", "wind_gust")

#: The terms the regression uses besides GFS's values and the time terms.
TERRAIN_TERMS = ["height_above_gfs", "slope", "aspect_sin", "aspect_cos", "curvature"]

#: Day-of-year terms need a training window this long (days): over a few
#: weeks the day of year is nearly a straight line, which the fit uses as a
#: trend and carries into the held-out days.
SEASON_DAYS = 300


def _time_terms(span_days):
    """The time terms for a training window ``span_days`` long."""
    terms = ["hour_sin", "hour_cos"]
    return terms + (["doy_sin", "doy_cos"] if span_days >= SEASON_DAYS else [])
#: What the random forest adds.
FOREST_EXTRA = ["elevation", "gfs_surface_height", "lat", "lon"]

#: GFS is read this far (degrees) beyond the region, so HRRR's edge cells
#: interpolate between real GFS cells.
GFS_MARGIN_DEG = 0.5

#: Curvature radius on the 3 km grid, meters.
CURVATURE_RADIUS = 9000.0


def _targets(variable):
    if variable == "precipitation":
        raise ValueError("precipitation cannot be learned from GFS analyses: GFS has none at analysis time.")
    if variable not in VARIABLES:
        raise ValueError(f"variable is one of {', '.join(VARIABLES)}; got {variable!r}.")
    return ["u", "v"] if variable == "wind" else [variable]


def _dem_grid(bbox, crs, tr, shape, store):
    """3DEP elevation averaged onto the grid (``crs``, ``tr``, ``shape``),
    fetched once at about 90 m and kept in ``store``."""
    import numpy as np
    import rasterio
    from rasterio.warp import transform_bounds

    from ..esri.services import exportImage
    from .downscale import _onto
    h, w = shape
    name = f"learn/dem/{_wn._sig(*(f'{x:.4f}' for x in bbox), tr.a, w, h, _wn.DEM_URL)}.tif"
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "dem.tif")
        if store.exists(name):
            path = store.fetch(name, path)  # a local store hands back its own copy
        else:
            west, south, east, north = transform_bounds(crs, "EPSG:4326", *rasterio.transform.array_bounds(h, w, tr),
                                                        densify_pts=21)
            size = (max(2, min(4000, int(round((east - west) * 1200)))),
                    max(2, min(4000, int(round((north - south) * 1200)))))
            raw = os.path.join(tmp, "raw.tif")
            exportImage(_wn.DEM_URL, bbox=(west, south, east, north), bbox_sr=4326, size=size, out_sr=4326,
                        image_format="tiff", pixel_type="F32", interpolation=None, out_path=raw)
            with rasterio.open(raw) as d:
                a = d.read(1).astype("float64")
                if d.nodata is not None:
                    a[a == d.nodata] = np.nan
                z = _onto(a, d.transform, d.crs, tr, crs, shape, "average")
            with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1, dtype="float32", crs=crs,
                               transform=tr, nodata=float("nan")) as d:
                d.write(z.astype("float32"), 1)
            store.put(path, name)
        with rasterio.open(path) as d:
            return d.read(1).astype("float64")


class _Grid:
    """The HRRR grid of a region and the terrain on it, shared by every hour."""

    def __init__(self, hrrr_file, bbox, store):
        import numpy as np
        import rasterio
        from rasterio.warp import transform as warp

        from .downscale import curvature, slope_aspect
        with rasterio.open(hrrr_file) as d:
            self.crs, self.tr, self.shape = d.crs, d.transform, (d.height, d.width)
        h, w = self.shape
        z = _dem_grid(bbox, self.crs, self.tr, self.shape, store)
        slope, aspect = slope_aspect(z, self.tr.a)
        cols, rows = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = self.tr * (cols.ravel(), rows.ravel())
        lon, lat = warp(self.crs, "EPSG:4326", xs, ys)
        self.terrain = {"elevation": z, "slope": slope, "aspect_sin": np.sin(aspect), "aspect_cos": np.cos(aspect),
                        "curvature": curvature(z, self.tr.a, CURVATURE_RADIUS),
                        "lon": np.asarray(lon).reshape(h, w), "lat": np.asarray(lat).reshape(h, w)}

    def features(self, gfs_file, gfs_bands, when):
        """GFS's values bilinear on this grid plus the terrain and the time,
        as columns (one value per cell)."""
        import numpy as np
        import rasterio

        from .downscale import _onto
        cols = {}
        with rasterio.open(gfs_file) as d:
            names = list(d.descriptions)
            for b in gfs_bands:
                cols[f"gfs_{b}"] = _onto(d.read(names.index(b) + 1).astype("float64"), d.transform, d.crs, self.tr,
                                         self.crs, self.shape, "bilinear")
        cols.update(self.terrain)
        cols["height_above_gfs"] = cols["elevation"] - cols["gfs_surface_height"]
        hour = when.hour + when.minute / 60
        doy = when.timetuple().tm_yday
        for k, v in (("hour_sin", math.sin(2 * math.pi * hour / 24)), ("hour_cos", math.cos(2 * math.pi * hour / 24)),
                     ("doy_sin", math.sin(2 * math.pi * doy / 365.25)),
                     ("doy_cos", math.cos(2 * math.pi * doy / 365.25))):
            cols[k] = np.full(self.shape, v)
        return {k: np.asarray(v, "float64").ravel() for k, v in cols.items()}


def _gfs_bands(targets):
    return list(dict.fromkeys(targets + ["surface_height"]))


def _pydt(t):
    return t.to_pydatetime() if hasattr(t, "to_pydatetime") else t


def _aligned(start, end):
    """The 00/06/12/18 UTC hours in ``[start, end)``: when GFS has analyses."""
    hours = hrrr.valid_hours(start, end, 1)
    return [t for t in hours if t.hour % 6 == 0]


def training_pairs(region, start, end, variable="temperature_2m", out=None, verbose=True):
    """GFS and HRRR analyses at the same hours (00, 06, 12, 18 UTC) in
    ``[start, end)`` over ``region``, as a table: one row per HRRR cell and
    hour, with ``valid_time``, ``cell``, ``hrrr_<band>`` (the target),
    ``gfs_<band>`` (GFS bilinear on HRRR's grid) and the terrain and time
    terms. :func:`trainDownscaler` fits a model to it."""
    return _training(region, start, end, variable, out, verbose)[0]


def _training(region, start, end, variable, out, verbose):
    targets = _targets(variable)
    hours = _aligned(start, end)
    if not hours:
        raise ValueError(f"No 00/06/12/18 UTC hour in [{start}, {end}).")
    first, stop = hours[0], hours[-1] + datetime.timedelta(hours=1)
    bbox = hrrr.bounds_of(region)
    p = GFS_MARGIN_DEG
    g = _gfs.getGFS([bbox[0] - p, bbox[1] - p, bbox[2] + p, bbox[3] + p], first, stop, _gfs_bands(targets),
                    out=out, hourStep=6, max_hours=len(hours), verbose=verbose)
    h = hrrr.getHRRR(bbox, first, stop, ["wind"] if variable == "wind" else targets, out=out, hourStep=6,
                     max_hours=len(hours), verbose=verbose)
    store = hrrr.Store(hrrr.default_out() if out is None else out)
    grid = _Grid(next(iter(h.values())), bbox, store)
    return _pairs(grid, g, h, targets), grid


def _pairs(grid, g, h, targets):
    import numpy as np
    import pandas as pd
    import rasterio
    gfs_rows = {pd.Timestamp(r["valid_time"]): r["file"] for _, r in g.table.iterrows()}
    frames = []
    for _, r in h.table.iterrows():
        t = pd.Timestamp(r["valid_time"])
        if t not in gfs_rows:
            continue
        cols = grid.features(gfs_rows[t], _gfs_bands(targets), _pydt(t))
        with rasterio.open(r["file"]) as d:
            names = list(d.descriptions)
            for b in targets:
                cols[f"hrrr_{b}"] = d.read(names.index(b) + 1).astype("float64").ravel()
        df = pd.DataFrame(cols)
        df.insert(0, "valid_time", t)
        df.insert(1, "cell", np.arange(len(df)))
        frames.append(df)
    pairs = pd.concat(frames, ignore_index=True)
    return pairs[np.isfinite(pairs.drop(columns=["valid_time"]).to_numpy(dtype="float64")).all(axis=1)]


class Downscaler:
    """A trained model of HRRR from GFS (:func:`trainDownscaler`).

    Attributes: ``method``, ``variable``, ``targets`` (bands), ``features``
    (input columns), ``skill`` (a table of RMSE, bias and R^2 on held-out
    dates for the model and for GFS interpolated), ``coefficients`` (the
    regression's, per feature and target; None for a forest), ``importance``
    (the forest's feature importances; None for a regression),
    ``train_times`` and ``test_times``.
    """

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def _predict(self, X):
        import numpy as np
        if self.method == "regression":
            return np.column_stack([np.ones(len(X)), X]) @ self.model
        out = self.model.predict(X)
        return out.reshape(len(X), -1)

    def predict(self, start, end, hourStep=6, out=None, verbose=True, max_hours=72) -> hrrr.HRRRFiles:
        """HRRR-like files from GFS for ``[start, end)``: one COG per hour on
        the HRRR grid the model was trained on, with the target bands. Any
        GFS hour works (forecasts too), though the model learned from
        analyses."""
        import numpy as np
        import pandas as pd
        import rasterio
        out = self.out if out is None else out
        store = hrrr.Store(hrrr.default_out() if out is None else out)
        p = GFS_MARGIN_DEG
        b = self.bbox
        g = _gfs.getGFS([b[0] - p, b[1] - p, b[2] + p, b[3] + p], start, end, _gfs_bands(self.targets), out=out,
                        hourStep=hourStep, max_hours=max_hours, verbose=verbose)
        files, rows = hrrr.HRRRFiles(), []
        sig = _wn._sig(self.method, self.variable, self.trained_on, *self.features)
        with tempfile.TemporaryDirectory() as tmp:
            for _, r in g.table.iterrows():
                t = _pydt(r["valid_time"])
                cols = self.grid.features(r["file"], _gfs_bands(self.targets), t)
                X = np.column_stack([cols[f] for f in self.features])
                ok = np.isfinite(X).all(axis=1)
                yhat = np.full((len(X), len(self.targets)), np.nan)
                if ok.any():
                    yhat[ok] = self._predict(X[ok])
                h, w = self.grid.shape
                stack = yhat.T.reshape(len(self.targets), h, w).astype("float32")
                name = f"learn/{CACHE_VERSION}/{self.variable}/{os.path.splitext(r['name'])[0].replace('/', '_')}_{sig}.tif"
                path = os.path.join(tmp, "hour.tif")
                with rasterio.open(path, "w", driver="COG", width=w, height=h, count=len(self.targets),
                                   dtype="float32", crs=self.grid.crs, transform=self.grid.tr, compress="DEFLATE",
                                   predictor=3, nodata=float("nan")) as d:
                    d.write(stack)
                    d.descriptions = tuple(self.targets)
                store.put(path, name)
                files[r["label"]] = store.path(name)
                rows.append({"label": r["label"], "valid_time": r["valid_time"], "run_time": r["run_time"],
                             "lead_hours": r["lead_hours"], "source": r["source"], "file": files[r["label"]],
                             "name": name, "gfs_file": r["file"], "method": self.method})
        files.table = pd.DataFrame(rows)
        files.units = {t: hrrr.VARIABLES[t]["units"] for t in self.targets}
        files.bands = list(self.targets)
        return files


def _score(y, yhat, name):
    import numpy as np
    err = yhat - y
    ss = ((y - y.mean(axis=0)) ** 2).sum()
    return {"model": name, "rmse": float(np.sqrt((err ** 2).mean())), "bias": float(err.mean()),
            "r2": float(1 - (err ** 2).sum() / ss) if ss > 0 else float("nan"), "n": int(len(y))}


def trainDownscaler(region, start, end, variable="temperature_2m", method="random_forest", test_fraction=0.2,
                    out=None, verbose=True, **forest) -> Downscaler:
    """Learn HRRR from GFS over ``region`` from pairs in ``[start, end)``.

    Args:
        region: ``[west, south, east, north]`` in degrees, or a GeoJSON
            geometry or Feature. The lower 48 (HRRR); a few hundred km
            across is plenty.
        start, end: The training window. Pairs are at 00, 06, 12 and 18 UTC
            (GFS's analyses), so 30 days is 120 hours; GFS's archive starts
            2021-01-01.
        variable: One of :data:`VARIABLES`.
        method: ``"regression"`` or ``"random_forest"``.
        test_fraction: The share of hours held out, the latest ones (by
            date, so the score is on days the model never saw).
        out: Where HRRR, GFS and elevation are kept (as for ``getHRRR``).
        verbose: Print progress and the skill table.
        **forest: scikit-learn ``RandomForestRegressor`` settings
            (default ``n_estimators=100, min_samples_leaf=5, n_jobs=-1``).

    Returns:
        A :class:`Downscaler`; ``.skill`` compares it with GFS interpolated
        on the held-out hours, ``.predict(start, end)`` makes files.

    Example::

        from georest.weather.learn import trainDownscaler

        front_range = [-106.0, 39.5, -104.5, 40.6]
        model = trainDownscaler(front_range, "2024-06-01", "2024-07-01", "temperature_2m")
        model.skill
    """
    import numpy as np
    import pandas as pd
    if method not in METHODS:
        raise ValueError(f"method is regression or random_forest; got {method!r}.")
    targets = _targets(variable)
    if not 0 < test_fraction < 1:
        raise ValueError("test_fraction is between 0 and 1.")
    t0 = time.time()
    pairs, grid = _training(region, start, end, variable, out, verbose)
    times = sorted(pairs["valid_time"].unique())
    n_test = max(1, int(round(len(times) * test_fraction)))
    if len(times) - n_test < 2:
        raise ValueError(f"{len(times)} paired hours is too few to train and test on; widen the window.")
    train_times, test_times = times[:-n_test], times[-n_test:]
    gfs_cols = [f"gfs_{b}" for b in targets]
    span_days = (pd.Timestamp(times[-1]) - pd.Timestamp(times[0])).total_seconds() / 86400
    features = gfs_cols + TERRAIN_TERMS + _time_terms(span_days) + (FOREST_EXTRA if method == "random_forest" else [])
    train = pairs[pairs["valid_time"].isin(train_times)]
    test = pairs[pairs["valid_time"].isin(test_times)]
    X, Y = train[features].to_numpy(), train[[f"hrrr_{b}" for b in targets]].to_numpy()
    Xt, Yt = test[features].to_numpy(), test[[f"hrrr_{b}" for b in targets]].to_numpy()
    coefficients = importance = None
    if method == "regression":
        A = np.column_stack([np.ones(len(X)), X])
        model, *_ = np.linalg.lstsq(A, Y, rcond=None)
        rows = [{"feature": "intercept", "target": t, "coefficient": model[0, j]} for j, t in enumerate(targets)]
        rows += [{"feature": f, "target": t, "coefficient": model[i + 1, j]}
                 for i, f in enumerate(features) for j, t in enumerate(targets)]
        coefficients = pd.DataFrame(rows)
    else:
        from sklearn.ensemble import RandomForestRegressor
        settings = {"n_estimators": 100, "min_samples_leaf": 5, "n_jobs": -1, "random_state": 0, **forest}
        model = RandomForestRegressor(**settings).fit(X, Y if len(targets) > 1 else Y.ravel())
        importance = pd.DataFrame({"feature": features, "importance": model.feature_importances_}) \
            .sort_values("importance", ascending=False, ignore_index=True)
    d = Downscaler(method=method, variable=variable, targets=targets, features=features, model=model,
                   coefficients=coefficients, importance=importance, grid=grid, bbox=hrrr.bounds_of(region),
                   out=out, train_times=list(train_times), test_times=list(test_times),
                   trained_on=f"{pd.Timestamp(times[0]):%Y%m%d%H}-{pd.Timestamp(times[-1]):%Y%m%d%H}")
    yhat = d._predict(Xt)
    d.skill = pd.DataFrame([_score(Yt, Xt[:, :len(targets)], "gfs_interpolated"), _score(Yt, yhat, method)])
    if verbose:
        print(f"Trained {method} for {variable} on {len(train_times)} hours, tested on {len(test_times)} "
              f"(the last {n_test}) in {time.time() - t0:.0f} s:")
        print(d.skill.to_string(index=False))
    return d


# ---------------------------------------------------------------- terrain for pretrained models: the lower 48

#: The area the pretrained models' terrain covers: HRRR's lower 48 and a
#: margin (3DEP has no elevation past the US, so cells there stay empty).
CONUS_BBOX = (-126.0, 23.5, -65.5, 50.5)

_TERRAIN: dict = {}


class TerrainGrid:
    """Elevation and its slope, aspect and curvature on HRRR's 3 km grid
    over the lower 48 (:data:`CONUS_BBOX`): ``crs``, ``transform``,
    ``shape`` and ``layers`` (name to array)."""

    def __init__(self, crs, transform, shape, layers):
        self.crs, self.transform, self.shape, self.layers = crs, transform, shape, layers


def terrain_grid(out=None) -> TerrainGrid:
    """The lower 48's terrain on HRRR's 3 km grid, from 3DEP (fetched once
    and kept in ``out``; held for the session). Pretrained models are
    trained and applied on it, so both see the same terrain."""
    import numpy as np

    from .downscale import _grid, curvature, slope_aspect
    key = ("grid", str(out))
    if key not in _TERRAIN:
        store = hrrr.Store(hrrr.default_out() if out is None else out)
        tr, w, h = _grid(CONUS_BBOX, hrrr.OUTPUT_CRS, hrrr.OUTPUT_RES)
        z = _dem_grid(CONUS_BBOX, hrrr.OUTPUT_CRS, tr, (h, w), store)
        slope, aspect = slope_aspect(z, tr.a)
        _TERRAIN[key] = TerrainGrid(hrrr.OUTPUT_CRS, tr, (h, w), {
            "elevation": z, "slope": slope, "aspect_sin": np.sin(aspect), "aspect_cos": np.cos(aspect),
            "curvature": curvature(z, tr.a, CURVATURE_RADIUS)})
    return _TERRAIN[key]


def model_elevation(res_deg, out=None):
    """The mean elevation of each cell of a ``res_deg`` latitude-longitude
    model grid, interpolated (bilinear) back onto :func:`terrain_grid`: the
    height a model's 2 m values belong to, the same way for every model."""
    from rasterio.transform import from_origin

    from .downscale import _onto
    key = ("model", float(res_deg), str(out))
    if key not in _TERRAIN:
        t = terrain_grid(out)
        w, s, e, n = CONUS_BBOX
        mtr = from_origin(w, n, res_deg, res_deg)
        mshape = (int(round((n - s) / res_deg)), int(round((e - w) / res_deg)))
        coarse = _onto(t.layers["elevation"], t.transform, t.crs, mtr, "EPSG:4326", mshape, "average")
        _TERRAIN[key] = _onto(coarse, mtr, "EPSG:4326", t.transform, t.crs, t.shape, "bilinear")
    return _TERRAIN[key]


def terrain_at(lons, lats, res_deg, out=None):
    """Terrain at points for a model of ``res_deg`` degrees: ``elevation``,
    ``model_elevation``, ``height_above_model``, ``slope``, ``aspect_sin``,
    ``aspect_cos`` and ``curvature``, interpolated from :func:`terrain_grid`.
    Points off it get NaN."""
    import pandas as pd
    from rasterio.warp import transform as warp
    t = terrain_grid(out)
    xs, ys = warp("EPSG:4326", t.crs, list(map(float, lons)), list(map(float, lats)))
    df = pd.DataFrame({name: hrrr._bilinear_at(a, t.transform, xs, ys) for name, a in t.layers.items()})
    df.insert(1, "model_elevation", hrrr._bilinear_at(model_elevation(res_deg, out), t.transform, xs, ys))
    df.insert(2, "height_above_model", df["elevation"] - df["model_elevation"])
    return df
