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
``"boosted"``
    Gradient-boosted regression trees on the same terms (scikit-learn's
    histogram gradient boosting, the algorithm of LightGBM and close kin of
    XGBoost): trees fitted one after another, each to what the last left
    unexplained. Usually the most accurate of the three on tables like
    these; like the forest, it cannot extrapolate.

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

METHODS = ("regression", "random_forest", "boosted")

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
        if self.method == "boosted":
            return np.column_stack([m.predict(X) for m in self.model])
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
        method: ``"regression"``, ``"random_forest"`` or ``"boosted"``.
        test_fraction: The share of hours held out, the latest ones (by
            date, so the score is on days the model never saw).
        out: Where HRRR, GFS and elevation are kept (as for ``getHRRR``).
        verbose: Print progress and the skill table.
        **forest: scikit-learn settings: ``RandomForestRegressor``'s for
            the forest (default ``n_estimators=100, min_samples_leaf=5``),
            ``HistGradientBoostingRegressor``'s for boosted trees (default
            ``max_iter=300, learning_rate=0.1, max_leaf_nodes=31``).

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
        raise ValueError(f"method is regression, random_forest or boosted; got {method!r}.")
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
    features = gfs_cols + TERRAIN_TERMS + _time_terms(span_days) + (FOREST_EXTRA if method != "regression" else [])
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
    elif method == "boosted":
        from sklearn.ensemble import HistGradientBoostingRegressor
        settings = {"max_iter": 300, "learning_rate": 0.1, "max_leaf_nodes": 31, "min_samples_leaf": 20,
                    "early_stopping": False, "random_state": 0, **forest}
        model = [HistGradientBoostingRegressor(**settings).fit(X, Y[:, j]) for j in range(Y.shape[1])]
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


# ---------------------------------------------------------------- pretrained models: fitted on pairs at points

#: The input models pretrained downscalers exist for, and their grid (degrees).
PRETRAINED_INPUTS = {"gfs": 0.25, "euro": 0.25, "wn": 0.1}
#: What each learns (HRRR's bands).
PRETRAINED_VARIABLES = {"temperature_2m": ["temperature_2m"], "dewpoint_2m": ["dewpoint_2m"], "wind": ["u", "v"]}
#: The input model's values every model sees, and what is derived from them.
INPUT_TERMS = ["t2m", "td2m", "u", "v", "speed"]
POINT_TERRAIN = ["height_above_model", "slope", "aspect_sin", "aspect_cos", "curvature"]
TIME_TERMS = ["solar_hour_sin", "solar_hour_cos", "doy_sin", "doy_cos"]
FOREST_TERMS = ["lead_hours", "lat", "lon", "elevation"]
_INPUT_FOR = {"temperature_2m": ["t2m"], "dewpoint_2m": ["td2m"], "wind": ["u", "v"]}
FORMAT = "georest-pretrained-1"


def _with_derived(df):
    """``df`` plus speed and the time terms (solar hour from the valid time
    and longitude, day of year)."""
    import numpy as np
    import pandas as pd
    out = df.copy()
    out["speed"] = np.hypot(out["u"], out["v"])
    t = pd.to_datetime(out["valid_time"])
    solar = (t.dt.hour + t.dt.minute / 60 + out["lon"] / 15) % 24
    out["solar_hour_sin"], out["solar_hour_cos"] = np.sin(2 * np.pi * solar / 24), np.cos(2 * np.pi * solar / 24)
    doy = t.dt.dayofyear
    out["doy_sin"], out["doy_cos"] = np.sin(2 * np.pi * doy / 365.25), np.cos(2 * np.pi * doy / 365.25)
    return out


