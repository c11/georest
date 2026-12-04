"""A missing value (NaN) in what goes on the map is null in its document:
NaN is not JSON, and a browser refuses the whole document for one (a table
of FIA plots, some with no forest type, left the map blank)."""
import json
import math

import pytest

pd = pytest.importorskip("pandas")


def _strict(text):
    return json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"not JSON: {c}")))


def test_a_table_with_missing_values_maps_with_nulls():
    from georest.view._document import to_json
    from georest.view._map import mapper
    m = mapper()
    df = pd.DataFrame({"name": ["a", None], "share": [0.5, float("nan")],
                       "geometry": [{"type": "Point", "coordinates": [-120, 44]}, {"type": "Point", "coordinates": [-121, 45]}]})
    m.addLayer(df, {}, "Plots")
    doc = _strict(to_json(m.document()))
    props = doc["layers"][-1]["source"]["geojson"]["features"][1]["properties"]
    assert props == {"name": None, "share": None}


def test_any_nan_or_infinity_in_a_document_is_null():
    from georest.view._document import to_json
    doc = _strict(to_json({"a": float("nan"), "b": [1.0, float("inf")], "c": {"d": -math.inf}}))
    assert doc == {"a": None, "b": [1.0, None], "c": {"d": None}}
