"""georest.weather.hrrr: which files serve each hour, the wind rotation, the output
grid, where files go, and the guards.

Offline: nothing here touches NOAA's bucket or Cloud Storage. The live run
(HRRR_LIVE=1) fetches one hour of the Marshall Fire.
"""
from __future__ import annotations

import datetime
import math
import os

import numpy as np
import pytest

pytest.importorskip("rasterio")

from georest.weather import hrrr  # noqa: E402

D = datetime.datetime
LIVE = os.environ.get("HRRR_LIVE", "").lower() in ("1", "true", "yes", "on")
MARSHALL = [-105.40, 39.88, -105.08, 40.06]


# ---------------------------------------------------------------- hours

def test_window_is_start_inclusive_end_exclusive_like_filterDate():
    hours = hrrr.valid_hours("2026-08-07T18:00", "2026-08-07T22:00")
    assert hours == [D(2026, 8, 7, h) for h in (18, 19, 20, 21)]


def test_a_start_between_hours_rounds_up_and_hourStep_thins():
    hours = hrrr.valid_hours("2026-08-07T18:30", "2026-08-08T00:00", hourStep=2)
    assert hours == [D(2026, 8, 7, 19), D(2026, 8, 7, 21), D(2026, 8, 7, 23)]


def test_offsets_are_converted_to_utc():
    assert hrrr.valid_hours("2026-08-07T12:00-06:00", "2026-08-07T13:00-06:00") == [D(2026, 8, 7, 18)]


@pytest.mark.parametrize("start,end,step", [
    ("2026-08-07T18:00", "2026-08-07T18:00", 1),
    ("2026-08-07T18:10", "2026-08-07T18:50", 1),
    ("2026-08-07T18:00", "2026-08-07T20:00", 0),
    ("2026-08-07T18:00", "2026-08-07T20:00", 1.5),
])
def test_empty_or_malformed_windows_raise(start, end, step):
    with pytest.raises(ValueError):
        hrrr.valid_hours(start, end, step)


def test_horizon_is_48_hours_for_synoptic_runs_and_18_otherwise():
    assert [hrrr.horizon(D(2026, 8, 7, h)) for h in (0, 6, 12, 18)] == [48] * 4
    assert [hrrr.horizon(D(2026, 8, 7, h)) for h in (1, 5, 13, 23)] == [18] * 4


# ---------------------------------------------------------------- plan

def _always(run, fhour):
    return True


def test_past_hours_use_each_hours_own_analysis():
    hours = [D(2026, 8, 7, h) for h in (18, 19, 20)]
    steps = hrrr.plan(hours, latest=D(2026, 11, 2, 18), check_published=_always)
    assert [(s["run"], s["fhour"], s["source"]) for s in steps] == [(h, 0, "analysis") for h in hours]
    # precipitation has no hour 0: the previous run's first hour ends at the valid time
    assert [(s["precip_run"], s["precip_fhour"]) for s in steps] == [
        (h - datetime.timedelta(hours=1), 1) for h in hours]


def test_a_window_within_18_hours_comes_from_the_newest_run():
    latest = D(2026, 11, 2, 13)
    hours = [latest + datetime.timedelta(hours=k) for k in range(-1, 4)]
    steps = hrrr.plan(hours, latest, check_published=_always)
    assert [s["source"] for s in steps] == ["analysis", "analysis", "forecast", "forecast", "forecast"]
    assert {s["run"] for s in steps if s["source"] == "forecast"} == {latest}
    assert [s["fhour"] for s in steps] == [0, 0, 1, 2, 3]
    assert [(s["precip_run"], s["precip_fhour"]) for s in steps][2:] == [(latest, 1), (latest, 2), (latest, 3)]


def test_beyond_18_hours_it_falls_back_to_the_newest_long_run():
    latest = D(2026, 11, 2, 13)
    hours = [D(2026, 11, 2, 11), D(2026, 11, 2, 12), D(2026, 11, 2, 13), D(2026, 11, 3, 18)]
    steps = hrrr.plan(hours, latest, check_published=_always)
    # 13z reaches only 18 hours; the 12z run reaches 48, and hours from 12z on use it
    assert [(s["run"], s["fhour"], s["source"]) for s in steps] == [
        (D(2026, 11, 2, 11), 0, "analysis"),
        (D(2026, 11, 2, 12), 0, "analysis"),
        (D(2026, 11, 2, 12), 1, "forecast"),
        (D(2026, 11, 2, 12), 30, "forecast"),
    ]


