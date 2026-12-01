"""The wind viz builders shared with geeViz.

fixtures/wind_golden.json was captured from geeViz.weather's own
_wind_vizzes and _merged_viz before they moved here, so these hold the
moved code to exactly what geeViz produced.
"""
import json
import math
from pathlib import Path

import numpy as np
import pytest

from georest.view import _wind

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "wind_golden.json").read_text(encoding="utf-8"))


def roundtrip(d):
    return json.loads(json.dumps(d, sort_keys=True))


@pytest.mark.parametrize("case", sorted(GOLDEN))
def test_wind_vizzes_match_geeviz(case):
    g = GOLDEN[case]
    speed, particle = _wind.wind_vizzes(g["viz"])
    assert roundtrip(speed) == g["speed"]
    assert roundtrip(particle) == g["particle"]


@pytest.mark.parametrize("case", sorted(GOLDEN))
def test_merged_viz_matches_geeviz_without_the_earth_engine_query(case):
    g = GOLDEN[case]
    speed, particle = _wind.wind_vizzes(g["viz"])
    merged = _wind.merged_wind_viz(g["viz"], speed, particle, date_format="YYYY-MM-dd HH")
    expected = {k: v for k, v in g["merged"].items() if k != "windQueryItem"}
    assert roundtrip(merged) == expected
    assert "windQueryItem" not in merged


def test_the_tile_encoding_is_the_one_the_renderer_uses():
    from georest.sources import _viz
    _, particle = _wind.wind_vizzes({})
    assert (particle["windTileMin"], particle["windTileMax"]) == (_viz.WIND_TILE_MIN_MS, _viz.WIND_TILE_MAX_MS)


@pytest.mark.parametrize("alias,canonical", [("mph", "mi/hr"), ("knots", "kt"), ("kph", "km/hr")])
def test_unit_aliases_work_in_the_legend_label(alias, canonical):
    # geeViz raised KeyError here: the label looked the alias up directly
    viz = {"units": alias}
    speed, particle = _wind.wind_vizzes(viz)
    merged = _wind.merged_wind_viz(viz, speed, particle)
    (label,) = merged["classLegendDict"]
    assert label == f"Wind speed 0-{_wind._trim(_wind.DEFAULT_MAX_SPEED[canonical])} {canonical}"


@pytest.mark.parametrize("u,v,units,speed,direction", [
    (10, 0, "m/s", 10, 270),     # blowing toward the east: from the west
    (0, -10, "km/hr", 36, 0),    # blowing toward the south: from the north
    (-10, 0, "m/s", 10, 90),
    (0, 10, "kt", 10 * 3600 / 1852, 180),
    (5, 5, "mph", math.hypot(5, 5) * 2.236936292054402, 225),
])
def test_speed_direction(u, v, units, speed, direction):
    s, d = _wind.speed_direction(u, v, units)
    assert float(s) == pytest.approx(speed)
    assert float(d) % 360 == pytest.approx(direction)


def test_speed_direction_on_arrays_and_nan():
    s, d = _wind.speed_direction(np.array([3.0, np.nan]), np.array([4.0, 1.0]), "m/s")
    assert s[0] == pytest.approx(5.0) and np.isnan(s[1]) and np.isnan(d[1])
