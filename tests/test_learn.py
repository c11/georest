"""georest.weather.learn: a model of HRRR from GFS, trained on pairs of the two
at the same hours (GFS analyses against HRRR analyses), scored on held-out
dates against GFS interpolated, and used to make HRRR-like files from GFS.

Offline, with stand-ins whose HRRR is a known function of GFS and the
terrain, so what the model should learn is known."""
import math

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("rasterio")

from georest.weather import (  # noqa: E402
    gfs,
    hrrr,
    learn,  # noqa: E402
)

REGION = [-105.6, 39.7, -104.9, 40.2]
LAPSE = -0.0065


def _hours(start, end, step):
    return hrrr.valid_hours(start, end, step)


@pytest.fixture
def stand_ins(monkeypatch, tmp_path):
    """GFS: a temperature that varies by hour and a west wind, on its 0.25
    degree grid, over model terrain rising to the north (linear, so bilinear
    interpolation reproduces it exactly). HRRR: GFS's temperature corrected
    by the lapse rate from GFS's terrain to the real (3DEP) elevation, plus
    1 C; its wind 20 % slower over high ground. Elevation: a ridge."""
    import rasterio
    from rasterio.transform import from_origin

    def elevation(lon, lat):
        return 1500 + 1500 * np.exp(-((lon + 105.25) / 0.12) ** 2)

    def gfs_height(lat):
        return 1800 + 800 * (lat - 39.7)

    def gfs_t(t):
        return 5 + 8 * math.sin(t.hour / 24 * 2 * math.pi) + (t.day % 5)

    def write(path, bands, arrays, crs, tr):
        with rasterio.open(path, "w", driver="GTiff", width=arrays[0].shape[1], height=arrays[0].shape[0],
                           count=len(bands), dtype="float32", crs=crs, transform=tr, nodata=float("nan")) as d:
            d.write(np.stack(arrays).astype("float32"))
            d.descriptions = tuple(bands)

    def get_gfs(region, start, end, variables=None, out=None, hourStep=1, max_hours=72, verbose=True, **k):
        bands = gfs._expand(variables)
        w, s, e, n = hrrr.bounds_of(region)
        x0, y1 = math.floor(w * 4) / 4 - 0.25, math.ceil(n * 4) / 4 + 0.25
        nx, ny = int(math.ceil((e - x0) * 4)) + 1, int(math.ceil((y1 - s) * 4)) + 1
        tr = from_origin(x0, y1, 0.25, 0.25)
        files, rows = hrrr.HRRRFiles(), []
        for t in _hours(start, end, hourStep):
            p = tmp_path / f"gfs_{t:%Y%m%d%H}_{'_'.join(bands)}.tif"
            lat = np.tile((y1 - 0.125 - 0.25 * np.arange(ny))[:, None], (1, nx))
            vals = {"temperature_2m": gfs_t(t), "u": 10.0, "v": 0.0, "surface_height": gfs_height(lat)}
            write(p, bands, [np.broadcast_to(vals[b], (ny, nx)) for b in bands], "EPSG:4326", tr)
            label = f"{t:%Y-%m-%dT%H:%M}Z"
            files[label] = str(p)
            rows.append({"label": label, "valid_time": t, "run_time": t, "lead_hours": 0, "source": "analysis",
                         "file": str(p), "name": p.name})
        files.table, files.bands = pd.DataFrame(rows), bands
        files.units = {b: gfs.VARIABLES[b]["units"] for b in bands}
        return files

    def get_hrrr(region, start, end, variables=None, out=None, hourStep=1, max_hours=72, verbose=True, **k):
        from rasterio.warp import transform as warp
        bands = hrrr._expand(variables)
        w, s, e, n = hrrr.bounds_of(region)
        tr, ny, nx = _hrrr_grid(region)
        cols, rows_ = np.meshgrid(np.arange(nx) + 0.5, np.arange(ny) + 0.5)
        xs, ys = tr * (cols.ravel(), rows_.ravel())
        lon, lat = (np.asarray(a).reshape(ny, nx) for a in warp(hrrr.OUTPUT_CRS, "EPSG:4326", xs, ys))
        z = elevation(lon, lat)
        files, rows = hrrr.HRRRFiles(), []
        for t in _hours(start, end, hourStep):
            p = tmp_path / f"hrrr_{t:%Y%m%d%H}_{'_'.join(bands)}.tif"
            vals = {"temperature_2m": gfs_t(t) + LAPSE * (z - gfs_height(lat)) + 1.0,
                    "u": 10.0 * np.where(z > 2200, 0.8, 1.0), "v": np.zeros_like(z)}
            write(p, bands, [np.broadcast_to(vals[b], z.shape) for b in bands], hrrr.OUTPUT_CRS, tr)
            label = f"{t:%Y-%m-%dT%H:%M}Z"
            files[label] = str(p)
            rows.append({"label": label, "valid_time": t, "run_time": t, "lead_hours": 0, "source": "analysis",
                         "file": str(p), "name": p.name})
        files.table, files.bands = pd.DataFrame(rows), bands
        files.units = {b: hrrr.VARIABLES[b]["units"] for b in bands}
        return files

    def dem_grid(bbox, crs, tr, shape, store):
        from rasterio.warp import transform as warp
        h, w = shape
        cols, rows_ = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = tr * (cols.ravel(), rows_.ravel())
        lon, lat = (np.asarray(a).reshape(h, w) for a in warp(crs, "EPSG:4326", xs, ys))
        return elevation(lon, lat)

    monkeypatch.setattr(gfs, "getGFS", get_gfs)
    monkeypatch.setattr(hrrr, "getHRRR", get_hrrr)
    monkeypatch.setattr(learn, "_dem_grid", dem_grid)
    return tmp_path


