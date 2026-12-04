"""One GeoJSON layer colored by a property (FIA plots by species): the viz's
classProperty, class_values and class_palette (class_names optional), as
for an Earth Engine vector. The layer's legend lists the classes, and
"Other" when some features are none of them."""
import pytest

pd = pytest.importorskip("pandas")


def _plots(species):
    return pd.DataFrame({"species": species,
                         "geometry": [{"type": "Point", "coordinates": [-120 - i, 44]} for i in range(len(species))]})


def _layer(df, viz):
    from georest.view._map import mapper
    m = mapper()
    m.addLayer(df, viz, "Plots by species")
    return m.document()["layers"][-1]


def test_a_layer_colored_by_a_property_has_a_class_legend():
    viz = {"classProperty": "species", "class_values": ["Douglas-fir", "ponderosa pine"],
           "class_palette": ["1b9e77", "#d95f02"]}
    layer = _layer(_plots(["Douglas-fir", "ponderosa pine", "grand fir"]), viz)
    legend = layer["viz"]["legend"]
    assert legend["type"] == "classes" and legend["title"] == "Plots by species"
    assert legend["items"] == [{"label": "Douglas-fir", "color": "#1b9e77"}, {"label": "ponderosa pine", "color": "#d95f02"},
                               {"label": "Other", "color": "#9e9e9e"}]
    assert layer["viz"]["strokeColor"] == "9e9e9e"  # what is none of the classes is drawn in it
    assert layer["viz"]["classProperty"] == "species"


def test_names_label_the_classes_and_other_is_left_out_when_nothing_is():
    viz = {"classProperty": "species", "class_values": ["DF", "PP"], "class_palette": ["1b9e77", "d95f02"],
           "class_names": ["Douglas-fir", "ponderosa pine"], "strokeColor": "000000"}
    legend = _layer(_plots(["DF", "PP"]), viz)["viz"]["legend"]
    assert [i["label"] for i in legend["items"]] == ["Douglas-fir", "ponderosa pine"]


def test_classes_are_checked():
    with pytest.raises(ValueError, match="class_palette"):
        _layer(_plots(["a"]), {"classProperty": "species", "class_values": ["a", "b"], "class_palette": ["ff0000"]})
    with pytest.raises(ValueError, match="kind"):
        _layer(_plots(["a"]), {"classProperty": "kind", "class_values": ["a"], "class_palette": ["ff0000"]})


def test_a_layer_with_a_chart_field_answers_chart_area():
    viz = {"chartField": "species"}
    layer = _layer(_plots(["Douglas-fir", "ponderosa pine"]), viz)
    assert layer["viz"]["canAreaChart"] is True and layer["viz"]["chartField"] == "species"
    # colored by a property: charted by it, unless asked otherwise
    colored = _layer(_plots(["a"]), {"classProperty": "species", "class_values": ["a"], "class_palette": ["ff0000"],
                                      "canAreaChart": True})
    assert colored["viz"]["canAreaChart"] is True
    plain = _layer(_plots(["a"]), {})
    assert not plain["viz"].get("canAreaChart")


def test_chart_fields_are_checked():
    with pytest.raises(ValueError, match="chartField 'kind'"):
        _layer(_plots(["a"]), {"chartField": "kind"})
    with pytest.raises(ValueError, match="chartValueField 'ba'"):
        _layer(_plots(["a"]), {"chartField": "species", "chartStatistic": "sum", "chartValueField": "ba"})


def _carbon(values):
    return pd.DataFrame({"tons": values,
                         "geometry": [{"type": "Point", "coordinates": [-120 - i, 44]} for i in range(len(values))]})


def test_a_layer_colored_by_a_number_has_a_ramp_legend():
    layer = _layer(_carbon([5.0, 50.0, 140.0]), {"colorProperty": "tons", "min": 0, "max": 150,
                                                "palette": ["ffffcc", "#41b6c4", "225ea8"]})
    legend = layer["viz"]["legend"]
    assert legend == {"type": "ramp", "title": "Plots by species", "min": 0, "max": 150,
                      "palette": ["#ffffcc", "#41b6c4", "#225ea8"], "labels": ["0", "150"]}
    assert layer["viz"]["palette"] == ["ffffcc", "41b6c4", "225ea8"]


def test_a_number_ramp_defaults_to_the_values_range_and_a_palette():
    viz = _layer(_carbon([5.0, 50.0, 140.0, None]), {"colorProperty": "tons"})["viz"]
    assert (viz["min"], viz["max"]) == (5.0, 140.0)
    assert len(viz["palette"]) >= 2 and viz["legend"]["labels"] == ["5", "140"]
    viz = _layer(_carbon([1.0]), {"colorProperty": "tons", "palette": "000000,ffffff", "min": 0, "max": 2})["viz"]
    assert viz["palette"] == ["000000", "ffffff"]


def test_a_number_ramp_is_checked():
    with pytest.raises(ValueError, match="colorProperty 'kind'"):
        _layer(_carbon([1.0]), {"colorProperty": "kind"})
    with pytest.raises(ValueError, match="numbers"):
        _layer(_plots(["a", "b"]), {"colorProperty": "species"})