class _Forest:
    """A random forest as numpy arrays: every tree's nodes in one set of
    arrays (``left``, ``right``, ``feature``, ``threshold``, ``value``) and
    each tree's root. Predicts without scikit-learn, and saves and loads
    without pickle."""

    def __init__(self, left, right, feature, threshold, value, roots, combine="mean", baseline=None):
        import numpy as np
        self.left, self.right = np.asarray(left), np.asarray(right)
        self.feature, self.threshold = np.asarray(feature), np.asarray(threshold)
        self.value, self.roots = np.asarray(value), np.asarray(roots)
        self.combine = str(combine)  # "mean" (a forest) or "sum" (boosted trees, on a baseline)
        self.baseline = np.zeros(self.value.shape[1]) if baseline is None else np.asarray(baseline, "float64")

    @classmethod
    def from_sklearn(cls, forest):
        import numpy as np
        parts, offset, roots = [], 0, []
        for est in forest.estimators_:
            t = est.tree_
            n = t.node_count
            left = np.where(t.children_left >= 0, t.children_left + offset, -1)
            right = np.where(t.children_right >= 0, t.children_right + offset, -1)
            parts.append((left, right, t.feature, t.threshold, t.value[:, :, 0]))
            roots.append(offset)
            offset += n
        cat = [np.concatenate([p[i] for p in parts]) for i in range(5)]
        return cls(*cat, roots)

    @classmethod
    def from_boosted(cls, models):
        """Boosted trees, one scikit-learn HistGradientBoostingRegressor per
        target: every tree's leaves add to its own target's column."""
        import numpy as np
        parts, offset, roots = [], 0, []
        n = len(models)
        for j, m in enumerate(models):
            for iteration in m._predictors:
                for tree in iteration:
                    nodes = tree.nodes
                    leaf = nodes["is_leaf"].astype(bool)
                    left = np.where(leaf, -1, nodes["left"].astype(np.int64) + offset)
                    right = np.where(leaf, -1, nodes["right"].astype(np.int64) + offset)
                    value = np.zeros((len(nodes), n))
                    value[:, j] = nodes["value"]
                    parts.append((left, right, nodes["feature_idx"].astype(np.int64),
                                  nodes["num_threshold"].astype("float64"), value))
                    roots.append(offset)
                    offset += len(nodes)
        cat = [np.concatenate([p[i] for p in parts]) for i in range(5)]
        baseline = [float(np.ravel(m._baseline_prediction)[0]) for m in models]
        return cls(*cat, roots, combine="sum", baseline=baseline)

    def predict(self, X):
        import numpy as np
        X = np.asarray(X, "float64")
        total = np.zeros((len(X), self.value.shape[1]))
        rows = np.arange(len(X))
        for root in self.roots:
            node = np.full(len(X), root)
            while True:
                f = self.feature[node]
                inner = self.left[node] >= 0
                if not inner.any():
                    break
                go_left = X[rows, np.where(inner, f, 0)] <= self.threshold[node]
                node = np.where(inner, np.where(go_left, self.left[node], self.right[node]), node)
            total += self.value[node]
        if self.combine == "sum":
            return total + self.baseline
        return total / len(self.roots)


