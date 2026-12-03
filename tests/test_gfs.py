"""georest.weather.gfs: NOAA's GFS (0.25 degree, global) as one COG per hour,
read from NOAA's public bucket by byte range like HRRR."""
import datetime
import math
import os

import numpy as np
import pytest

pytest.importorskip("rasterio")

from georest.weather import gfs, hrrr  # noqa: E402

D = datetime.datetime
MARSHALL = [-105.40, 39.88, -105.08, 40.06]


# ---------------------------------------------------------------- where the files are

def test_files_moved_into_atmos_at_the_v16_upgrade():
    assert gfs.grib_url(D(2021, 3, 22, 6), 0).endswith("/gfs.20210322/06/gfs.t06z.pgrb2.0p25.f000")
    assert gfs.grib_url(D(2021, 3, 22, 12), 3).endswith("/gfs.20210322/12/atmos/gfs.t12z.pgrb2.0p25.f003")
    assert gfs.grib_url(D(2024, 9, 26, 12), 120).endswith("/gfs.20240926/12/atmos/gfs.t12z.pgrb2.0p25.f120")


# ---------------------------------------------------------------- which run serves each hour

LATEST = D(2026, 12, 2, 12)


def test_past_hours_come_from_the_run_at_or_before_them():
    steps = gfs.plan(hrrr.valid_hours("2024-09-26T11:00", "2024-09-26T14:00"), LATEST)
    got = [(s["valid"].hour, s["run"].hour, s["fhour"], s["source"]) for s in steps]
    assert got == [(11, 6, 5, "forecast"), (12, 12, 0, "analysis"), (13, 12, 1, "forecast")]


def test_analyses_only_every_six_hours():
    steps = gfs.plan(hrrr.valid_hours("2024-09-26T00:00", "2024-09-27T00:00", 6), LATEST)
    assert [s["source"] for s in steps] == ["analysis"] * 4 and {s["fhour"] for s in steps} == {0}


def test_hours_ahead_come_from_the_newest_run():
    steps = gfs.plan(hrrr.valid_hours("2026-12-02T18:00", "2026-12-02T20:00"), LATEST)
    assert [(s["run"], s["fhour"]) for s in steps] == [(LATEST, 6), (LATEST, 7)]


def test_past_five_days_gfs_is_three_hourly_and_ends_at_sixteen():
    with pytest.raises(ValueError, match="hourStep=3"):
        gfs.plan(hrrr.valid_hours(LATEST + datetime.timedelta(hours=121), LATEST + datetime.timedelta(hours=122)),
                 LATEST)
    ok = gfs.plan([LATEST + datetime.timedelta(hours=123)], LATEST)
    assert ok[0]["fhour"] == 123
    with pytest.raises(ValueError, match="384"):
        gfs.plan([LATEST + datetime.timedelta(hours=387)], LATEST)


def test_hours_before_the_archive_raise():
    with pytest.raises(ValueError, match="2021-01-01"):
        gfs.plan([D(2020, 12, 31, 18)], LATEST)


def test_precipitation_is_not_offered_and_says_why():
    with pytest.raises(ValueError, match="precipitation"):
        gfs._expand(["precipitation"])
    assert gfs._expand("wind") == ["u", "v"]
    assert gfs._expand(["surface_height"]) == ["surface_height"]


# ---------------------------------------------------------------- one hour, on a fake GRIB2 in 0-360 longitudes

