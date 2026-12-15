"""georest.weather.windninja: HRRR winds downscaled over terrain by WindNinja.

Offline tests need no WindNinja and no network: HRRR, the 3DEP elevation and
WindNinja's process are stood in for, so what is tested is the wiring between
them. The live test (HRRR_LIVE=1, with WindNinja installed) runs one hour of
the Marshall Fire.
"""
from __future__ import annotations

import math
import os

import numpy as np
import pytest

pytest.importorskip("rasterio")

from georest.weather import hrrr  # noqa: E402
from georest.weather import windninja as wn  # noqa: E402

MARSHALL = [-105.40, 39.88, -105.08, 40.06]
LIVE = os.environ.get("HRRR_LIVE", "").lower() in ("1", "true", "yes", "on")


def test_the_domain_grid_is_centered_on_the_region_so_grid_north_is_true_north():
    from rasterio.warp import transform
    crs = wn.domain_crs(MARSHALL)
    assert "+proj=tmerc" in crs and "+datum=WGS84" in crs
    # a point 20 km east of center: grid north and true north within 0.25 degrees
    lon0, lat0 = (MARSHALL[0] + MARSHALL[2]) / 2, (MARSHALL[1] + MARSHALL[3]) / 2
    (x0,), (y0,) = transform("EPSG:4326", crs, [lon0 + 0.23], [lat0])
    (x1,), (y1,) = transform("EPSG:4326", crs, [lon0 + 0.23], [lat0 + 0.05])
    assert abs(math.degrees(math.atan2(x1 - x0, y1 - y0))) < 0.25


@pytest.mark.parametrize("u,v,frm", [(10, 0, 270), (0, 10, 180), (-10, 0, 90), (0, -10, 0), (5, 5, 225)])
def test_direction_is_where_the_wind_comes_from(u, v, frm):
    speed, direction = wn.speed_direction(np.array([u], float), np.array([v], float))
    assert speed[0] == pytest.approx(math.hypot(u, v))
    assert direction[0] % 360 == pytest.approx(frm)


def test_speed_and_direction_round_trip_to_u_and_v():
    rng = np.random.default_rng(0)
    u, v = rng.normal(0, 8, 50), rng.normal(0, 8, 50)
    s, d = wn.speed_direction(u, v)
    u2, v2 = wn.uv(s, d)
    assert np.allclose(u, u2) and np.allclose(v, v2)


def test_a_domain_too_big_for_the_resolution_raises_and_says_what_to_do():
    with pytest.raises(ValueError, match="resolution"):
        wn.check_size([-112.0, 38.0, -104.0, 42.0], 100, max_cells=wn.MAX_CELLS)
    wn.check_size(MARSHALL, 100, max_cells=wn.MAX_CELLS)  # about 55,000 cells


def test_a_missing_windninja_says_how_to_install_it(monkeypatch, tmp_path):
    monkeypatch.delenv("WINDNINJA_CLI", raising=False)
    monkeypatch.setattr(wn, "_SEARCH_GLOBS", [str(tmp_path / "nothing" / "*" / "WindNinja_cli*")])
    monkeypatch.setattr(wn.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="WINDNINJA_CLI"):
        wn.find_windninja()


def test_windninja_cli_can_be_named_by_environment(monkeypatch, tmp_path):
    exe = tmp_path / "WindNinja_cli.exe"
    exe.write_text("")
    monkeypatch.setenv("WINDNINJA_CLI", str(exe))
    assert wn.find_windninja() == str(exe)


def test_the_run_starts_from_the_hrrr_grid():
    args = wn.command("cli", "dem.tif", "speed.asc", "dir.asc", "out", resolution=100,
                      vegetation="grass", height=10, threads=1)
    joined = " ".join(args)
    assert "--initialization_method griddedInitialization" in joined
    assert "--input_speed_grid speed.asc" in joined and "--input_dir_grid dir.asc" in joined
    assert "--input_speed_units mps" in joined and "--output_speed_units mps" in joined
    assert "--ascii_out_uv true" in joined
    assert "--mesh_resolution 100" in joined and "--units_mesh_resolution m" in joined
    assert "--output_wind_height 10" in joined


def test_vegetation_is_one_windninja_knows():
    with pytest.raises(ValueError, match="vegetation"):
        wn.command("cli", "d", "s", "d", "o", resolution=100, vegetation="forest", height=10, threads=1)


def test_file_names_change_with_everything_that_changes_the_file():
    base = dict(hrrr_name="v2/2021123018_f00_ab_cd.tif", bbox=MARSHALL, resolution=100, vegetation="grass",
                height=10)
    name = wn.file_name(**base)
    assert name.startswith(f"windninja/{wn.CACHE_VERSION}/2021123018_f00_ab_cd_") and name.endswith(".tif")
    for k, v in (("resolution", 200), ("vegetation", "trees"), ("height", 6),
                 ("bbox", [-105.4, 39.88, -105.08, 40.07]), ("hrrr_name", "v2/2021123019_f00_ab_cd.tif")):
        assert wn.file_name(**{**base, k: v}) != name, k


