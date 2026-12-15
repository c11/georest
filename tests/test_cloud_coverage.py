"""stac.coverage: how much of an area each date's scenes cover, from their
footprints; to_collection(cover=...) keeps only the dates that cover it."""
from __future__ import annotations

import pytest

from georest.cloud import stac

AREA = [0.0, 0.0, 2.0, 1.0]


def box(w, s, e, n):
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def row(i, dt, geom):
    return {"catalog": "https://stac.example.org/api", "collection": "s1", "id": i, "datetime": dt,
            "geometry": geom, "cloud_cover": None}


ROWS = [row("west", "2019-03-18T00:13:00Z", box(-1, -1, 1, 2)),      # the west half
        row("east", "2019-03-18T00:14:00Z", box(1, -1, 3, 2)),       # the east half, same day
        row("half", "2019-03-30T00:13:00Z", box(-1, -1, 1, 2)),      # west only
        row("tilted", "2019-04-11T00:13:00Z",                         # a slanted swath edge
            {"type": "Polygon", "coordinates": [[[0, -1], [3, -1], [3, 2], [2, 2], [0, -1]]]})]


def test_coverage_per_date_from_footprints():
    cov = stac.coverage(ROWS, AREA)
    assert list(cov.index) == ["2019-03-18", "2019-03-30", "2019-04-11"]
    assert cov["2019-03-18"] == pytest.approx(1.0)
    assert cov["2019-03-30"] == pytest.approx(0.5, abs=0.02)
    # the edge runs from (0, -1) to (2, 2), so x = 2/3 (y + 1): west of it lies an area of
    # the integral of 2/3 (y + 1) over y from 0 to 1, which is 1 of the area's 2
    assert cov["2019-04-11"] == pytest.approx(0.5, abs=0.02)


def test_coverage_of_a_polygon_area_and_by_month():
    tri = {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [0, 1], [0, 0]]]}  # the west-leaning triangle
    cov = stac.coverage(ROWS, tri, by="month")
    assert cov["2019-03"] == pytest.approx(1.0)
    assert cov["2019-04"] < 1.0


def test_a_scene_without_a_footprint_uses_its_bbox():
    r = row("b", "2019-03-18T00:13:00Z", None)
    r["bbox"] = [-1, -1, 3, 2]
    assert stac.coverage([r], AREA)["2019-03-18"] == pytest.approx(1.0)


def test_to_collection_keeps_only_dates_that_cover_the_area(monkeypatch):
    pytest.importorskip("rio_tiler")
    from georest.cloud import open as cloud_open
    opened = []
    monkeypatch.setattr(cloud_open, "_open", lambda r, asset, docs: opened.append(r["id"]) or r["id"])
    monkeypatch.setattr(cloud_open, "_collection_doc", lambda c, k: {})
    with pytest.warns(UserWarning, match="2019-03-30.*2019-04-11|2019-04-11.*2019-03-30"):
        col = cloud_open.to_collection(ROWS, "vv", cover=AREA)
    assert col.labels == ["2019-03-18"]
    assert sorted(opened) == ["east", "west"]


def test_the_area_can_be_a_feature_collection_as_search_takes():
    """stac.search(intersects=...) takes a FeatureCollection (a fire perimeter
    from EDW); the coverage of the same area takes it too, all its polygons
    together (the two triangles make up the whole box)."""
    west = {"type": "Feature", "properties": {},
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [0, 1], [0, 0]]]}}
    east = {"type": "Feature", "properties": {},
            "geometry": {"type": "MultiPolygon", "coordinates": [[[[2, 0], [2, 1], [0, 1], [2, 0]]]]}}
    area = {"type": "FeatureCollection", "features": [west, east]}
    cov = stac.coverage(ROWS, area)
    assert cov["2019-03-18"] == pytest.approx(1.0)
    assert cov["2019-03-30"] == pytest.approx(0.5, abs=0.02)
    # a GeometryCollection of the same two shapes is the same area
    geoms = {"type": "GeometryCollection", "geometries": [west["geometry"], east["geometry"]]}
    assert stac.coverage(ROWS, geoms)["2019-03-30"] == pytest.approx(0.5, abs=0.02)


def test_an_area_with_no_polygon_is_refused():
    with pytest.raises(ValueError, match="polygon"):
        stac.coverage(ROWS, {"type": "FeatureCollection", "features": []})
