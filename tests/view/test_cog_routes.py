"""The view server's COG routes: tiles, points, statistics, transitions."""
import io
import json

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("rio_tiler")

from georest.cog import COGSource, write_cog  # noqa: E402
from georest.view._server import ViewServer  # noqa: E402

from ..cog.conftest import TRANSFORM, write_landcover  # noqa: E402
from ..cog.test_source import inner_box, lonlat_of  # noqa: E402
from .route_contract import box_polygon, get, post, tile_of  # noqa: E402


@pytest.fixture
def srv():
    s = ViewServer()
    s.start(port=0)
    yield s
    s.stop()


@pytest.fixture
def lc(tmp_path):
    return COGSource(write_landcover(tmp_path / "lc.tif", seed=0))


@pytest.fixture
def lc_id(srv, lc):
    return srv.register(lc, {}, label="2019")


@pytest.fixture
def frame_ids(srv, tmp_path):
    a = COGSource(write_landcover(tmp_path / "a.tif", seed=0))
    b = COGSource(write_landcover(tmp_path / "b.tif", seed=1))
    return [srv.register(a, {}, label="2019"), srv.register(b, {}, label="2020")]


@pytest.fixture
def ndvi_id(srv, tmp_path):
    a = np.linspace(-0.2, 0.9, 64 * 64, dtype="float32").reshape(64, 64)
    a[10:20, 10:20] = -9999
    src = COGSource(write_cog(a, tmp_path / "ndvi.tif", TRANSFORM, "EPSG:5070", band_names=["ndvi"], nodata=-9999))
    return srv.register(src, {"min": -0.2, "max": 0.9})


@pytest.fixture
def wind_id(srv, tmp_path):
    uv = np.stack([np.full((64, 64), 10.0, "float32"), np.full((64, 64), 0.0, "float32")])
    src = COGSource(write_cog(uv, tmp_path / "uv.tif", TRANSFORM, "EPSG:5070", band_names=["u", "v"]))
    return srv.register(src, {"windParticles": True}, wind_units="km/hr")


def test_ids_are_unguessable_and_distinct(srv, lc):
    a, b = srv.register(lc, {}), srv.register(lc, {})
    assert a != b and len(a) >= 20


def test_tile_route_serves_png_with_cors_and_caching(srv, lc_id):
    lon, lat = lonlat_of(32, 32)
    x, y = tile_of(lon, lat, 14)
    status, headers, body = get(f"{srv.base}/cog/{lc_id}/14/{x}/{y}.png")
    assert status == 200 and headers["Access-Control-Allow-Origin"] == "*"
    assert "max-age" in headers["Cache-Control"]
    assert np.asarray(Image.open(io.BytesIO(body)).convert("RGBA"))[..., 3].max() == 255


def test_outside_extent_tile_is_200_transparent(srv, lc_id):
    for z, x, y in ((14, 0, 0), (3, 8, 2), (3, -1, 2)):
        status, _, body = get(f"{srv.base}/cog/{lc_id}/{z}/{x}/{y}.png")
        assert status == 200
        assert np.asarray(Image.open(io.BytesIO(body)).convert("RGBA"))[..., 3].max() == 0


def test_unknown_id_is_404_with_no_detail(srv):
    for url in (f"{srv.base}/cog/nope/1/0/0.png", f"{srv.base}/cog/point?ids=nope&lon=0&lat=0"):
        status, _, body = get(url)
        assert status == 404 and body == b"not found"
    status, _, body = post(f"{srv.base}/cog/stats", {"ids": ["nope"], "geometry": box_polygon(inner_box()),
                                                     "stat": "mean"})
    assert status == 404 and body == b"not found"