# ---------------------------------------------------------------- the elevation

def test_elevation_comes_from_3dep_in_degrees_then_onto_the_domain_grid(monkeypatch, tmp_path):
    import rasterio
    from rasterio.transform import from_bounds
    asked = {}

    def export(url, bbox, bbox_sr=4326, size=(512, 512), out_sr=None, image_format="tiff", pixel_type=None,
               interpolation=None, out_path=None, **k):
        asked.update(url=url, bbox=bbox, size=size, out_sr=out_sr, pixel_type=pixel_type, fmt=image_format)
        w, s, e, n = bbox
        with rasterio.open(out_path, "w", driver="GTiff", width=size[0], height=size[1], count=1,
                           dtype="float32", crs="EPSG:4326", transform=from_bounds(w, s, e, n, *size)) as d:
            # elevation rises 1 m per 0.001 degree eastward
            cols = np.arange(size[0]) + 0.5
            d.write(np.tile(1600 + (w + cols * (e - w) / size[0] + 105.4) * 1000, (size[1], 1))[None]
                    .astype("float32"))
        return out_path

    monkeypatch.setattr(wn, "exportImage", export)
    store = hrrr.Store(tmp_path / "out")
    path = wn._dem(MARSHALL, wn.domain_crs(MARSHALL), store, str(tmp_path))
    assert asked["url"] == wn.DEM_URL and asked["out_sr"] == 4326 and asked["pixel_type"] == "F32"
    w, s, e, n = asked["bbox"]
    assert w < MARSHALL[0] and e > MARSHALL[2] and s < MARSHALL[1] and n > MARSHALL[3]  # padded
    # about 1 arc-second, 30 m
    assert asked["size"][0] == pytest.approx((e - w) * 3600, rel=0.05)
    with rasterio.open(path) as d:
        assert "+proj=tmerc" in d.crs.to_proj4() and d.res == (wn.DEM_RESOLUTION, wn.DEM_RESOLUTION)
        mid = d.read(1)[d.height // 2]
        assert mid[-5] > mid[5]  # the slope came through
    # cached in the store: asked once
    asked.clear()
    wn._dem(MARSHALL, wn.domain_crs(MARSHALL), store, str(tmp_path / "again"))
    assert not asked


# ---------------------------------------------------------------- one hour end to end, with stand-ins

@pytest.fixture
def stand_ins(monkeypatch, tmp_path):
    """HRRR: a 12 m/s west wind on its output grid; 3DEP: a flat 1600 m;
    WindNinja: doubles the speed it is given, keeps the direction, and writes
    *_u.asc / *_v.asc where WindNinja does."""
    import subprocess

    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    calls = {"runs": 0, "dem": 0}

    def get_hrrr(region, start, end, variables=None, out=None, hourStep=1, max_hours=72, verbose=True, **k):
        assert variables == ["wind"]
        store = hrrr.Store(out)
        w, s, e, n = transform_bounds("EPSG:4326", hrrr.OUTPUT_CRS, *region, densify_pts=21)
        x0, y1 = math.floor(w / 3000) * 3000, math.ceil(n / 3000) * 3000
        nx, ny = int(math.ceil((e - x0) / 3000)), int(math.ceil((y1 - s) / 3000))
        files = hrrr.HRRRFiles()
        rows = []
        for t in hrrr.valid_hours(start, end, hourStep):
            step = {"run": t, "fhour": 0, "precip_run": t, "precip_fhour": 1}
            name = hrrr.file_name(step, ["u", "v"], hrrr.bounds_of(region))
            if not store.exists(name):
                tmp = tmp_path / "hrrr.tif"
                with rasterio.open(tmp, "w", driver="GTiff", width=nx, height=ny, count=2, dtype="float32",
                                   crs=hrrr.OUTPUT_CRS, transform=from_origin(x0, y1, 3000, 3000)) as d:
                    d.write(np.stack([np.full((ny, nx), 12.0), np.zeros((ny, nx))]).astype("float32"))
                    d.descriptions = ("u", "v")
                store.put(tmp, name)
            label = f"{t:%Y-%m-%dT%H:%M}Z"
            files[label] = store.path(name)
            rows.append({"label": label, "valid_time": t, "run_time": t, "lead_hours": 0, "source": "analysis",
                         "file": files[label], "name": name})
        import pandas as pd
        files.table = pd.DataFrame(rows)
        files.units, files.bands = {"u": "m/s", "v": "m/s"}, ["u", "v"]
        return files

    def dem(bbox, crs, store, tmp):
        calls["dem"] += 1
        from rasterio.warp import transform_bounds as tb
        w, s, e, n = tb("EPSG:4326", crs, *bbox, densify_pts=21)
        p = os.path.join(tmp, "dem.tif")
        nx, ny = int((e - w) // 30) + 1, int((n - s) // 30) + 1
        with rasterio.open(p, "w", driver="GTiff", width=nx, height=ny, count=1, dtype="float32", crs=crs,
                           transform=from_origin(w, n, 30, 30)) as d:
            d.write(np.full((1, ny, nx), 1600, "float32"))
        return p

    def run(args, capture_output=True, text=True):
        calls["runs"] += 1
        a = dict(zip(args[1::2], args[2::2]))
        with rasterio.open(a["--input_speed_grid"]) as sp, rasterio.open(a["--input_dir_grid"]) as di:
            speed, direction, crs, tr = sp.read(1) * 2, di.read(1), sp.crs, sp.transform
        u, v = wn.uv(speed, direction)
        stem = os.path.join(a["--output_path"], "dem_grass_1_10m")
        for suffix, arr in (("_u.asc", u), ("_v.asc", v)):
            with rasterio.open(stem + suffix, "w", driver="AAIGrid", width=arr.shape[1], height=arr.shape[0],
                               count=1, dtype="float32", crs=crs, transform=tr) as d:
                d.write(arr.astype("float32"), 1)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(hrrr, "getHRRR", get_hrrr)
    monkeypatch.setattr(wn, "_dem", dem)
    monkeypatch.setattr(wn.subprocess, "run", run)
    monkeypatch.setattr(wn, "find_windninja", lambda path=None: "WindNinja_cli")
    return calls


def test_each_hour_runs_windninja_on_hrrrs_wind_and_writes_a_cog(stand_ins, tmp_path):
    import rasterio
    from rio_cogeo.cogeo import cog_validate
    files = wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T20:00", out=tmp_path / "out", verbose=False)
    assert list(files) == ["2021-12-30T18:00Z", "2021-12-30T19:00Z"] and stand_ins["runs"] == 2
    path = files["2021-12-30T18:00Z"]
    assert "windninja" in str(path) and cog_validate(path, quiet=True)[0]
    with rasterio.open(path) as d:
        assert d.descriptions == ("u", "v")
        u, v = d.read(1), d.read(2)
    # WindNinja's answer, not HRRR's: the stand-in doubled the 12 m/s west wind
    assert np.nanmean(u) == pytest.approx(24.0, abs=0.01) and abs(np.nanmean(v)) < 0.01
    row = files.table.iloc[0]
    assert row["source"] == "analysis" and row["resolution"] == 100 and row["vegetation"] == "grass"
    assert files.units == {"u": "m/s", "v": "m/s"}


def test_hours_already_run_are_not_run_again(stand_ins, tmp_path):
    out = tmp_path / "out"
    first = wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", out=out, verbose=False)
    again = wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", out=out, verbose=False)
    assert dict(again) == dict(first) and stand_ins["runs"] == 1 and stand_ins["dem"] == 1


def test_too_many_hours_or_cells_raise_before_anything_runs(stand_ins, tmp_path):
    with pytest.raises(ValueError, match="max_hours=30"):
        wn.getWindNinja(MARSHALL, "2021-12-30T00:00", "2021-12-31T06:00", out=tmp_path, verbose=False)
    with pytest.raises(ValueError, match="resolution"):
        wn.getWindNinja([-112.0, 38.0, -104.0, 42.0], "2021-12-30T18:00", "2021-12-30T19:00", out=tmp_path,
                        verbose=False)
    assert stand_ins["runs"] == 0


# ---------------------------------------------------------------- live

@pytest.mark.skipif(not LIVE, reason="set HRRR_LIVE=1 (and install WindNinja) to run")
def test_one_live_hour_of_the_marshall_fire(tmp_path):
    try:
        wn.find_windninja()
    except FileNotFoundError:
        pytest.skip("WindNinja is not installed")
    files = wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", out=tmp_path, verbose=False)
    import rasterio
    with rasterio.open(files["2021-12-30T18:00Z"]) as d:
        u, v = d.read(1), d.read(2)
    speed = np.hypot(u, v)[np.isfinite(u)]
    # HRRR's 3 km mean here is about 13 m/s from the west; WindNinja keeps the mean and adds terrain peaks
    assert 10 < np.percentile(speed, 50) < 18 and np.percentile(speed, 99) > 22
    assert np.nanmean(u) > 8  # a west wind blows toward the east


def test_progress_is_shown_as_for_hrrr(stand_ins, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(hrrr, "_in_notebook", lambda: False)
    wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T20:00", out=tmp_path / "out", verbose=True)
    out = capsys.readouterr().out
    assert "elevation" in out.lower()                        # the 3DEP step says what it does
    assert "1/2 hours" in out and "2/2 hours" in out         # HRRR's status bar, one line per hour
    assert "last done: 12-30 1" in out                       # which hour just finished, and how long it took


def test_in_a_notebook_windninja_uses_the_notebook_bar(stand_ins, tmp_path, monkeypatch):
    bars = []
    monkeypatch.setattr(hrrr, "_status_bar", lambda total, desc="HRRR": bars.append(desc) or hrrr._PrintBar(total, desc))
    wn.getWindNinja(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", out=tmp_path / "out", verbose=True)
    assert "WindNinja" in bars
