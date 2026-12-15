"""A time lapse of vectors: Map.addTimeLapse with {label: GeoJSON or table},
one frame per label (FIA plots by evaluation, counties by year). Colored and
charted as a GeoJSON layer is (classProperty, colorProperty, chartField),
with one legend over every frame."""
import pytest

pd = pytest.importorskip("pandas")


def _frame(values, prop="tons"):
    return pd.DataFrame({prop: values, "geometry": [{"type": "Point", "coordinates": [-120 - i, 44]}
                                                     for i in range(len(values))]})


def _doc(frames, viz=None, name="Carbon"):
    from georest.view._map import mapper
    m = mapper()
    m.addTimeLapse(frames, viz, name)
    return m.document()["layers"][-1]


def test_vector_frames_make_a_geojson_time_lapse():
    layer = _doc({"2015": _frame([5.0, 50.0]), "2020": _frame([10.0, 140.0])})
    assert layer["type"] == "geojson.timelapse" and layer["name"] == "Carbon"
    frames = layer["source"]["frames"]
    assert [f["label"] for f in frames] == ["2015", "2020"]
    assert frames[1]["geojson"]["type"] == "FeatureCollection"
    assert frames[1]["geojson"]["features"][1]["properties"]["tons"] == 140.0


def test_one_ramp_over_every_frame():
    viz = _doc({"2015": _frame([5.0, 50.0]), "2020": _frame([10.0, 140.0])}, {"colorProperty": "tons"})["viz"]
    assert (viz["min"], viz["max"]) == (5.0, 140.0) and viz["legend"]["type"] == "ramp"


def test_classes_and_charting_as_for_a_geojson_layer():
    frames = {"2015": _frame(["pine", "fir"], "species"), "2020": _frame(["fir", "oak"], "species")}
    viz = _doc(frames, {"classProperty": "species", "class_values": ["pine", "fir"],
                        "class_palette": ["1b9e77", "d95f02"], "chartField": "species"})["viz"]
    assert [i["label"] for i in viz["legend"]["items"]] == ["pine", "fir", "Other"]
    assert viz["canAreaChart"] is True
    with pytest.raises(ValueError, match="chartField 'kind'"):
        _doc(frames, {"chartField": "kind"})


def test_styles_over_every_frame_as_for_a_geojson_layer():
    frames = {"2015": _frame(["pine", "fir"], "species"), "2020": _frame(["fir", "oak"], "species")}
    viz = _doc(frames, {"classProperty": "species", "class_values": ["pine", "fir"],
                        "class_palette": ["1b9e77", "d95f02"], "styles": {"fir": {"strokeWeight": 6}}})["viz"]
    assert viz["styleProperty"] == "species" and viz["styles"] == {"fir": {"strokeWeight": 6}}
    assert viz["legend"]["type"] == "symbols"
    assert [i["label"] for i in viz["legend"]["items"]] == ["pine", "fir", "Other"]


def test_geojson_frames_and_a_list_of_features_work_too():
    gj = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"a": 1},
                                                     "geometry": {"type": "Point", "coordinates": [0, 0]}}]}
    layer = _doc({2019: gj, 2020: gj["features"]})
    assert [f["label"] for f in layer["source"]["frames"]] == ["2019", "2020"]


def test_the_document_takes_the_new_type():
    from georest.view._document import LAYER_TYPES
    assert "geojson.timelapse" in LAYER_TYPES