def test_preflight_allows_any_origin(srv):
    import urllib.request
    req = urllib.request.Request(f"{srv.base}/cog/stats", method="OPTIONS",
                                 headers={"Origin": "https://colab.example", "Access-Control-Request-Method": "POST"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.status in (200, 204)
        assert r.headers["Access-Control-Allow-Origin"] == "*"
        assert "POST" in r.headers["Access-Control-Allow-Methods"]
        assert "Content-Type" in r.headers["Access-Control-Allow-Headers"]


def test_point_route_returns_values_for_several_ids_in_order(srv, frame_ids):
    lon, lat = lonlat_of(30, 30)
    status, _, body = get(f"{srv.base}/cog/point?ids={','.join(frame_ids)}&lon={lon}&lat={lat}")
    out = json.loads(body)
    assert status == 200 and out["bands"] == ["landcover"]
    assert [r["label"] for r in out["rows"]] == ["2019", "2020"]
    assert [r["id"] for r in out["rows"]] == frame_ids


def test_point_on_nodata_is_null(srv, ndvi_id):
    lon, lat = lonlat_of(15, 15)
    out = json.loads(get(f"{srv.base}/cog/point?ids={ndvi_id}&lon={lon}&lat={lat}")[2])
    assert out["rows"][0]["values"] == {"ndvi": None}


def test_wind_point_has_speed_and_direction_in_its_units(srv, wind_id):
    lon, lat = lonlat_of(30, 30)
    row = json.loads(get(f"{srv.base}/cog/point?ids={wind_id}&lon={lon}&lat={lat}")[2])["rows"][0]
    assert row["values"] == {"u": 10, "v": 0}
    assert row["speed"] == pytest.approx(36.0) and row["direction"] == pytest.approx(270.0)
    assert row["units"] == "km/hr"


def test_stats_route_histogram_rows(srv, lc_id):
    status, _, body = post(f"{srv.base}/cog/stats", {"ids": [lc_id], "geometry": box_polygon(inner_box()),
                                                     "stat": "histogram"})
    out = json.loads(body)
    assert status == 200
    assert {r["name"] for r in out["rows"]} == {"Forest", "Water"}
    assert all(r["id"] == lc_id and r["label"] == "2019" for r in out["rows"])
    assert out["scale_m"] == pytest.approx(30.0)


def test_transitions_route_rows(srv, frame_ids):
    status, _, body = post(f"{srv.base}/cog/transitions", {"ids": frame_ids, "geometry": box_polygon(inner_box())})
    out = json.loads(body)
    assert status == 200
    r = out["rows"][0]
    assert (r["from_id"], r["to_id"], r["from_label"], r["to_label"]) == (*frame_ids, "2019", "2020")
    assert {"from_value", "to_value", "pixels", "area_m2"} <= set(r)


def test_bad_requests_say_why(srv, lc_id):
    status, _, body = post(f"{srv.base}/cog/stats", {"ids": [lc_id], "geometry": box_polygon(inner_box()),
                                                     "stat": "mode"})
    assert status == 400 and b"mode" in body
    status, _, body = get(f"{srv.base}/cog/point?ids={lc_id}&lon=abc&lat=1")
    assert status == 400 and b"lon" in body
    status, _, _ = post(f"{srv.base}/cog/stats", {"ids": [lc_id]})
    assert status == 400


def test_proxy_still_refuses_foreign_origins(srv):
    status, _, _ = get(f"{srv.base}/proxy?url=https://example.com/arcgis/rest/services",
                       {"Origin": "https://evil.example"})
    assert status == 403


@pytest.fixture
def sar_id(srv, tmp_path):
    a = np.full((64, 64), 0.1, "float32")
    a[:, 32:] = 0.01
    src = COGSource(write_cog(a, tmp_path / "vv.tif", TRANSFORM, "EPSG:5070", band_names=["vv"], nodata=-32768))
    return srv.register(src, {"db": True, "min": -25, "max": 0})


def test_db_point_values_are_decibels_and_say_so(srv, sar_id):
    lon, lat = lonlat_of(30, 10)
    row = json.loads(get(f"{srv.base}/cog/point?ids={sar_id}&lon={lon}&lat={lat}")[2])["rows"][0]
    assert row["values"]["vv"] == pytest.approx(-10.0, abs=1e-4)
    assert row["band_units"] == {"vv": "dB"}


def test_db_mean_averages_power_then_converts(srv, sar_id):
    # about half 0.1 and half 0.01: the mean power is about 0.055, -12.6 dB, not the -15 dB mean of decibels
    from georest.view import _cogroutes
    power = _cogroutes.REGISTRY[sar_id].source.reduce(box_polygon(inner_box()), "mean")["mean"].iloc[0]
    status, _, body = post(f"{srv.base}/cog/stats", {"ids": [sar_id], "geometry": box_polygon(inner_box())})
    (row,) = json.loads(body)["rows"]
    assert status == 200 and row["mean"] == pytest.approx(10 * np.log10(power))
    assert -13.5 < row["mean"] < -12.0


def test_db_point_converts_a_band_drawn_twice_once(srv, tmp_path):
    vv = np.full((64, 64), 0.1, "float32")
    vh = np.full((64, 64), 0.01, "float32")
    src = COGSource(write_cog(np.stack([vv, vh]), tmp_path / "s1.tif", TRANSFORM, "EPSG:5070",
                              band_names=["vv", "vh"], nodata=-32768))
    sid = srv.register(src, {"bands": ["vv", "vh", "vv"], "db": True, "min": -20, "max": -3})
    lon, lat = lonlat_of(30, 30)
    row = json.loads(get(f"{srv.base}/cog/point?ids={sid}&lon={lon}&lat={lat}")[2])["rows"][0]
    assert row["values"]["vv"] == pytest.approx(-10.0, abs=1e-4)
    assert row["values"]["vh"] == pytest.approx(-20.0, abs=1e-4)
