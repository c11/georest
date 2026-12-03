"""Query charts every band of a COG layer unless the viz names ``bands``.

``bands`` is a list (or tuple) or a comma-separated string, as in Earth
Engine's visParams; each form draws and queries the same bands.
"""
import json

import numpy as np
import pytest

from georest.cog import COGSource, write_cog
from georest.sources._viz import plan_for

from .conftest import TRANSFORM


@pytest.fixture
def three_band(tmp_path):
    a = np.stack([np.full((64, 64), v, "uint16") for v in (10, 20, 30)])
    return COGSource(write_cog(a, tmp_path / "rgb.tif", TRANSFORM, "EPSG:5070", band_names=["red", "green", "blue"]))


def _point(src, viz):
    from georest.view import _cogroutes
    sid = _cogroutes.register(src, viz)
    w, s, e, n = src.describe().bounds_4326
    status, body, _, _ = _cogroutes.handle("GET", "/cog/point", f"ids={sid}&lon={(w + e) / 2}&lat={(s + n) / 2}")
    assert status == 200
    return json.loads(body)


@pytest.mark.parametrize("extra", [{}, {"bands": None}, {"bands": ""}, {"bands": []}, {"bands": " , "}])
def test_without_bands_query_charts_every_band(three_band, extra):
    out = _point(three_band, {"min": 0, "max": 40, **extra})
    assert out["bands"] == ["red", "green", "blue"]
    assert out["rows"][0]["values"] == {"red": 10, "green": 20, "blue": 30}


@pytest.mark.parametrize("bands", ["green", ["green"], ("green",), " green "])
def test_named_bands_are_the_only_ones_charted(three_band, bands):
    out = _point(three_band, {"bands": bands, "min": 0, "max": 40})
    assert out["bands"] == ["green"] and out["drawn"] == ["green"]
    assert out["rows"][0]["values"] == {"green": 20}


@pytest.mark.parametrize("bands", ["blue,green,red", "blue, green, red", ["blue", "green", "red"],
                                   ("blue", "green", "red")])
def test_list_tuple_and_comma_string_are_the_same_bands(three_band, bands):
    viz = {"bands": bands, "min": 0, "max": 40}
    assert plan_for(viz, three_band.describe()).bands == ["blue", "green", "red"]
    out = _point(three_band, viz)
    assert out["bands"] == ["blue", "green", "red"]
    assert out["rows"][0]["values"] == {"blue": 30, "green": 20, "red": 10}


def test_a_misspelled_band_in_a_comma_string_is_named(three_band):
    with pytest.raises(ValueError, match="'gren'"):
        plan_for({"bands": "blue, gren, red", "min": 0, "max": 40}, three_band.describe())