def _hrrr_grid(region):
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    w, s, e, n = transform_bounds("EPSG:4326", hrrr.OUTPUT_CRS, *region, densify_pts=21)
    x0, y1 = math.floor(w / 3000) * 3000 - 3000, math.ceil(n / 3000) * 3000 + 3000
    nx, ny = int(math.ceil((e - x0) / 3000)) + 1, int(math.ceil((y1 - s) / 3000)) + 1
    return from_origin(x0, y1, 3000, 3000), ny, nx


START, END = "2024-06-01", "2024-06-21"


def test_pairs_are_gfs_and_hrrr_at_the_same_analysis_hours(stand_ins):
    pairs = learn.training_pairs(REGION, START, END, "temperature_2m", out=str(stand_ins), verbose=False)
    times = sorted(pairs["valid_time"].unique())
    assert len(times) == 80 and all(pd.Timestamp(t).hour % 6 == 0 for t in times)
    for col in ("hrrr_temperature_2m", "gfs_temperature_2m", "gfs_surface_height", "elevation", "height_above_gfs",
                "slope", "aspect_sin", "aspect_cos", "curvature", "hour_sin", "hour_cos", "doy_sin", "doy_cos"):
        assert col in pairs.columns, col
    assert np.isfinite(pairs["hrrr_temperature_2m"]).all()


@pytest.mark.parametrize("method", ["regression", "random_forest", "boosted"])
def test_the_model_beats_gfs_interpolated_on_held_out_dates(stand_ins, method):
    model = learn.trainDownscaler(REGION, START, END, "temperature_2m", method=method, out=str(stand_ins),
                                  verbose=False)
    skill = model.skill.set_index("model")
    assert skill.loc["gfs_interpolated", "rmse"] > 1.0  # misses the terrain and the 1 C
    assert skill.loc[method, "rmse"] < 0.5 * skill.loc["gfs_interpolated", "rmse"]
    # held out by date: no hour is in both
    assert not set(model.train_times) & set(model.test_times)
    assert min(model.test_times) > max(model.train_times)


def test_regression_finds_the_lapse_rate(stand_ins):
    model = learn.trainDownscaler(REGION, START, END, "temperature_2m", method="regression", out=str(stand_ins),
                                  verbose=False)
    # HRRR here is exactly linear in the regression's terms: it should fit to the interpolation's noise
    assert model.skill.set_index("model").loc["regression", "rmse"] < 0.15
    coef = model.coefficients.set_index("feature")["coefficient"]
    assert coef["height_above_gfs"] == pytest.approx(LAPSE, abs=0.001)
    assert coef["gfs_temperature_2m"] == pytest.approx(1.0, abs=0.05)


