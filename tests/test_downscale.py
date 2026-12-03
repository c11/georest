"""georest.weather.downscale: coarse HRRR sharpened with the terrain, after
MicroMet (Liston & Elder 2006), as geeViz.weather does in Earth Engine; and
WindNinja as the other way to downscale wind.

The methods are tested on plain arrays (what each must do to a field over a
known piece of terrain), then end to end with stand-ins for NOAA and 3DEP.
"""
import math
import os

import numpy as np
import pytest

pytest.importorskip("rasterio")

from georest.weather import downscale as ds  # noqa: E402
from georest.weather import hrrr  # noqa: E402
from georest.weather import windninja as wn  # noqa: E402

RES = 100.0


def ridge(n=81, height=800.0, axis=1):
    """A north-south ridge (axis=1: elevation varies west to east) on a 1500 m plain."""
    x = np.linspace(-1, 1, n)
    prof = 1500 + height * np.exp(-(x / 0.25) ** 2)
    z = np.tile(prof, (n, 1)) if axis == 1 else np.tile(prof[:, None], (1, n))
    return z.astype("float64")


# ---------------------------------------------------------------- terrain

def test_slope_and_aspect_face_downhill():
    # rising to the east by 1 m per 100 m: faces west (270), slope atan(0.01)
    z = np.tile(np.arange(50) * 1.0, (50, 1))
    slope, aspect = ds.slope_aspect(z, RES)
    inner = (slice(2, -2), slice(2, -2))
    assert np.allclose(slope[inner], math.atan(0.01))
    assert np.allclose(np.degrees(aspect[inner]), 270)
    # rising to the north: faces south (180)
    _, aspect = ds.slope_aspect(np.tile(np.arange(50)[::-1, None] * 1.0, (1, 50)), RES)
    assert np.allclose(np.degrees(aspect[inner]), 180)


def test_curvature_is_positive_on_ridges_and_negative_in_valleys():
    z = ridge()
    c = ds.curvature(z, RES, radius=1000)
    mid = z.shape[0] // 2
    assert c[mid, mid] > 0  # the crest
    assert abs(c[mid, 5]) < 1  # flat plain far from it
    valley = 3000 - z
    assert ds.curvature(valley, RES, radius=1000)[mid, mid] < 0


def test_curvature_ignores_cells_with_no_elevation():
    z = ridge()
    holed = z.copy()
    holed[:, :10] = np.nan
    a = ds.curvature(z, RES, radius=1000)
    b = ds.curvature(holed, RES, radius=1000)
    mid = z.shape[0] // 2
    assert abs(a[mid, mid] - b[mid, mid]) < 1e-6  # far from the hole
    assert np.isnan(b[:, :10]).all()


# ---------------------------------------------------------------- wind (MicroMet)

def test_flat_terrain_leaves_the_wind_as_it_was():
    u = np.full((40, 40), 7.0)
    v = np.full((40, 40), -3.0)
    uu, vv = ds.micromet_wind(u, v, np.full((40, 40), 1600.0), RES)
    assert np.allclose(uu, u) and np.allclose(vv, v)


def test_a_west_wind_speeds_up_over_a_ridge_and_slows_in_its_lee_within_the_papers_bounds():
    z = ridge()
    u = np.full(z.shape, 10.0)  # from the west
    v = np.zeros(z.shape)
    uu, vv = ds.micromet_wind(u, v, z, RES)
    speed = np.hypot(uu, vv)
    mid = z.shape[0] // 2
    assert speed[mid, mid] > 10.5  # the crest
    windward, lee = speed[mid, mid - 12], speed[mid, mid + 12]
    assert windward > lee  # facing the wind against sheltered from it
    # W stays in [0.5, 1.5]: never more than half again, never under half
    assert np.nanmax(speed) <= 15.0 + 1e-6 and np.nanmin(speed) >= 5.0 - 1e-6
    # the flow turns by at most 0.25 rad (14.3 degrees)
    turn = np.abs(np.arctan2(vv, uu))
    assert np.nanmax(turn) <= 0.25 + 1e-6


