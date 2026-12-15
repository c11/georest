"""STAC results from georest.cloud on the map: a scene row is a layer, a scenes
DataFrame a time lapse (or one mosaic layer), centerObject fits them."""
import json

import pandas as pd
import pytest

pytest.importorskip("rio_tiler")

from georest.view._document import validate  # noqa: E402
from georest.view._inputs import classify  # noqa: E402
from georest.view._map import bounds_of, mapper  # noqa: E402

from ..support import patched_stac  # noqa: E402
from ..test_cloud_open import LULC_ITEM_ASSETS, ROOT, collection, files, row, scene, web_for  # noqa: E402, F401


@pytest.fixture(autouse=True)
def local_files_are_trusted(monkeypatch):
    """These tests stand local COGs in for catalog links."""
    import georest.cloud.open as cloud_open
    monkeypatch.setattr(cloud_open, "ALLOW_LOCAL_FILES", True)


def test_classify_knows_stac_results():
    r = row("a")
    assert classify(r)[0] == "stac"
    assert classify(pd.Series(r))[0] == "stac"
    assert classify(pd.DataFrame([r, row("b")]))[0] == "stac"
    item = scene("a", "lulc", {"data": "https://x/a.tif"})
    assert classify(item)[0] == "stac"
    coll = collection("lulc")
    assert classify(coll)[0] == "stac"
    # a portal search result and plain GeoJSON are what they were
    assert classify({"url": "https://x/arcgis/rest/services/a/MapServer", "type": "Map Service"})[0] == "esri"
    assert classify({"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [0, 0]}})[0] is None


def test_a_scene_row_is_a_layer_with_its_stac_legend(files):  # noqa: F811 - the files fixture, imported
    items = [scene("a", "lulc", {"data": files["full"]})]
    m = mapper()
    with patched_stac(fetch_json=web_for(files, items)):
        m.addLayer(pd.Series(row("a")), {"asset": "data"}, "Land cover")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog" and layer["name"] == "Land cover"
    # the collection's file:values name the classes (no colors: the fallback palette), "No Data" left out
    assert list(layer["viz"]["classLegendDict"]) == ["Trees", "Built area", "Rangeland"]
    assert layer["viz"]["cogClassValues"] == {"Trees": 2, "Built area": 7, "Rangeland": 11}
    assert "asset" not in layer["viz"]


def test_a_scenes_frame_is_a_time_lapse_by_date(files):  # noqa: F811 - the files fixture, imported
    items = [scene("l", "lulc", {"data": files["left"]}, dt="2024-07-01T18:00:00Z", cloud=20),
             scene("r", "lulc", {"data": files["right"]}, dt="2024-07-01T18:05:00Z", cloud=3),
             scene("f", "lulc", {"data": files["full"]}, dt="2024-07-11T18:00:00Z")]
    df = pd.DataFrame([row(i["id"], dt=i["properties"]["datetime"], cloud=i["properties"]["eo:cloud_cover"])
                       for i in reversed(items)])
    m = mapper()
    with patched_stac(fetch_json=web_for(files, items)):
        m.addTimeLapse(df, {"by": "day"}, "July")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog.timelapse"
    assert [f["label"] for f in layer["source"]["frames"]] == ["2024-07-01", "2024-07-11"]
    assert "by" not in layer["viz"]


def test_add_layer_with_a_scenes_frame_is_one_mosaic(files):  # noqa: F811 - the files fixture, imported
    items = [scene("l", "lulc", {"data": files["left"]}, cloud=20), scene("r", "lulc", {"data": files["right"]}, cloud=3)]
    df = pd.DataFrame([row("l", cloud=20), row("r", cloud=3)])
    m = mapper()
    with patched_stac(fetch_json=web_for(files, items)):
        m.addLayer(df, {}, "Mosaic")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog"
    from georest.sources import MosaicSource
    from georest.view import _cogroutes
    assert isinstance(_cogroutes.REGISTRY[layer["source"]["id"]].source, MosaicSource)


def test_center_object_on_scenes_fits_their_boxes():
    df = pd.DataFrame([{**row("a"), "bbox": [-106, 39, -105, 40]}, {**row("b"), "bbox": [-105.5, 39.5, -104, 41]}])
    assert bounds_of(df) == [-106, 39, -104, 41]
    assert bounds_of(df.iloc[0]) == [-106, 39, -105, 40]
    m = mapper()
    m.centerObject(df)
    assert m.document()["view"] == {"bounds": [-106, 39, -104, 41]}


def test_the_document_carries_ids_not_links(files):  # noqa: F811 - the files fixture, imported
    items = [scene("a", "lulc", {"data": files["full"]})]
    m = mapper()
    with patched_stac(fetch_json=web_for(files, items)):
        m.addLayer(row("a"))
    assert "full.tif" not in json.dumps(m.document())


def test_three_stacked_assets_draw_as_rgb_by_default(files):  # noqa: F811 - the files fixture, imported
    it = scene("b", "s2", {"red": files["red"], "green": files["red"], "blue": files["nir"]})
    m = mapper()
    with patched_stac(fetch_json=web_for(files, [it])):
        m.addLayer(row("b", cid="s2"), {"asset": ["red", "green", "blue"], "min": 0, "max": 3000}, "Color")
    (layer,) = validate(m.document())["layers"]
    assert layer["viz"]["bands"] == ["red", "green", "blue"]
    from georest.view import _cogroutes
    assert _cogroutes.REGISTRY[layer["source"]["id"]].plan.mode == "rgb"