def test_an_unpublished_forecast_hour_moves_to_an_older_run():
    latest = D(2026, 11, 2, 12)
    published = lambda run, fh: not (run == latest and fh > 30)  # noqa: E731
    steps = hrrr.plan([D(2026, 11, 4, 4)], latest, check_published=published)
    assert (steps[0]["run"], steps[0]["fhour"]) == (D(2026, 11, 2, 6), 46)


def test_a_window_past_every_runs_reach_raises_and_says_where_coverage_ends():
    with pytest.raises(ValueError, match="does not reach") as e:
        hrrr.plan([D(2026, 11, 5, 0)], D(2026, 11, 2, 13), check_published=_always)
    assert "2026-11-05 00:00" in str(e.value) and "GFS" in str(e.value)


def test_hours_before_the_archive_raise():
    with pytest.raises(ValueError, match="archive"):
        hrrr.plan([D(2014, 1, 1)], D(2026, 11, 2, 13), check_published=_always)


# ---------------------------------------------------------------- idx

IDX = """1:0:d=2026080712:REFC:entire atmosphere:6 hour fcst:
2:100:d=2026080712:TMP:2 m above ground:6 hour fcst:
3:250:d=2026080712:APCP:surface:0-6 hour acc fcst:
4:300:d=2026080712:APCP:surface:5-6 hour acc fcst:
5:420:d=2026080712:UGRD:10 m above ground:6 hour fcst:
"""


def test_idx_rows_end_one_byte_before_the_next_and_the_last_is_open():
    rows = hrrr.parse_idx(IDX)
    assert [(r["start"], r["end"]) for r in rows] == [(0, 99), (100, 249), (250, 299), (300, 419), (420, None)]


def test_precipitation_picks_the_one_hour_accumulation_not_the_run_total():
    rows = hrrr.parse_idx(IDX)
    assert hrrr.find_field(rows, "APCP", "surface", "5-6 hour acc fcst")["start"] == 300
    assert hrrr.find_field(rows, "TMP", "2 m above ground")["start"] == 100
    assert hrrr.find_field(rows, "DPT", "2 m above ground") is None


def test_messages_ask_for_the_one_hour_precip_of_the_right_file(monkeypatch):
    calls = []
    monkeypatch.setattr(hrrr, "_get", lambda url, byte_range=None: calls.append(url) or IDX.encode())
    step = {"run": D(2026, 8, 7, 12), "fhour": 6, "precip_run": D(2026, 8, 7, 12), "precip_fhour": 6}
    groups = hrrr._messages(step, ["temperature_2m", "precipitation"], {})
    (url, rows), = groups.items()
    assert url.endswith("hrrr.20260807/conus/hrrr.t12z.wrfsfcf06.grib2")
    assert [(b, r["start"]) for b, r in rows] == [("temperature_2m", 100), ("precipitation", 300)]


def test_a_field_missing_from_the_file_names_the_variable(monkeypatch):
    monkeypatch.setattr(hrrr, "_get", lambda url, byte_range=None: IDX.encode())
    step = {"run": D(2026, 8, 7, 12), "fhour": 6, "precip_run": D(2026, 8, 7, 12), "precip_fhour": 6}
    with pytest.raises(ValueError, match="dewpoint_2m"):
        hrrr._messages(step, ["dewpoint_2m"], {})


# ---------------------------------------------------------------- wind

def test_no_rotation_on_the_central_meridian():
    u, v = hrrr.rotate_to_earth(np.array([3.0]), np.array([4.0]), np.array([hrrr.CENTRAL_MERIDIAN]))
    assert np.allclose([u[0], v[0]], [3.0, 4.0])


def test_west_of_the_central_meridian_grid_north_turns_west():
    # near Seattle the grid is turned about 15 degrees from true north
    lon = -122.3
    alpha = math.radians(math.sin(math.radians(38.5)) * (lon + 97.5))
    u, v = hrrr.rotate_to_earth(np.array([0.0]), np.array([10.0]), np.array([lon]))
    assert alpha < 0
    assert u[0] == pytest.approx(10 * math.sin(alpha))
    assert v[0] == pytest.approx(10 * math.cos(alpha))
    assert math.hypot(u[0], v[0]) == pytest.approx(10.0)