def test_wind_along_a_ridge_is_not_sped_up_by_its_slope():
    z = ridge()
    u = np.zeros(z.shape)
    v = np.full(z.shape, 10.0)  # from the south, along the ridge
    uu, vv = ds.micromet_wind(u, v, z, RES, curvature_weight=0.0, slope_weight=1.0)
    assert np.allclose(np.hypot(uu, vv), 10.0, atol=0.05)


def test_rougher_ground_slows_the_wind():
    z = np.full((30, 30), 1600.0)
    u = np.full(z.shape, 10.0)
    v = np.zeros(z.shape)
    uu, _ = ds.micromet_wind(u, v, z, RES, z0=np.full(z.shape, 0.5))
    assert np.allclose(uu, 10.0 * math.log(10 / 0.5) / math.log(10 / 0.03))


# ---------------------------------------------------------------- temperature, dewpoint, precipitation

def test_temperature_cools_with_height_above_the_cell_mean():
    t = np.full((10, 10), 5.0)
    dz = np.linspace(-500, 500, 100).reshape(10, 10)
    out = ds.lapse(t, dz, ds.DEFAULT_LAPSE_RATE)
    assert np.allclose(out, 5.0 - 0.0065 * dz)


def test_rain_rises_with_height_never_goes_negative_and_stays_under_its_cap():
    p = np.full((3, 3), 2.0)
    dz = np.array([[-1000, 0, 1000], [0, 0, 0], [5000, -5000, 0]], float)
    out = ds.orographic(p, dz, ds.DEFAULT_PRECIP_CHI, max_ratio=5.0)
    assert out[0, 2] > 2.0 > out[0, 0]
    assert np.isclose(out[0, 2] * out[0, 0], 4.0)  # reciprocal up and down
    assert (out >= 0).all()
    assert out[2, 0] <= 10.0 + 1e-9 and out[2, 1] >= 2.0 / 5.0 - 1e-9  # past the pole, clamped
    assert (ds.orographic(np.zeros((3, 3)), dz, ds.DEFAULT_PRECIP_CHI) == 0).all()


def test_the_rates_are_geevizs():
    assert ds.DEFAULT_LAPSE_RATE == -0.0065
    assert ds.DEFAULT_DEWPOINT_LAPSE_RATE == -0.0020
    assert ds.DEFAULT_PRECIP_CHI == 3.0e-4


# ---------------------------------------------------------------- end to end, with stand-ins