def test_wind_learns_u_and_v(stand_ins):
    model = learn.trainDownscaler(REGION, START, END, "wind", method="random_forest", out=str(stand_ins),
                                  verbose=False, n_estimators=30)
    assert model.targets == ["u", "v"]
    skill = model.skill.set_index("model")
    assert skill.loc["random_forest", "rmse"] < skill.loc["gfs_interpolated", "rmse"]


def test_predict_writes_hrrr_like_files_from_gfs(stand_ins):
    import rasterio
    model = learn.trainDownscaler(REGION, START, END, "temperature_2m", method="regression", out=str(stand_ins),
                                  verbose=False)
    files = model.predict("2024-06-25T00:00", "2024-06-25T13:00", hourStep=6, verbose=False)
    assert len(files) == 3 and files.bands == ["temperature_2m"]
    with rasterio.open(next(iter(files.values()))) as d:
        a = d.read(1)
        assert d.res == (3000, 3000) and d.descriptions == ("temperature_2m",)
    assert np.isfinite(a).any()
    assert set(files.table.columns) >= {"label", "valid_time", "file", "method", "gfs_file"}


def test_an_unknown_method_names_the_choices(stand_ins):
    with pytest.raises(ValueError, match="regression.*random_forest"):
        learn.trainDownscaler(REGION, START, END, "temperature_2m", method="neural", out=str(stand_ins),
                              verbose=False)


def test_precipitation_cannot_be_learned_from_gfs_analyses():
    with pytest.raises(ValueError, match="precipitation"):
        learn.trainDownscaler(REGION, START, END, "precipitation", verbose=False)


def test_regression_needs_no_scikit_learn(stand_ins, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_sklearn(name, *a, **k):
        if name.startswith("sklearn"):
            raise ImportError("no sklearn here")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_sklearn)
    model = learn.trainDownscaler(REGION, START, END, "temperature_2m", method="regression", out=str(stand_ins),
                                  verbose=False)
    assert model.method == "regression"


def test_seasonal_terms_only_when_the_training_spans_the_seasons(stand_ins):
    short = learn.trainDownscaler(REGION, START, END, "temperature_2m", method="regression", out=str(stand_ins),
                                  verbose=False)
    assert "doy_sin" not in short.features and "doy_cos" not in short.features
    assert "hour_sin" in short.features  # the hour of day is fine in any window
    assert set(learn._time_terms(400)) >= {"doy_sin", "doy_cos"}


def test_elevation_is_fetched_once_then_read_from_the_cache(monkeypatch, tmp_path):
    import rasterio
    from rasterio.transform import from_origin
    calls = []

    def export(url, bbox, bbox_sr=4326, size=(512, 512), out_sr=None, image_format="tiff", pixel_type=None,
               interpolation=None, out_path=None, **k):
        calls.append(size)
        w, s, e, n = bbox
        with rasterio.open(out_path, "w", driver="GTiff", width=size[0], height=size[1], count=1, dtype="float32",
                           crs="EPSG:4326", transform=from_origin(w, n, (e - w) / size[0], (n - s) / size[1])) as d:
            d.write(np.full((1, size[1], size[0]), 2000.0, "float32"))
        return out_path
    import georest.esri.services as services
    monkeypatch.setattr(services, "exportImage", export)
    tr, ny, nx = _hrrr_grid(REGION)
    store = hrrr.Store(str(tmp_path))
    a = learn._dem_grid(REGION, hrrr.OUTPUT_CRS, tr, (ny, nx), store)
    b = learn._dem_grid(REGION, hrrr.OUTPUT_CRS, tr, (ny, nx), store)
    assert len(calls) == 1
    assert np.nanmean(a) == pytest.approx(2000.0) and np.array_equal(a, b, equal_nan=True)


