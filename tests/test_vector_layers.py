"""Vector files on the map: a small one goes whole (GeoJSON), a large one is
served by the view server as an ArcGIS feature layer the viewer already
draws, queries and charts (georest.view._vectorroutes)."""
import json

import pytest

gpd = pytest.importorskip("geopandas")
from shapely.geometry import box  # noqa: E402

from georest import vector  # noqa: E402
from georest.view import _vectorroutes as routes  # noqa: E402
from georest.view import mapper  # noqa: E402


@pytest.fixture
def plots_path(tmp_path):
    rows = []
    for i in range(9):
        x, y = -105.30 + 0.05 * (i % 3), 40.00 + 0.05 * (i // 3)
        rows.append({"plot": i, "forest": ["conifer", "aspen", "grass"][i % 3], "acres": float(i),
                     "geometry": box(x, y, x + 0.01, y + 0.01)})
    path = str(tmp_path / "plots.parquet")
    vector.write_vector(gpd.GeoDataFrame(rows, crs=4326), path)
    return path


def _get(path, **q):
    import urllib.parse
    status, body, ctype, _ = routes.handle("GET", path, urllib.parse.urlencode(q))
    assert status == 200, body
    return json.loads(body)


def _served(plots_path, viz=None):
    m = mapper()
    m.addLayer(plots_path, {"serve": True, **(viz or {})}, "Plots")
    layer = m._doc["layers"][-1]
    assert layer["type"] == "vector"
    return layer, f"/vector/{layer['source']['id']}/FeatureServer/0"


# ---- the layer and its features

def test_a_served_layer_describes_itself_as_a_feature_layer(plots_path):
    _, url = _served(plots_path)
    info = _get(url, f="json")
    assert info["type"] == "Feature Layer" and info["geometryType"] == "esriGeometryPolygon"
    assert info["objectIdField"] == "OBJECTID" and info["count"] == 9
    assert {f["name"]: f["type"] for f in info["fields"]}["acres"] == "esriFieldTypeDouble"
    assert info["extent"]["xmin"] == pytest.approx(-105.30)
    assert "geoJSON" in info["supportedQueryFormats"]


def test_features_in_a_web_mercator_tile_as_geojson(plots_path):
    _, url = _served(plots_path)
    import math
    def merc(lon, lat):
        return lon * 20037508.34 / 180, math.log(math.tan((90 + lat) * math.pi / 360)) * 6378137
    (x0, y0), (x1, y1) = merc(-105.31, 39.99), merc(-105.285, 40.015)
    env = {"xmin": x0, "ymin": y0, "xmax": x1, "ymax": y1, "spatialReference": {"wkid": 3857}}
    out = _get(url + "/query", f="geojson", geometry=json.dumps(env), geometryType="esriGeometryEnvelope",
               inSR=3857, outSR=4326, outFields="OBJECTID,forest", where="1=1", returnGeometry="true")
    (feat,) = out["features"]
    assert feat["properties"] == {"OBJECTID": feat["id"], "forest": "conifer"}
    assert feat["geometry"]["type"] == "Polygon"


def test_where_paging_and_attributes_by_id(plots_path):
    _, url = _served(plots_path)
    page = _get(url + "/query", f="geojson", where="acres >= 2", outFields="plot", resultRecordCount=3)
    first = [f["properties"]["plot"] for f in page["features"]]
    assert len(first) == 3 and page["properties"]["exceededTransferLimit"] is True
    rest = _get(url + "/query", f="geojson", where="acres >= 2", outFields="plot", resultOffset=3,
                resultRecordCount=10)
    second = [f["properties"]["plot"] for f in rest["features"]]
    assert sorted(first + second) == [2, 3, 4, 5, 6, 7, 8] and "properties" not in rest
    ids = [f["id"] for f in page["features"]]
    attrs = _get(url + "/query", objectIds=",".join(map(str, ids)), outFields="*", returnGeometry="false")
    assert sorted(f["attributes"]["plot"] for f in attrs["features"]) == sorted(first)
    assert "geometry" not in attrs["features"][0]


def test_chart_area_counts_by_class_in_a_polygon(plots_path):
    _, url = _served(plots_path)
    poly = {"rings": [[[-105.31, 39.99], [-105.15, 39.99], [-105.15, 40.06], [-105.31, 40.06], [-105.31, 39.99]]],
            "spatialReference": {"wkid": 4326}}
    out = _get(url + "/query", geometry=json.dumps(poly), geometryType="esriGeometryPolygon", inSR=4326,
               where="1=1", returnGeometry="false", groupByFieldsForStatistics="forest",
               outStatistics=json.dumps([{"statisticType": "count", "onStatisticField": "OBJECTID",
                                          "outStatisticFieldName": "v"}]))
    counts = {f["attributes"]["forest"]: f["attributes"]["v"] for f in out["features"]}
    assert counts == {"conifer": 2, "aspen": 2, "grass": 2}
    total = _get(url + "/query", geometry=json.dumps(poly), geometryType="esriGeometryPolygon", inSR=4326,
                 outStatistics=json.dumps([{"statisticType": "sum", "onStatisticField": "acres",
                                            "outStatisticFieldName": "v"}]))
    assert total["features"][0]["attributes"]["v"] == pytest.approx(0 + 1 + 2 + 3 + 4 + 5)


def test_a_bad_where_is_the_services_error_not_a_crash(plots_path):
    _, url = _served(plots_path)
    out = _get(url + "/query", f="geojson", where="nope ===")
    assert out["error"]["code"] == 400


# ---- on the map

def test_a_small_file_goes_to_the_map_whole(plots_path):
    m = mapper()
    m.addLayer(plots_path, {"classProperty": "forest", "class_values": ["conifer", "aspen", "grass"],
                            "class_palette": ["1b5e20", "aed581", "fff59d"]})
    layer = m._doc["layers"][-1]
    assert layer["type"] == "geojson" and layer["name"] == "plots"
    assert len(layer["source"]["geojson"]["features"]) == 9
    assert layer["viz"]["legend"]["items"][0]["label"] == "conifer"


def test_a_large_file_is_served_with_its_classes_as_the_renderer(plots_path, monkeypatch):
    monkeypatch.setattr(vector, "SMALL_FEATURES", 5)
    m = mapper()
    m.addLayer(plots_path, {"classProperty": "forest", "class_values": ["conifer", "aspen", "grass"],
                            "class_palette": ["1b5e20", "aed581", "fff59d"], "where": "acres > 0"}, "Plots")
    layer = m._doc["layers"][-1]
    assert layer["type"] == "vector" and layer["viz"]["esri"]["where"] == "acres > 0"
    info = _get(f"/vector/{layer['source']['id']}/FeatureServer/0", f="json")
    r = info["drawingInfo"]["renderer"]
    assert r["type"] == "uniqueValue" and r["field1"] == "forest"
    assert [(i["value"], i["symbol"]["color"][:3]) for i in r["uniqueValueInfos"]] == [
        ("conifer", [27, 94, 32]), ("aspen", [174, 213, 129]), ("grass", [255, 245, 157])]
    assert "classProperty" not in layer["viz"]


def test_a_number_colors_a_served_layer_by_class_breaks(plots_path):
    m = mapper()
    m.addLayer(plots_path, {"serve": True, "colorProperty": "acres", "palette": ["000000", "ffffff"]})
    layer = m._doc["layers"][-1]
    info = _get(f"/vector/{layer['source']['id']}/FeatureServer/0", f="json")
    r = info["drawingInfo"]["renderer"]
    assert r["type"] == "classBreaks" and r["field"] == "acres" and r["minValue"] == 0
    assert r["classBreakInfos"][-1]["classMaxValue"] == 8


def test_store_urls_of_vector_files_are_vectors_not_rasters(tmp_path):
    from georest.view._inputs import classify
    assert classify("gs://b/plots.parquet")[0] == "vector"
    assert classify("s3://b/roads.fgb")[0] == "vector"
    assert classify("gs://b/dem.tif")[0] == "cog"
    assert classify("https://h/ogc/collections/lakes")[0] == "vector"


def test_the_document_carries_the_layer_and_the_view_serves_it(plots_path):
    from georest.view._document import validate
    m = mapper()
    m.addLayer(plots_path, {"serve": True})
    validate(m._doc)


def test_a_saved_page_holds_a_served_layers_features(plots_path, tmp_path):
    m = mapper()
    m.addLayer(plots_path, {"serve": True, "where": "acres >= 4", "classProperty": "forest",
                            "class_values": ["conifer", "aspen", "grass"],
                            "class_palette": ["1b5e20", "aed581", "fff59d"]}, "Plots")
    from georest.view._bake import bake
    doc = bake(m.document(), str(tmp_path / "map.html"))
    layer = doc["layers"][-1]
    assert layer["type"] == "geojson" and len(layer["source"]["geojson"]["features"]) == 5
    assert layer["viz"]["classProperty"] == "forest" and layer["viz"]["class_palette"][0] == "1b5e20"
    m.export_html(str(tmp_path / "map.html"))
    assert "aed581" in (tmp_path / "map.html").read_text(encoding="utf-8")


def test_the_fields_hover_shows_are_fetched_with_a_served_layer(plots_path):
    layer, _ = _served(plots_path, {"hoverFields": ["forest", "acres"], "outFields": ["plot"]})
    assert layer["viz"]["esri"]["outFields"] == ["plot", "forest", "acres"]
    assert layer["viz"]["hoverFields"] == ["forest", "acres"]


def test_add_select_layer_takes_geojson_and_vector_files(plots_path):
    m = mapper()
    m.addSelectLayer(plots_path, {"selectLayerNameProperty": "forest"}, "Plots to pick")
    layer = m._doc["layers"][-1]
    assert layer["type"] == "geojson" and layer["name"] == "Plots to pick"
    assert layer["viz"]["selectLayer"] is True and layer["viz"]["selectLayerNameProperty"] == "forest"
    assert len(layer["source"]["geojson"]["features"]) == 9
    assert ["showSelectLayerAreaCharting"] in m._doc["commands"]


def test_a_select_layer_is_picked_from_whole_features(plots_path, monkeypatch):
    monkeypatch.setattr(vector, "SMALL_FEATURES", 5)
    m = mapper()
    with pytest.raises(ValueError, match="where"):
        m.addSelectLayer(plots_path, {}, "Too many to pick")
    m.addSelectLayer(plots_path, {"where": "acres < 3"}, "Some")
    assert len(m._doc["layers"][-1]["source"]["geojson"]["features"]) == 3


def test_a_portal_search_result_for_a_file_opens_as_a_vector_file():
    from georest.view._inputs import classify
    hit = {"id": "abc123", "title": "States", "type": "Shapefile", "url": "",
           "data_url": "https://www.arcgis.com/sharing/rest/content/items/abc123/data",
           "_raw": {"name": "states.zip"}}
    kind, value = classify(hit)
    assert kind == "vector" and value == "https://www.arcgis.com/sharing/rest/content/items/abc123/data?georest_format=.zip"
    csv = {**hit, "type": "CSV", "_raw": {"name": "quakes.csv"}}
    assert classify(csv)[1].endswith("georest_format=.csv")
    kml = {**hit, "type": "KML", "_raw": {"name": "zones.kmz"}}
    assert classify(kml)[1].endswith("georest_format=.kmz")
    with pytest.raises(ValueError, match="no service url"):
        classify({"id": "x", "title": "A web map", "type": "Web Map", "url": ""})