@pytest.fixture
def stand_ins(monkeypatch, tmp_path):
    """HRRR: 10 m/s west wind, 5 C, 0 C dewpoint, 2 mm/hr on its grid; 3DEP:
    a north-south ridge on a 1500 m plain."""
    import pandas as pd
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    calls = {"hrrr": [], "dem": 0}
    values = {"u": 10.0, "v": 0.0, "temperature_2m": 5.0, "dewpoint_2m": 0.0, "precipitation": 2.0}

    def get_hrrr(region, start, end, variables=None, out=None, hourStep=1, max_hours=72, verbose=True, **k):
        calls["hrrr"].append(list(variables))
        bands = ["u", "v"] if variables == ["wind"] else list(variables)
        store = hrrr.Store(out)
        w, s, e, n = transform_bounds("EPSG:4326", hrrr.OUTPUT_CRS, *region, densify_pts=21)
        x0, y1 = math.floor(w / 3000) * 3000, math.ceil(n / 3000) * 3000
        nx, ny = int(math.ceil((e - x0) / 3000)), int(math.ceil((y1 - s) / 3000))
        files, rows = hrrr.HRRRFiles(), []
        for t in hrrr.valid_hours(start, end, hourStep):
            step = {"run": t, "fhour": 0, "precip_run": t, "precip_fhour": 1}
            name = hrrr.file_name(step, bands, hrrr.bounds_of(region))
            if not store.exists(name):
                tmp = tmp_path / "hrrr.tif"
                with rasterio.open(tmp, "w", driver="GTiff", width=nx, height=ny, count=len(bands), dtype="float32",
                                   crs=hrrr.OUTPUT_CRS, transform=from_origin(x0, y1, 3000, 3000)) as d:
                    d.write(np.stack([np.full((ny, nx), values[b]) for b in bands]).astype("float32"))
                    d.descriptions = tuple(bands)
                store.put(tmp, name)
            label = f"{t:%Y-%m-%dT%H:%M}Z"
            files[label] = store.path(name)
            rows.append({"label": label, "valid_time": t, "run_time": t, "lead_hours": 0, "source": "analysis",
                         "file": files[label], "name": name})
        files.table = pd.DataFrame(rows)
        files.units = {b: hrrr.VARIABLES[b]["units"] for b in bands}
        files.bands = bands
        return files

    def dem(bbox, crs, store, tmp):
        calls["dem"] += 1
        w, s, e, n = transform_bounds("EPSG:4326", crs, *bbox, densify_pts=21)
        nx, ny = int((e - w) // 30) + 1, int((n - s) // 30) + 1
        xs = np.linspace(-1, 1, nx)
        z = np.tile(1500 + 800 * np.exp(-(xs / 0.25) ** 2), (ny, 1)).astype("float32")
        p = os.path.join(tmp, "dem.tif")
        with rasterio.open(p, "w", driver="GTiff", width=nx, height=ny, count=1, dtype="float32", crs=crs,
                           transform=from_origin(w, n, 30, 30)) as d:
            d.write(z[None])
        return p

    monkeypatch.setattr(hrrr, "getHRRR", get_hrrr)
    monkeypatch.setattr(wn, "_dem", dem)
    return calls


REGION = [-105.40, 39.88, -105.08, 40.06]


def _read(path):
    import rasterio
    with rasterio.open(path) as d:
        return d.read(), list(d.descriptions), d.res


def test_downscaled_temperature_is_a_cog_per_hour_cooler_on_the_ridge(stand_ins, tmp_path):
    out = ds.downscaleTemperature(REGION, "2021-12-30T18:00", "2021-12-30T20:00", out=str(tmp_path), verbose=False)
    assert stand_ins["hrrr"] == [["temperature_2m"]]
    assert len(out) == 2 and out.bands == ["temperature_2m"] and out.units == {"temperature_2m": "C"}
    a, names, res = _read(next(iter(out.values())))
    assert names == ["temperature_2m"] and np.isclose(res[0], 100)
    t = a[0]
    mid = t.shape[0] // 2
    crest = np.nanargmin(t[mid])
    assert abs(crest - t.shape[1] / 2) < t.shape[1] * 0.05  # coldest on the ridge line
    assert np.nanmin(t) < 5.0 < np.nanmax(t)  # cooler up high, warmer down low than the cell value
    assert set(out.table.columns) >= {"label", "valid_time", "file", "method", "resolution", "hrrr_file"}


def test_dewpoint_uses_its_shallower_rate(stand_ins, tmp_path):
    t = ds.downscaleTemperature(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), verbose=False)
    d = ds.downscaleDewpoint(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), verbose=False)
    tt, dd = _read(next(iter(t.values())))[0][0], _read(next(iter(d.values())))[0][0]
    span_t, span_d = np.nanmax(tt) - np.nanmin(tt), np.nanmax(dd) - np.nanmin(dd)
    assert np.isclose(span_d / span_t, 0.0020 / 0.0065, rtol=0.02)


def test_downscaled_rain_is_heavier_on_the_ridge(stand_ins, tmp_path):
    out = ds.downscalePrecipitation(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path),
                                    verbose=False)
    p = _read(next(iter(out.values())))[0][0]
    assert np.nanmax(p) > 2.0 > np.nanmin(p) >= 0


