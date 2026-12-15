import pytest

from georest.sources import features_of, geometry_of

POLY = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
FEAT = {"type": "Feature", "properties": {"NAME": "A"}, "geometry": POLY}
FC = {"type": "FeatureCollection", "features": [FEAT, {**FEAT, "properties": {"NAME": "B"}}]}


class Shape:
    __geo_interface__ = POLY


def test_geometry_dict_is_itself():
    assert geometry_of(POLY) == POLY


def test_feature_gives_its_geometry():
    assert geometry_of(FEAT) == POLY


def test_feature_collection_gives_a_geometry_collection():
    assert geometry_of(FC) == {"type": "GeometryCollection", "geometries": [POLY, POLY]}


def test_geo_interface_is_read():
    assert geometry_of(Shape()) == POLY


def test_box_becomes_a_closed_polygon():
    g = geometry_of([-105, 40, -104, 41])
    assert g["type"] == "Polygon"
    ring = [tuple(p) for p in g["coordinates"][0]]
    assert ring[0] == ring[-1] and (-105, 40) in ring and (-104, 41) in ring


def test_bad_box_is_refused():
    with pytest.raises(ValueError, match="west"):
        geometry_of([-104, 40, -105, 41])


def test_features_of_labels_in_order():
    assert [lb for lb, _ in features_of(FC, label="NAME")] == ["A", "B"]


def test_features_of_without_label():
    assert features_of(FC) == [(None, POLY), (None, POLY)]
    assert features_of(POLY) == [(None, POLY)]
    assert features_of([FEAT, FEAT], label="NAME") == [("A", POLY), ("A", POLY)]


def test_not_a_geometry_names_what_is_accepted():
    with pytest.raises(TypeError, match="__geo_interface__"):
        geometry_of(42)
    with pytest.raises(TypeError, match="__geo_interface__"):
        geometry_of({"type": "Banana"})