# ---------------------------------------------------------------- one hour, end to end on a fake GRIB2

SPHERE_LCC = ("+proj=lcc +lat_1=38.5 +lat_2=38.5 +lat_0=38.5 +lon_0=-97.5 "
              "+x_0=0 +y_0=0 +R=6371229 +units=m +no_defs")


def _native_grid(bbox, pad=6):
    """A window of HRRR's native grid over ``bbox``: crs, transform, (rows, cols)."""
    from rasterio.crs import CRS
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    crs = CRS.from_proj4(SPHERE_LCC)
    w, s, e, n = transform_bounds("EPSG:4326", crs, *bbox, densify_pts=21)
    x0 = math.floor(w / 3000) * 3000 - pad * 3000
    y0 = math.ceil(n / 3000) * 3000 + pad * 3000
    nx = int(math.ceil((e - x0) / 3000)) + pad
    ny = int(math.ceil((y0 - s) / 3000)) + pad
    return crs, from_origin(x0, y0, 3000, 3000), (ny, nx)


def _native_latitude_grid(bbox, pad=4):
    """A synthetic native window whose value is each cell's latitude as NOAA defines it."""
    from rasterio.warp import transform
    crs, tr, (ny, nx) = _native_grid(bbox, pad)
    cols, rows = np.meshgrid(np.arange(nx) + 0.5, np.arange(ny) + 0.5)
    xs, ys = tr * (cols.ravel(), rows.ravel())
    lat = np.array(transform(crs, "EPSG:4326", list(xs), list(ys))[1]).reshape(ny, nx)
    return lat[None].astype("float32"), crs, tr


@pytest.fixture
def fake_noaa(monkeypatch, tmp_path):
    """NOAA's bucket for one hour: a real GRIB2 file (one message per field,
    on HRRR's sphere grid: TMP in kelvin, a wind along grid north) and its
    .idx, served by byte range as NOAA serves them."""
    import rasterio
    import rasterio.shutil
    crs, tr, (ny, nx) = _native_grid(MARSHALL)
    # GRIB2 product definitions as NOAA's: (category, parameter, height above ground in m), so
    # GDAL knows TMP is in kelvin, exactly as it reads HRRR's
    fields = {("TMP", "2 m above ground"): (273.15 + 10.0, "0 0", 2),
              ("UGRD", "10 m above ground"): (0.0, "2 2", 10), ("VGRD", "10 m above ground"): (10.0, "2 3", 10)}
    grib, idx_lines = b"", []
    for k, ((var, level), (value, param, height)) in enumerate(fields.items()):
        tif, one = tmp_path / f"{var}.tif", tmp_path / f"{var}.grib2"
        with rasterio.open(tif, "w", driver="GTiff", width=nx, height=ny, count=1, dtype="float32",
                           crs=crs, transform=tr) as d:
            d.write(np.full((1, ny, nx), value, "float32"))
        # INPUT_UNIT=K stores kelvin as given, as NOAA's files hold it (the writer otherwise takes
        # temperatures as Celsius and converts them)
        rasterio.shutil.copy(tif, one, driver="GRIB", DATA_ENCODING="IEEE_FLOATING_POINT", DISCIPLINE=0,
                             PDS_PDTN=0, PDS_TEMPLATE_ASSEMBLED_VALUES=f"{param} 2 0 96 0 0 1 0 103 0 {height} 255 0 0",
                             INPUT_UNIT="K")
        idx_lines.append(f"{k + 1}:{len(grib)}:d=2021123018:{var}:{level}:anl:")
        grib += one.read_bytes()

    def get(url, byte_range=None):
        if url.endswith(".idx"):
            return chr(10).join(idx_lines).encode()
        start, end = byte_range
        return grib[start:None if end is None else end + 1]

    monkeypatch.setattr(hrrr, "_get", get)
    monkeypatch.setattr(hrrr, "latest_run", lambda now: D(2026, 11, 2, 12))
    return grib


