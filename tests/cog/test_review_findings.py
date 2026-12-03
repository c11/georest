"""Findings from the final review: each a silent wrong answer before its fix."""
import json
import math

import numpy as np
import pytest
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_transform

from georest.cog import COGSource, write_cog

from .conftest import CLASSES, TRANSFORM


def box_around(src, frac=0.25):
    w, s, e, n = src.describe().bounds_4326
    dx, dy = (e - w) * frac, (n - s) * frac
    return [w + dx, s + dy, e - dx, n - dy]


# ---- 1: classes on a band other than the first ----

@pytest.fixture
def two_band(tmp_path):
    change = np.ones((64, 64), "uint8")
    lc = np.full((64, 64), 2, "uint8")
    return write_cog(np.stack([change, lc]), tmp_path / "lcms.tif", TRANSFORM, "EPSG:5070",
                     band_names=["change", "landcover"], nodata=0, classes=CLASSES)


def test_stats_and_transitions_use_the_drawn_band(two_band):
    from georest.view import _cogroutes
    src = COGSource(two_band)
    sid = _cogroutes.register(src, {"bands": "landcover"})
    b = box_around(src)
    poly = {"type": "Polygon", "coordinates": [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]]}
    status, body, _, _ = _cogroutes.handle("POST", "/cog/stats", "", json.dumps(
        {"ids": [sid], "geometry": poly, "stat": "histogram"}).encode())
    rows = json.loads(body)["rows"]
    assert status == 200 and {r["band"] for r in rows} == {"landcover"}
    assert {r["value"] for r in rows} == {2}
    status, body, _, _ = _cogroutes.handle("POST", "/cog/transitions", "", json.dumps(
        {"ids": [sid, sid], "geometry": poly}).encode())
    assert {(r["from_value"], r["to_value"]) for r in json.loads(body)["rows"]} == {(2, 2)}


def test_point_says_which_band_is_drawn(two_band):
    from georest.view import _cogroutes
    src = COGSource(two_band)
    sid = _cogroutes.register(src, {"bands": "landcover"})
    w, s, e, n = box_around(src)
    status, body, _, _ = _cogroutes.handle("GET", "/cog/point", f"ids={sid}&lon={(w + e) / 2}&lat={(s + n) / 2}")
    out = json.loads(body)
    # the viz names its band, so Query charts that band (tests/cog/test_query_bands.py)
    assert out["drawn"] == ["landcover"] and out["rows"][0]["values"] == {"landcover": 2}
    sid = _cogroutes.register(src, {"min": 0, "max": 2})
    status, body, _, _ = _cogroutes.handle("GET", "/cog/point", f"ids={sid}&lon={(w + e) / 2}&lat={(s + n) / 2}")
    out = json.loads(body)
    assert out["drawn"] == ["change"] and out["rows"][0]["values"] == {"change": 1, "landcover": 2}


# ---- 2: NaN as no data in a float file that declares none ----

@pytest.fixture
def nan_float(tmp_path):
    a = np.full((64, 64), 0.5, "float32")
    a[:, :32] = np.nan
    return COGSource(write_cog(a, tmp_path / "nan.tif", TRANSFORM, "EPSG:5070", band_names=["v"]))


def test_nan_is_transparent_and_left_out_of_statistics(nan_float):
    w, s, e, n = nan_float.describe().bounds_4326
    img = nan_float.render([w, s, e, n], "EPSG:4326", 64, 64, {"min": 0, "max": 1})
    opaque = (img[3] > 0).mean()
    assert 0.4 < opaque < 0.6
    df = nan_float.reduce([w, s, e, n], "mean")
    assert df.loc[0, "mean"] == pytest.approx(0.5) and df.loc[0, "count"] > 0


# ---- 3: ground area in a conformal projection ----

def test_web_mercator_areas_are_ground_areas(tmp_path):
    (x,), (y,) = warp_transform("EPSG:4326", "EPSG:3857", [-100.0], [45.0])
    t = from_origin(x, y, 100, 100)
    src = COGSource(write_cog(np.ones((100, 100), "uint8"), tmp_path / "merc.tif", t, "EPSG:3857",
                              band_names=["one"], nodata=0))
    b = box_around(src, frac=0.05)
    area = src.reduce(b, "histogram")["area_m2"].sum()
    # the box's true area on the authalic sphere
    R = 6371007.181
    true = R ** 2 * math.radians(b[2] - b[0]) * abs(math.sin(math.radians(b[3])) - math.sin(math.radians(b[1])))
    assert area == pytest.approx(true, rel=0.02)


def test_equal_area_projections_keep_their_constant_pixel_area(tmp_path):
    src = COGSource(write_cog(np.ones((64, 64), "uint8"), tmp_path / "alb.tif", TRANSFORM, "EPSG:5070",
                              band_names=["one"], nodata=0))
    df = src.reduce(box_around(src), "histogram")
    assert (df["area_m2"] / df["pixels"]).iloc[0] == pytest.approx(900.0)


# ---- 4: maxZoom for a fine projected file ----

def test_a_fine_projected_file_gets_a_deep_max_zoom(tmp_path):
    from georest.view._map import _max_zoom
    (x,), (y,) = warp_transform("EPSG:4326", "EPSG:32613", [-105.0], [40.0])
    src = COGSource(write_cog(np.ones((64, 64), "uint8"), tmp_path / "drone.tif", from_origin(x, y, 0.3, 0.3),
                              "EPSG:32613", band_names=["one"], nodata=0))
    assert _max_zoom(src.describe()) >= 19