def test_downscaled_wind_is_u_and_v_faster_on_the_crest(stand_ins, tmp_path):
    out = ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), verbose=False)
    assert stand_ins["hrrr"] == [["wind"]] and out.bands == ["u", "v"]
    a, names, _ = _read(next(iter(out.values())))
    assert names == ["u", "v"]
    speed = np.hypot(a[0], a[1])
    mid = speed.shape[0] // 2
    assert np.nanmax(speed[mid]) > 10.5 and np.nanmax(speed) <= 15.0 + 1e-4


def test_hours_already_downscaled_are_read_not_redone(stand_ins, tmp_path, monkeypatch):
    ds.downscaleTemperature(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), verbose=False)

    def boom(*a, **k):
        raise AssertionError("downscaled again")
    monkeypatch.setattr(ds, "_downscale_hour", boom)
    again = ds.downscaleTemperature(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path),
                                    verbose=False)
    assert len(again) == 1
    # a different lapse rate is a different file
    with pytest.raises(AssertionError, match="downscaled again"):
        ds.downscaleTemperature(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path),
                                lapse_rate=-0.004, verbose=False)


def test_windninja_is_the_other_way_to_downscale_wind(monkeypatch):
    asked = {}

    def get_windninja(region, start, end, **k):
        asked.update(region=region, start=start, end=end, **k)
        return "windninja files"
    monkeypatch.setattr(wn, "getWindNinja", get_windninja)
    got = ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", method="windninja", resolution=50,
                           vegetation="trees", verbose=False)
    assert got == "windninja files"
    assert asked["resolution"] == 50 and asked["vegetation"] == "trees" and asked["region"] == REGION


def test_an_unknown_method_or_a_windninja_setting_on_micromet_is_refused(stand_ins, tmp_path):
    with pytest.raises(ValueError, match="micromet.*windninja"):
        ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", method="magic", verbose=False)
    with pytest.raises(TypeError, match="vegetation"):
        ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", vegetation="trees", out=str(tmp_path),
                         verbose=False)


def test_too_many_hours_says_how_to_ask_for_them(stand_ins, tmp_path):
    with pytest.raises(ValueError, match="max_hours=48"):
        ds.downscaleTemperature(REGION, "2021-12-01", "2021-12-03", out=str(tmp_path), max_hours=24,
                                verbose=False)


# ---------------------------------------------------------------- terrain only: shelter, roughness, sun

def test_shelter_is_positive_behind_a_ridge_and_negative_on_an_exposed_crest():
    z = ridge()
    mid = z.shape[0] // 2
    west = 270.0  # from the west: the upwind side is west of each cell
    sx = ds.shelter_index(z, RES, np.full(z.shape, math.radians(west)), dmax=600)
    assert sx[mid, mid + 6] > 0.05  # in the lee, the ridge rises upwind
    assert sx[mid, mid] < 0  # the crest: the ground falls away upwind
    assert np.allclose(ds.shelter_index(np.full((30, 30), 1500.0), RES, 0.0, dmax=600)[5:-5, 5:-5], 0)


def test_shelter_slows_the_lee_and_keeps_speed_within_half_to_one_and_a_half():
    z = ridge()
    u, v = np.full(z.shape, 10.0), np.zeros(z.shape)
    mid = z.shape[0] // 2
    plain_u, _ = ds.micromet_wind(u, v, z, RES)
    shel_u, shel_v = ds.micromet_wind(u, v, z, RES, shelter_weight=1.0, shelter_distance=600)
    assert shel_u[mid, mid + 6] < plain_u[mid, mid + 6]
    speed = np.hypot(shel_u, shel_v)
    assert np.nanmax(speed) <= 15 + 1e-6 and np.nanmin(speed) >= 5 - 1e-6


def test_land_cover_becomes_roughness_lengths():
    classes = np.array([[1, 2, 5], [7, 8, 11]], "uint8")
    z0 = ds.landcover_z0(classes)
    assert z0[0, 0] < z0[1, 1] < z0[0, 2] < z0[1, 0] <= z0[0, 1]  # water < bare < crops < built <= trees
    assert np.isclose(ds.landcover_z0(np.array([[10]], "uint8"))[0, 0], ds.Z0_REF)  # clouds: the reference