def test_one_hour_is_converted_rotated_and_written_as_a_cog(fake_noaa, tmp_path):
    import rasterio
    from rio_cogeo.cogeo import cog_validate
    files = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", ["temperature_2m", "wind"],
                         out=tmp_path / "out", verbose=False)
    (label, path), = files.items()
    assert label == "2021-12-30T18:00Z"
    assert cog_validate(path, quiet=True)[0]
    with rasterio.open(path) as ds:
        assert ds.descriptions == ("temperature_2m", "u", "v")
        assert ds.profile["compress"].lower() == "deflate"  # a compression Earth Engine reads
        assert "6371229" not in ds.crs.to_wkt()  # written on WGS84, not HRRR's sphere
        t, u, v = (ds.read(i)[ds.height // 2, ds.width // 2] for i in (1, 2, 3))
    assert t == pytest.approx(10.0, abs=1e-3)  # kelvin converted once
    # at 105.2 W grid north turns west: a grid-north wind gains a westward (negative) u
    alpha = math.radians(math.sin(math.radians(38.5)) * (-105.24 + 97.5))
    assert u == pytest.approx(10 * math.sin(alpha), abs=0.05) and u < 0
    assert math.hypot(u, v) == pytest.approx(10.0, abs=1e-3)


def test_the_result_is_a_time_series_with_a_table(fake_noaa, tmp_path):
    files = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out=tmp_path / "out",
                         verbose=False)
    row = files.table.iloc[0]
    assert row["valid_time"] == D(2021, 12, 30, 18) and row["run_time"] == D(2021, 12, 30, 18)
    assert row["lead_hours"] == 0 and row["source"] == "analysis" and row["file"] == files[row["label"]]
    assert files.units == {"u": "m/s", "v": "m/s"}
    from georest.cog import point_values
    vals = point_values(files, -105.24, 39.97)
    assert vals.loc[0, "u"] < 0 and vals.loc[0, "label"] == "2021-12-30T18:00Z"


def test_files_already_written_are_not_fetched_again(fake_noaa, tmp_path, monkeypatch):
    out = tmp_path / "out"
    first = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out=out, verbose=False)
    monkeypatch.setattr(hrrr, "_get", lambda *a, **k: pytest.fail("fetched a cached hour"))
    again = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out=out, verbose=False)
    assert dict(again) == dict(first)


def test_without_out_files_go_to_the_georest_cache(fake_noaa, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    files = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", verbose=False)
    (path,) = files.values()
    assert str(path).startswith(str(tmp_path / "cache" / "hrrr"))


def test_a_gs_prefix_writes_to_cloud_storage_and_skips_what_is_there(fake_noaa, monkeypatch):
    import fsspec

    from georest import storage
    memory = fsspec.filesystem("memory")
    memory.store.clear()
    # the bucket: fsspec's memory store standing in for Cloud Storage
    monkeypatch.setattr(storage, "filesystem", lambda url, storage_options=None: memory)
    files = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out="gs://b/hrrr",
                         verbose=False)
    (path,) = files.values()
    (name,) = [f.lstrip("/") for f in memory.find("/b")]
    assert path == f"gs://{name}" and name.startswith(f"b/hrrr/{hrrr.CACHE_VERSION}/2021123018_f00_")
    monkeypatch.setattr(hrrr, "_get", lambda *a, **k: pytest.fail("fetched a cached hour"))
    hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out="gs://b/hrrr", verbose=False)


# ---------------------------------------------------------------- file names

def test_file_names_change_with_every_input_that_changes_the_file():
    step = {"run": D(2021, 12, 30, 18), "fhour": 0, "precip_run": D(2021, 12, 30, 17), "precip_fhour": 1}
    base = hrrr.file_name(step, ["u", "v"], MARSHALL)
    assert base.startswith(f"{hrrr.CACHE_VERSION}/2021123018_f00_") and base.endswith(".tif")
    assert hrrr.file_name({**step, "run": D(2021, 12, 30, 19)}, ["u", "v"], MARSHALL) != base
    assert hrrr.file_name({**step, "fhour": 1}, ["u", "v"], MARSHALL) != base
    assert hrrr.file_name(step, ["u", "v", "wind_gust"], MARSHALL) != base
    assert hrrr.file_name(step, ["u", "v"], [-105.4, 39.88, -105.08, 40.07]) != base
    p = hrrr.file_name(step, ["precipitation"], MARSHALL)
    assert hrrr.file_name({**step, "precip_run": D(2021, 12, 30, 16)}, ["precipitation"], MARSHALL) != p


def test_file_names_match_the_ones_geeviz_wrote():
    # geeViz's buckets already hold these files; the same name is the same file
    step = {"run": D(2021, 12, 30, 18), "fhour": 0, "precip_run": D(2021, 12, 30, 17), "precip_fhour": 1}
    assert hrrr.file_name(step, ["u", "v"], MARSHALL) == "v2/2021123018_f00_710016e4_2dff8d02.tif"