# ---------------------------------------------------------------- terrain for pretrained models: one grid, the lower 48

@pytest.fixture
def conus_ridge(monkeypatch):
    """3DEP stand-in over the whole grid: a 1500 m plain with a north-south
    ridge 2000 m high along 105.5 W."""
    from rasterio.warp import transform as warp

    def dem_grid(bbox, crs, tr, shape, store):
        h, w = shape
        cols, rows_ = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = tr * (cols.ravel(), rows_.ravel())
        lon, _ = (np.asarray(a).reshape(h, w) for a in warp(crs, "EPSG:4326", xs, ys))
        return 1500 + 2000 * np.exp(-((lon + 105.5) / 0.15) ** 2)
    monkeypatch.setattr(learn, "_dem_grid", dem_grid)
    learn._TERRAIN.clear()


def test_the_terrain_grid_covers_the_lower_48_on_hrrrs_3km_grid(conus_ridge, tmp_path):
    t = learn.terrain_grid(out=str(tmp_path))
    assert t.transform.a == 3000 and t.crs == hrrr.OUTPUT_CRS
    for name in ("elevation", "slope", "aspect_sin", "aspect_cos", "curvature"):
        assert t.layers[name].shape == t.shape, name


def test_height_above_the_model_is_measured_from_the_models_own_cell_mean(conus_ridge, tmp_path):
    lons, lats = [-105.5, -100.0], [40.0, 40.0]  # the ridge crest, the plain
    coarse = learn.terrain_at(lons, lats, 0.25, out=str(tmp_path))
    fine = learn.terrain_at(lons, lats, 0.1, out=str(tmp_path))
    assert coarse.loc[0, "height_above_model"] > fine.loc[0, "height_above_model"] > 100  # a finer model sees more ridge
    assert abs(coarse.loc[1, "height_above_model"]) < 5 and abs(fine.loc[1, "height_above_model"]) < 5
    assert coarse.loc[0, "elevation"] == pytest.approx(3500, rel=0.05)


def test_points_off_the_grid_get_no_terrain(conus_ridge, tmp_path):
    df = learn.terrain_at([-105.5, 10.0], [40.0, 10.0], 0.25, out=str(tmp_path))
    assert np.isfinite(df.loc[0]).all() and df.loc[1, ["elevation", "height_above_model"]].isna().all()


def test_model_elevation_averages_the_terrain_so_its_mean_is_kept(monkeypatch, tmp_path):
    """Ridges one 0.25 degree cell apart, peaking on the cells' edges: a
    cell's center sits in a trough 1000 m below the cell's mean, so only
    averaging gets the mean right."""
    from rasterio.warp import transform as warp

    def ribs(bbox, crs, tr, shape, store):
        h, w = shape
        cols, rows_ = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        xs, ys = tr * (cols.ravel(), rows_.ravel())
        lon, _ = (np.asarray(a).reshape(h, w) for a in warp(crs, "EPSG:4326", xs, ys))
        return 1500 + 1000 * np.cos(2 * np.pi * (lon - learn.CONUS_BBOX[0]) / 0.25)
    monkeypatch.setattr(learn, "_dem_grid", ribs)
    learn._TERRAIN.clear()
    t = learn.terrain_grid(out=str(tmp_path))
    m = learn.model_elevation(0.25, out=str(tmp_path))
    ok = np.isfinite(m) & np.isfinite(t.layers["elevation"])
    assert ok.mean() > 0.7  # the Lambert grid's corners reach past the latitude-longitude box
    assert np.mean(m[ok]) == pytest.approx(np.mean(t.layers["elevation"][ok]), abs=50)
    learn._TERRAIN.clear()


def test_boosted_is_gradient_boosted_trees_one_per_target(stand_ins):
    from sklearn.ensemble import HistGradientBoostingRegressor
    model = learn.trainDownscaler(REGION, START, END, "wind", method="boosted", out=str(stand_ins), verbose=False)
    assert len(model.model) == 2 and all(isinstance(m, HistGradientBoostingRegressor) for m in model.model)
    assert "lat" in model.features  # place, as the forest has