def test_downscaled_wind_can_take_roughness_from_land_cover(stand_ins, tmp_path, monkeypatch):
    seen = {}

    def trees(bbox, crs, tr, shape, year=None):
        seen["shape"] = shape
        return np.full(shape, 2, "uint8")  # forest everywhere
    monkeypatch.setattr(ds, "_landcover_classes", trees)
    plain = ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), verbose=False)
    rough = ds.downscaleWind(REGION, "2021-12-30T18:00", "2021-12-30T19:00", out=str(tmp_path), z0="landcover",
                             verbose=False)
    a, b = _read(next(iter(plain.values())))[0], _read(next(iter(rough.values())))[0]
    assert seen["shape"] == a.shape[1:]
    assert np.nanmean(np.hypot(b[0], b[1])) < 0.8 * np.nanmean(np.hypot(a[0], a[1]))  # a forest slows it


def test_the_sun_is_overhead_at_the_solstice_on_the_tropic_at_noon():
    zen, az = ds.solar_position(datetime_utc(2024, 6, 20, 12), 0.0, 23.44)
    assert math.degrees(float(zen)) < 1.5
    zen, az = ds.solar_position(datetime_utc(2024, 6, 20, 6), 0.0, 40.0)  # morning: in the east
    assert 45 < math.degrees(float(az)) < 90
    zen, _ = ds.solar_position(datetime_utc(2024, 12, 21, 0), 0.0, 40.0)  # midnight: down
    assert math.degrees(float(zen)) > 90


def datetime_utc(*a):
    import datetime
    return datetime.datetime(*a)


def test_south_slopes_get_more_sun_than_flat_ground_at_a_northern_noon():
    zen, az = ds.solar_position(datetime_utc(2024, 12, 21, 12), 0.0, 40.0)
    south = ds.illumination(math.radians(30), math.radians(180), zen, az)
    north = ds.illumination(math.radians(30), 0.0, zen, az)
    flat = ds.illumination(0.0, 0.0, zen, az)
    assert south > flat > north >= 0
    night_zen, night_az = ds.solar_position(datetime_utc(2024, 12, 21, 0), 0.0, 40.0)
    assert ds.illumination(math.radians(30), math.radians(180), night_zen, night_az) == 0


def test_solar_warming_warms_sunny_slopes_by_day_only(stand_ins, tmp_path):
    # 9:00 MST: the sun in the southeast lights the north-south ridge's east face (at noon it is due
    # south and lights both faces alike)
    day = ds.downscaleTemperature(REGION, "2021-12-30T16:00", "2021-12-30T17:00", out=str(tmp_path),
                                  solar_weight=3.0, verbose=False)
    flat_day = ds.downscaleTemperature(REGION, "2021-12-30T16:00", "2021-12-30T17:00", out=str(tmp_path),
                                       verbose=False)
    night = ds.downscaleTemperature(REGION, "2021-12-30T07:00", "2021-12-30T08:00", out=str(tmp_path),
                                    solar_weight=3.0, verbose=False)
    flat_night = ds.downscaleTemperature(REGION, "2021-12-30T07:00", "2021-12-30T08:00", out=str(tmp_path),
                                         verbose=False)
    d = _read(next(iter(day.values())))[0][0] - _read(next(iter(flat_day.values())))[0][0]
    n = _read(next(iter(night.values())))[0][0] - _read(next(iter(flat_night.values())))[0][0]
    assert np.nanmax(np.abs(d)) > 0.2  # the ridge's sides differ by day
    mid = d.shape[0] // 2
    east_face, west_face = d[mid, d.shape[1] // 2 + 10], d[mid, d.shape[1] // 2 - 10]
    assert east_face > 0 > west_face
    assert np.nanmax(np.abs(n)) < 1e-6  # nothing at night