@pytest.fixture
def fake_noaa(monkeypatch, tmp_path):
    """NOAA's bucket for one hour: a real GRIB2 file on GFS's 0.25 degree grid
    in 0-360 longitudes (a window of it): TMP in kelvin, a west wind, the
    model's terrain."""
    import rasterio
    import rasterio.shutil
    from rasterio.transform import from_origin
    tr = from_origin(250.0 - 0.125, 45.0 + 0.125, 0.25, 0.25)  # 250..265 E, 45..30 N
    ny, nx = 61, 61
    lat = 45.0 - np.arange(ny) * 0.25
    fields = {("TMP", "2 m above ground"): (np.full((ny, nx), 273.15 + 10.0), "0 0", 103, 2),
              ("UGRD", "10 m above ground"): (np.full((ny, nx), 8.0), "2 2", 103, 10),
              ("VGRD", "10 m above ground"): (np.full((ny, nx), -3.0), "2 3", 103, 10),
              ("HGT", "surface"): (np.tile(lat[:, None] * 10.0, (1, nx)), "3 5", 1, 0)}
    grib, idx_lines = b"", []
    for k, ((var, level), (arr, param, surface, height)) in enumerate(fields.items()):
        tif, one = tmp_path / f"{var}.tif", tmp_path / f"{var}.grib2"
        with rasterio.open(tif, "w", driver="GTiff", width=nx, height=ny, count=1, dtype="float32",
                           crs="EPSG:4326", transform=tr) as d:
            d.write(arr[None].astype("float32"))
        rasterio.shutil.copy(tif, one, driver="GRIB", DATA_ENCODING="IEEE_FLOATING_POINT", DISCIPLINE=0,
                             PDS_PDTN=0,
                             PDS_TEMPLATE_ASSEMBLED_VALUES=f"{param} 2 0 96 0 0 1 0 {surface} 0 {height} 255 0 0",
                             INPUT_UNIT="K")
        idx_lines.append(f"{k + 1}:{len(grib)}:d=2024092612:{var}:{level}:anl:")
        grib += one.read_bytes()
    calls = []

    def get(url, byte_range=None):
        calls.append(url)
        if url.endswith(".idx"):
            return chr(10).join(idx_lines).encode()
        start, end = byte_range
        return grib[start:None if end is None else end + 1]

    monkeypatch.setattr(gfs, "_get", get)
    monkeypatch.setattr(gfs, "latest_run", lambda now: LATEST)
    return calls


def test_one_hour_is_converted_and_written_in_minus_180_to_180_longitudes(fake_noaa, tmp_path):
    import rasterio
    from rio_cogeo.cogeo import cog_validate
    files = gfs.getGFS(MARSHALL, "2024-09-26T12:00", "2024-09-26T13:00", ["temperature_2m", "wind", "surface_height"],
                       out=tmp_path / "out", verbose=False)
    (label, path), = files.items()
    assert label == "2024-09-26T12:00Z" and cog_validate(path, quiet=True)[0]
    with rasterio.open(path) as ds:
        assert ds.descriptions == ("temperature_2m", "u", "v", "surface_height")
        assert ds.crs.to_epsg() == 4326 and ds.res == (0.25, 0.25)
        w, s, e, n = ds.bounds
        assert w <= MARSHALL[0] and e >= MARSHALL[2] and s <= MARSHALL[1] and n >= MARSHALL[3]
        assert -180 <= w < 0  # western hemisphere, not 254.6 E
        t, u, v = (ds.read(i)[ds.height // 2, ds.width // 2] for i in (1, 2, 3))
        hgt = ds.read(4)
    assert t == pytest.approx(10.0, abs=1e-3)  # kelvin converted once
    assert (u, v) == (pytest.approx(8.0), pytest.approx(-3.0))  # already earth-relative: no rotation
    assert hgt[0, 0] > hgt[-1, 0]  # north at the top
    row = files.table.iloc[0]
    assert row["source"] == "analysis" and row["lead_hours"] == 0
    assert files.units == {"temperature_2m": "C", "u": "m/s", "v": "m/s", "surface_height": "m"}


def test_files_already_written_are_not_fetched_again(fake_noaa, tmp_path, monkeypatch):
    gfs.getGFS(MARSHALL, "2024-09-26T12:00", "2024-09-26T13:00", "wind", out=tmp_path / "out", verbose=False)
    monkeypatch.setattr(gfs, "_get", lambda *a, **k: pytest.fail("fetched a cached hour"))
    again = gfs.getGFS(MARSHALL, "2024-09-26T12:00", "2024-09-26T13:00", "wind", out=tmp_path / "out",
                       verbose=False)
    assert len(again) == 1 and os.path.exists(next(iter(again.values())))


def test_too_many_hours_says_how_to_ask_for_them(monkeypatch):
    monkeypatch.setattr(gfs, "latest_run", lambda now: pytest.fail("contacted NOAA before checking the window"))
    with pytest.raises(ValueError, match="max_hours=169"):
        gfs.getGFS(MARSHALL, "2024-09-20", "2024-09-27T01:00", verbose=False)


@pytest.mark.skipif(not os.environ.get("HRRR_LIVE"), reason="set HRRR_LIVE=1 to fetch from NOAA")
def test_one_live_analysis_over_the_marshall_fire(tmp_path):
    import rasterio
    files = gfs.getGFS(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", ["wind", "temperature_2m"],
                       out=tmp_path, verbose=False)
    with rasterio.open(next(iter(files.values()))) as ds:
        u, v, t = ds.read()
    speed = np.hypot(u, v)
    assert np.isfinite(speed).all() and speed.max() > 5  # the Marshall Fire wind event
    assert -15 < t.mean() < 25