class PretrainedModel:
    """A downscaler fitted on pairs at points (:func:`fit_pretrained`): HRRR
    from one input model (``input``), for one ``variable``.

    ``method`` is ``"regression"`` (one least-squares fit per lead time,
    the way model output statistics are fitted; leads between them use the
    nearest), ``"random_forest"`` or ``"boosted"`` (gradient-boosted
    trees); for the trees, lead is an input. ``skill`` holds its
    scores on held-out months and regions against the input itself.
    """

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def design(self, df):
        """The model's input matrix for a pairs-like table."""
        import numpy as np
        d = _with_derived(df)
        return np.column_stack([d[f].to_numpy("float64") for f in self.features])

    def coefficients(self, lead):
        """The regression's coefficients at ``lead`` hours, as a table."""
        import pandas as pd
        coef = self.leads[self._nearest(lead)]
        return pd.DataFrame([{"feature": f, **{t: coef[i][j] for j, t in enumerate(self.targets)},
                              "coefficient": coef[i][0]}
                             for i, f in enumerate(["intercept"] + self.features)])

    def _nearest(self, lead):
        return min(self.leads, key=lambda k: (abs(k - lead), k))

    def predict(self, df):
        """HRRR's values (one column per target) for a pairs-like table:
        the input model's ``t2m``, ``td2m``, ``u``, ``v`` with
        ``lead_hours``, ``valid_time``, ``lon``, ``lat`` and the terrain
        (:func:`terrain_at`)."""
        import numpy as np
        X = self.design(df)
        if self.method != "regression":
            return self.forest.predict(X)
        out = np.full((len(X), len(self.targets)), np.nan)
        leads = df["lead_hours"].to_numpy()
        for lead in np.unique(leads):
            rows = leads == lead
            coef = np.asarray(self.leads[self._nearest(lead)])
            out[rows] = np.column_stack([np.ones(rows.sum()), X[rows]]) @ coef
        return out

    def save(self, path):
        """Save as JSON (regression) or numpy arrays (forest); returns the path."""
        import json
        import pathlib

        import numpy as np
        path = pathlib.Path(path)
        meta = {"format": FORMAT, "input": self.input, "variable": self.variable, "method": self.method,
                "targets": self.targets, "features": self.features, "trained": self.trained,
                "skill": self.skill.to_dict("records")}
        if self.method == "regression":
            path = path.with_suffix(".json")
            meta["leads"] = {str(k): v for k, v in self.leads.items()}
            path.write_text(json.dumps(meta, indent=1), encoding="utf-8")
        else:
            path = path.with_suffix(".npz")
            f = self.forest
            np.savez_compressed(path, left=f.left, right=f.right, feature=f.feature, threshold=f.threshold,
                                value=f.value, roots=f.roots, combine=np.array(f.combine), baseline=f.baseline,
                                meta=np.array(json.dumps(meta)))
        return path

    @classmethod
    def load(cls, path):
        """A model saved by :meth:`save` (no pickle is read)."""
        import json
        import pathlib

        import numpy as np
        import pandas as pd
        path = pathlib.Path(path)
        if path.suffix == ".json":
            meta = json.loads(path.read_text(encoding="utf-8"))
            extra = {"leads": {int(k): v for k, v in meta.pop("leads").items()}}
        else:
            with np.load(path, allow_pickle=False) as z:
                meta = json.loads(str(z["meta"]))
                extra = {"forest": _Forest(z["left"], z["right"], z["feature"], z["threshold"], z["value"],
                                           z["roots"], str(z["combine"]) if "combine" in z.files else "mean",
                                           z["baseline"] if "baseline" in z.files else None)}
        if meta.get("format") != FORMAT:
            raise ValueError(f"{path} is not a georest pretrained model ({FORMAT}).")
        meta["skill"] = pd.DataFrame(meta["skill"])
        return cls(**meta, **extra)


def _holdouts(table):
    """(name, held-out rows) for the two ways a model is scored: whole
    months it never saw (every fifth month from the third, else the last)
    and a band of longitudes (the middle fifth of the points)."""
    import numpy as np
    import pandas as pd
    month = pd.to_datetime(table["valid_time"]).dt.to_period("M")
    months = sorted(month.unique())
    held = months[2::5] or months[-1:]
    lon_by_point = table.groupby("point")["lon"].first()
    lo, hi = np.quantile(lon_by_point, [0.4, 0.6])
    band = table["lon"].between(lo, hi)
    return [("months", month.isin(held).to_numpy()), ("regions", band.to_numpy())]