def test_the_cache_moved_past_the_shifted_files():
    # v1 files were written on the sphere grid that Earth Engine misplaces
    assert hrrr.CACHE_VERSION != "v1"


# ---------------------------------------------------------------- guards

def test_wind_expands_to_u_and_v_and_unknown_names_raise():
    assert hrrr._expand(["temperature_2m", "wind"]) == ["temperature_2m", "u", "v"]
    assert hrrr._expand(None) == ["temperature_2m", "relative_humidity_2m", "u", "v", "wind_gust"]
    with pytest.raises(ValueError, match="'wind'"):
        hrrr._expand(["temperature"])


def test_too_many_hours_raises_before_any_network_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("contacted NOAA before checking the window")
    monkeypatch.setattr(hrrr, "latest_run", boom)
    monkeypatch.setattr(hrrr, "_get", boom)
    with pytest.raises(ValueError, match="hourStep") as e:
        hrrr.getHRRR([-105.7, 39.9, -105.0, 40.3], "2026-08-01", "2026-08-08", verbose=False)
    # it says how to ask for more: the argument, sized to this request
    assert "max_hours=168" in str(e.value) and "hourStep=" in str(e.value)


def test_a_region_can_be_a_geojson_polygon():
    poly = {"type": "Polygon", "coordinates": [[[-105.4, 39.88], [-105.08, 39.88], [-105.08, 40.06],
                                                [-105.4, 40.06], [-105.4, 39.88]]]}
    assert hrrr.bounds_of(poly) == pytest.approx(MARSHALL)
    assert hrrr.bounds_of({"type": "Feature", "geometry": poly, "properties": {}}) == pytest.approx(MARSHALL)


def test_an_s3_prefix_writes_there_too(fake_noaa, monkeypatch):
    import fsspec

    from georest import storage
    memory = fsspec.filesystem("memory")
    memory.store.clear()
    monkeypatch.setattr(storage, "filesystem", lambda url, storage_options=None: memory)
    (path,) = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out="s3://b/p",
                           verbose=False).values()
    assert path.startswith(f"s3://b/p/{hrrr.CACHE_VERSION}/") and memory.exists(path.split("://", 1)[1])


# ---------------------------------------------------------------- status

def test_the_notebook_bar_saves_its_final_state_not_its_first(monkeypatch):
    shown = []

    class Handle:
        def update(self, obj):
            shown.append((repr(obj), obj._repr_html_()))

    IPython = pytest.importorskip("IPython")
    import IPython.display  # noqa: F401
    monkeypatch.setattr(IPython.display, "display", lambda obj, display_id=None: Handle())
    bar = hrrr._NotebookBar(4, "HRRR")
    status = hrrr._Status(bar)
    status.enter("fetching")
    status.leave("fetching")
    for k in range(4):
        status.done(f"08-07 {18 + k}Z", fetched=10_000_000, written=20_000)
    bar.close()
    text, html = shown[-1]
    assert "4/4 hours" in text and "[####################]" in text
    assert "40.0 MB fetched" in text and "0.08 MB written" in text and "08-07 21Z" in text
    assert '<progress value="4" max="4"' in html


def test_outside_a_notebook_progress_is_printed_without_tqdm(monkeypatch, capsys):
    monkeypatch.setattr(hrrr, "_in_notebook", lambda: False)
    bar = hrrr._status_bar(2)
    status = hrrr._Status(bar)
    status.done("08-07 18Z", fetched=1_000_000, written=10_000)
    bar.close()
    assert "1/2 hours" in capsys.readouterr().out


def test_durations_read_naturally():
    assert hrrr._duration(63) == "63 seconds"
    assert hrrr._duration(600) == "10 minutes"


# ---------------------------------------------------------------- where the pixels are

def test_files_are_written_on_a_wgs84_grid_not_hrrrs_sphere():
    from rasterio.crs import CRS
    crs = CRS.from_user_input(hrrr.OUTPUT_CRS)
    assert "WGS 84" in crs.to_wkt() or "WGS84" in crs.to_wkt()
    assert "6371229" not in crs.to_wkt()