def _fit(table, features, targets, method, forest_kw):
    import numpy as np
    d = _with_derived(table)
    X = np.column_stack([d[f].to_numpy("float64") for f in features])
    Y = table[[f"hrrr_{t}" for t in targets]].to_numpy("float64")
    ok = np.isfinite(X).all(axis=1) & np.isfinite(Y).all(axis=1)
    X, Y, leads = X[ok], Y[ok], table["lead_hours"].to_numpy()[ok]
    if method == "regression":
        fits = {}
        for lead in sorted(np.unique(leads)):
            rows = leads == lead
            coef, *_ = np.linalg.lstsq(np.column_stack([np.ones(rows.sum()), X[rows]]), Y[rows], rcond=None)
            fits[int(lead)] = coef.tolist()
        return {"leads": fits}
    if method == "boosted":
        from sklearn.ensemble import HistGradientBoostingRegressor
        settings = {"max_iter": 300, "learning_rate": 0.1, "max_leaf_nodes": 31, "min_samples_leaf": 20,
                    "early_stopping": False, "random_state": 0, **forest_kw}
        models = [HistGradientBoostingRegressor(**settings).fit(X, Y[:, j]) for j in range(Y.shape[1])]
        return {"forest": _Forest.from_boosted(models), "_sklearn": models}
    from sklearn.ensemble import RandomForestRegressor
    settings = {"n_estimators": 50, "min_samples_leaf": 20, "max_depth": 18, "n_jobs": -1, "random_state": 0,
                **forest_kw}
    rf = RandomForestRegressor(**settings).fit(X, Y if len(targets) > 1 else Y.ravel())
    return {"forest": _Forest.from_sklearn(rf), "_sklearn": rf}


def fit_pretrained(table, input, variable, method="regression", **forest) -> PretrainedModel:
    """Fit a pretrained downscaler on a table of pairs at points.

    ``table`` has one row per point, valid time and lead: ``point``,
    ``lon``, ``lat``, ``valid_time``, ``lead_hours``, the input model's
    ``t2m``, ``td2m``, ``u``, ``v`` (C and m/s), the terrain
    (:func:`terrain_at`) and HRRR's ``hrrr_<band>`` (the targets). The
    model is scored first on held-out months and on a held-out band of
    longitudes, against the input itself, then refitted on everything.
    """
    import numpy as np
    import pandas as pd
    if input not in PRETRAINED_INPUTS:
        raise ValueError(f"input is one of {', '.join(PRETRAINED_INPUTS)}; got {input!r}.")
    if variable not in PRETRAINED_VARIABLES:
        raise ValueError(f"variable is one of {', '.join(PRETRAINED_VARIABLES)}; got {variable!r}.")
    if method not in METHODS:
        raise ValueError(f"method is regression, random_forest or boosted; got {method!r}.")
    targets = PRETRAINED_VARIABLES[variable]
    features = INPUT_TERMS + POINT_TERRAIN + TIME_TERMS + (FOREST_TERMS if method != "regression" else [])
    rows = []
    for name, held in _holdouts(table):
        part = PretrainedModel(input=input, variable=variable, method=method, targets=targets, features=features,
                               **_fit(table[~held], features, targets, method, forest))
        test = table[held]
        truth = test[[f"hrrr_{t}" for t in targets]].to_numpy("float64")
        base = test[_INPUT_FOR[variable]].to_numpy("float64")
        guess = part.predict(test)
        for lead in sorted(test["lead_hours"].unique()):
            at = (test["lead_hours"] == lead).to_numpy()
            for label, yhat in (("input", base), (method, guess)):
                err = (yhat[at] - truth[at]).ravel()
                err = err[np.isfinite(err)]
                rows.append({"held_out": name, "model": label, "lead_hours": int(lead),
                             "rmse": float(np.sqrt((err ** 2).mean())), "bias": float(err.mean()), "n": int(at.sum())})
    times = pd.to_datetime(table["valid_time"])
    return PretrainedModel(input=input, variable=variable, method=method, targets=targets, features=features,
                           skill=pd.DataFrame(rows),
                           trained={"from": f"{times.min():%Y-%m-%d}", "to": f"{times.max():%Y-%m-%d}",
                                    "points": int(table["point"].nunique()), "rows": int(len(table))},
                           **_fit(table, features, targets, method, forest))