def test_resampling_keeps_noaas_latitudes():
    from rasterio.warp import transform
    stack, crs, tr = _native_latitude_grid(MARSHALL)
    out, out_tr = hrrr.to_output_grid(stack, crs, tr, MARSHALL)
    assert not np.isnan(out).any()
    ny, nx = out.shape[1:]
    cols, rows = np.meshgrid(np.arange(nx) + 0.5, np.arange(ny) + 0.5)
    xs, ys = out_tr * (cols.ravel(), rows.ravel())
    lat = np.array(transform(hrrr.OUTPUT_CRS, "EPSG:4326", list(xs), list(ys))[1]).reshape(ny, nx)
    # bilinear between 3 km cells: within a few hundredths of a degree; the bug this guards was 0.19
    assert np.abs(out[0] - lat).max() < 0.02


def test_the_output_grid_covers_the_region():
    from rasterio.warp import transform_bounds
    bbox = [-88.0, 24.0, -76.0, 37.5]
    stack, crs, tr = _native_latitude_grid(bbox)
    out, out_tr = hrrr.to_output_grid(stack, crs, tr, bbox)
    ny, nx = out.shape[1:]
    w, s = out_tr * (0, ny)
    e, n = out_tr * (nx, 0)
    lw, ls, le, ln = transform_bounds(hrrr.OUTPUT_CRS, "EPSG:4326", w, s, e, n, densify_pts=21)
    assert lw <= bbox[0] and ls <= bbox[1] and le >= bbox[2] and ln >= bbox[3]
    assert not np.isnan(out).any()


def test_the_native_window_is_wider_than_the_output_margin():
    import inspect
    # to_output_grid pads 1 cell and snaps outward by up to 1 more
    assert inspect.signature(hrrr.grid_window).parameters["pad"].default >= 3
    assert inspect.signature(hrrr.to_output_grid).parameters["pad"].default == 1


# ---------------------------------------------------------------- live

@pytest.mark.skipif(not LIVE, reason="set HRRR_LIVE=1 to fetch from NOAA")
def test_one_live_hour_of_the_marshall_fire(tmp_path):
    files = hrrr.getHRRR(MARSHALL, "2021-12-30T18:00", "2021-12-30T19:00", "wind", out=tmp_path, verbose=False)
    from georest.cog import zonal_stats
    mean = zonal_stats(files, MARSHALL).set_index("band")["mean"]
    # downslope west winds: u toward the east, around 13 m/s on HRRR's 3 km grid
    assert 8 < mean["u"] < 25 and abs(mean["v"]) < mean["u"]


# ---------------------------------------------------------------- values at points, without writing files

def test_points_get_hrrrs_values_converted_and_rotated(fake_noaa, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    lons, lats = [-105.24, -105.20], [39.97, 39.95]
    df = hrrr.sample_points(lons, lats, "2021-12-30T18:00", "2021-12-30T19:00", ["temperature_2m", "wind"],
                            verbose=False)
    assert list(df.columns) == ["valid_time", "point", "lon", "lat", "temperature_2m", "u", "v"]
    assert len(df) == 2 and list(df["point"]) == [0, 1]
    assert df["temperature_2m"].tolist() == pytest.approx([10.0, 10.0], abs=1e-3)
    alpha = math.radians(math.sin(math.radians(38.5)) * (-105.24 + 97.5))
    assert df.loc[0, "u"] == pytest.approx(10 * math.sin(alpha), abs=0.05)  # rotated to true north
    assert not list((tmp_path / "cache").rglob("*.tif"))  # nothing written


def test_points_outside_hrrr_are_empty_not_wrong(fake_noaa):
    df = hrrr.sample_points([-105.24, -150.0], [39.97, 10.0], "2021-12-30T18:00", "2021-12-30T19:00",
                            "temperature_2m", verbose=False)
    assert np.isfinite(df.loc[0, "temperature_2m"]) and np.isnan(df.loc[1, "temperature_2m"])


def test_points_interpolate_between_cell_centers():
    from rasterio.transform import from_origin
    arr = np.tile(np.arange(5, dtype="float64"), (4, 1))  # each cell's value is its column
    tr = from_origin(0, 4, 1, 1)
    got = hrrr._bilinear_at(arr, tr, [0.5, 1.0, 2.25, -1.0], [3.5, 3.5, 2.0, 2.0])
    assert got[:3] == pytest.approx([0.0, 0.5, 1.75])  # a cell's center is its value; halfway is the mean
    assert np.isnan(got[3])
