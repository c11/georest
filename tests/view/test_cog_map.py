"""COG layers in georest's Map: addLayer, addTimeLapse, wind, and view()."""
import json
import os

import pytest

pytest.importorskip("rio_tiler")

from georest.cog import COGSource  # noqa: E402
from georest.sources import Collection  # noqa: E402
from georest.view import _cogroutes, _map  # noqa: E402
from georest.view._document import validate  # noqa: E402
from georest.view._inputs import classify  # noqa: E402
from georest.view._map import mapper  # noqa: E402

from ..cog.conftest import TRANSFORM, write_landcover  # noqa: E402


@pytest.fixture
def lc(tmp_path):
    return write_landcover(tmp_path / "lc2019.tif", seed=0)


@pytest.fixture
def lc2(tmp_path):
    return write_landcover(tmp_path / "lc2020.tif", seed=1)


@pytest.fixture
def uv(tmp_path):
    import numpy as np

    from georest.cog import write_cog
    a = np.stack([np.full((64, 64), 10.0, "float32"), np.zeros((64, 64), "float32")])
    return write_cog(a, tmp_path / "uv.tif", TRANSFORM, "EPSG:5070", band_names=["u", "v"])


# ---- classify ----

def test_classify_knows_cogs(lc, tmp_path):
    assert classify(lc) == ("cog", lc)
    assert classify("https://example.com/data/dem.tif")[0] == "cog"
    assert classify("https://example.com/data/dem.TIFF?x=1")[0] == "cog"
    assert classify("s3://bucket/key.tif")[0] == "cog"
    assert classify("gs://bucket/any/key")[0] == "cog"
    assert classify("/vsicurl/https://example.com/x")[0] == "cog"
    src = COGSource(lc)
    assert classify(src) == ("cog", src)


def test_a_missing_local_tif_says_no_file_not_earth_engine(tmp_path):
    missing = str(tmp_path / "typo.tif")
    with pytest.raises(ValueError, match="No file at"):
        classify(missing)
    with pytest.raises(ValueError, match="No file at"):
        classify("data/landcvoer_2019.tif")


def test_geeviz_can_keep_asset_ids_that_end_in_tif():
    # geeViz: a string that is not a file and matches the asset pattern
    # stays an Earth Engine asset id
    assert classify("projects/x/assets/y.tif", missing_tif_as_asset=True) == ("asset", "projects/x/assets/y.tif")
    assert classify("projects/x/assets/y")[0] == "asset"


# ---- addLayer ----

def test_add_layer_makes_a_cog_layer_with_the_file_legend(lc):
    m = mapper()
    m.addLayer(lc, {}, "Land cover")
    doc = validate(m.document())
    (layer,) = doc["layers"]
    assert layer["type"] == "cog" and layer["name"] == "Land cover"
    assert layer["viz"]["classLegendDict"] == {"Forest": "228b22", "Water": "1f78b4"}
    assert layer["viz"]["cogClassValues"] == {"Forest": 1, "Water": 2}
    sid = layer["source"]["id"]
    assert sid in _cogroutes.REGISTRY
    w, s, e, n = layer["source"]["bounds"]
    assert w < e and s < n
    assert 14 <= layer["source"]["maxZoom"] <= 20  # 30 m pixels


def test_layer_type_cog_forces_a_url_without_tif(monkeypatch, lc):
    seen = []
    monkeypatch.setattr(_map, "_open_cog", lambda obj, env: seen.append((obj, env)) or COGSource(lc))
    m = mapper()
    m.addLayer("https://example.com/data/get?id=7", {"layerType": "cog", "gdal": {"GDAL_HTTP_UNSAFESSL": "YES"}})
    assert seen == [("https://example.com/data/get?id=7", {"GDAL_HTTP_UNSAFESSL": "YES"})]
    viz = m.document()["layers"][0]["viz"]
    assert "gdal" not in viz and "layerType" not in viz


def test_a_bad_viz_is_refused_before_the_map_is_drawn(tmp_path):
    import numpy as np

    from georest.cog import write_cog
    p = write_cog(np.ones((8, 8), "float32"), tmp_path / "f.tif", TRANSFORM, "EPSG:5070")
    with pytest.raises(ValueError, match="min and max"):
        mapper().addLayer(p, {"palette": "000000,ffffff"})


# ---- time lapses ----

def test_add_time_lapse_from_a_dict_keeps_labels(lc, lc2):
    m = mapper()
    m.addTimeLapse({"2019": lc, "2020": lc2}, {}, "Land cover")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog.timelapse"
    assert [f["label"] for f in layer["source"]["frames"]] == ["2019", "2020"]
    assert all(f["id"] in _cogroutes.REGISTRY for f in layer["source"]["frames"])
    assert layer["viz"]["classLegendDict"] == {"Forest": "228b22", "Water": "1f78b4"}


def test_add_time_lapse_from_a_list_or_collection(lc, lc2):
    m = mapper()
    m.addTimeLapse([lc, lc2])
    m.addTimeLapse(Collection({"a": COGSource(lc), "b": COGSource(lc2)}))
    a, b = validate(m.document())["layers"]
    assert [f["label"] for f in a["source"]["frames"]] == ["lc2019", "lc2020"]
    assert [f["label"] for f in b["source"]["frames"]] == ["a", "b"]


# ---- wind ----

def test_add_wind_layer_from_a_cog(uv):
    m = mapper()
    m.addWindLayer(uv, {"units": "mph"})
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog" and layer["name"] == "Wind"
    v = layer["viz"]
    assert v["windParticles"] is True and v["windSpeedRaster"] is True
    assert (v["windTileMin"], v["windTileMax"]) == (-40.0, 40.0)
    assert v["windUnits"] == "mi/hr"
    assert _cogroutes.REGISTRY[layer["source"]["id"]].wind_units == "mi/hr"


def test_add_wind_time_lapse_from_cogs(uv, tmp_path):
    import shutil
    other = str(tmp_path / "uv2.tif")
    shutil.copy(uv, other)
    m = mapper()
    m.addWindTimeLapse({"00Z": uv, "01Z": other})
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog.timelapse" and layer["viz"]["windParticles"] is True
    assert [f["label"] for f in layer["source"]["frames"]] == ["00Z", "01Z"]


def test_wind_tiles_are_served_at_every_zoom(uv):
    # the particles fetch a URL per tile; a layer drawn scaled up past its
    # maxZoom hands them an object instead, and the wind stops
    m = mapper()
    m.addWindLayer(uv)
    m.addWindTimeLapse([uv, uv])
    assert [lay["source"]["maxZoom"] for lay in m.document()["layers"]] == [24, 24]


def test_wind_without_a_cog_still_points_to_geeviz():
    with pytest.raises(NotImplementedError, match="geeViz"):
        mapper().addWindLayer(None)


# ---- view ----

def test_a_notebook_map_with_a_cog_frames_from_the_local_server(monkeypatch, lc):
    shown = {"frame": [], "inline": []}
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_colab_base", lambda port: None)
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: shown["frame"].append(url))
    monkeypatch.setattr(_map, "_display_html", shown["inline"].append)
    m = mapper()
    m.addLayer(lc)
    url = m.view()
    assert shown["inline"] == [] and shown["frame"] == [url] and url.startswith("http://127.0.0.1:")
    from georest.view._server import server
    key = url.split("doc=/maps/")[1][:-len(".json")]
    doc = json.loads(server().docs[key])
    assert doc["cog"] == {"base": server().base}


def test_in_colab_the_map_and_tiles_go_through_the_port_proxy(monkeypatch, lc):
    shown = []
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_colab_base", lambda port: f"https://abc-{port}-colab.example")
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: shown.append(url))
    m = mapper()
    m.addLayer(lc)
    url = m.view()
    assert url.startswith("https://abc-") and shown == [url]
    from georest.view._server import server
    key = url.split("doc=/maps/")[1][:-len(".json")]
    assert json.loads(server().docs[key])["cog"]["base"].startswith("https://abc-")


def test_a_map_without_cogs_is_still_framed_inline(monkeypatch):
    monkeypatch.setenv("GEOREST_VIEW_ASSETS", "cdn")  # as a published install does
    shown = []
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_display_html", shown.append)
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: pytest.fail("framed from the server"))
    m = mapper()
    m.addLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    assert m.view() is None and len(shown) == 1


def test_the_document_never_holds_a_path_or_url(lc):
    m = mapper()
    m.addLayer(lc)
    text = json.dumps(m.document())
    assert os.path.basename(lc) not in text and "lc2019" not in text


# ---- centerObject on anything with bounds ----

def _close(a, b):
    return all(abs(x - y) < 1e-9 for x, y in zip(a, b))


def test_center_object_on_a_cog_path_source_and_layer_name(lc, lc2):
    bounds = list(COGSource(lc).describe().bounds_4326)
    for obj in (lc, COGSource(lc)):
        m = mapper()
        m.centerObject(obj)
        assert _close(m.document()["view"]["bounds"], bounds)
    m = mapper()
    m.addLayer(lc, {}, "Land cover")
    m.centerObject("Land cover")
    assert _close(m.document()["view"]["bounds"], bounds)


def test_center_object_on_a_series_covers_every_item(lc, tmp_path):
    import numpy as np

    from georest.cog import write_cog
    from rasterio.transform import from_origin
    far = write_cog(np.ones((8, 8), "uint8"), tmp_path / "far.tif", from_origin(-700000.0, 2000000.0, 30, 30),
                    "EPSG:5070", nodata=0)
    a, b = COGSource(lc).describe().bounds_4326, COGSource(far).describe().bounds_4326
    union = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
    for obj in ([lc, far], {"x": lc, "y": far}, Collection({"x": COGSource(lc), "y": COGSource(far)})):
        m = mapper()
        m.centerObject(obj)
        assert _close(m.document()["view"]["bounds"], union), obj


def test_center_object_on_a_rasterio_dataset(lc):
    import rasterio
    with rasterio.open(lc) as ds:
        m = mapper()
        m.centerObject(ds)
    assert _close(m.document()["view"]["bounds"], COGSource(lc).describe().bounds_4326)


def test_center_object_with_a_zoom_centers_there(lc):
    w, s, e, n = COGSource(lc).describe().bounds_4326
    m = mapper()
    m.centerObject(lc, zoom=12)
    view = m.document()["view"]
    assert view["zoom"] == 12 and _close(view["center"], [(w + e) / 2, (s + n) / 2])


def test_center_object_on_something_without_bounds_says_so():
    with pytest.raises(ValueError, match="bounds"):
        mapper().centerObject(42)


def test_a_db_layer_carries_db_in_its_document(tmp_path):
    import numpy as np

    from georest.cog import write_cog
    vv = write_cog(np.full((64, 64), 0.1, "float32"), tmp_path / "vv.tif", TRANSFORM, "EPSG:5070",
                   band_names=["vv"], nodata=-32768)
    m = mapper()
    m.addLayer(vv, {"db": True, "min": -25, "max": 0}, "VV")
    (layer,) = validate(m.document())["layers"]
    assert layer["viz"]["db"] is True and layer["viz"]["min"] == -25


def test_resample_reaches_the_layer_the_server_draws(tmp_path):
    import numpy as np

    from georest.cog import write_cog
    t = write_cog(np.linspace(0, 30, 64 * 64, dtype="float32").reshape(64, 64), tmp_path / "t.tif", TRANSFORM,
                  "EPSG:5070", band_names=["temperature"])
    m = mapper()
    m.addLayer(t, {"min": 0, "max": 30, "resample": "bicubic"}, "Temperature")
    m.addTimeLapse({"a": t, "b": t}, {"min": 0, "max": 30, "resample": "bilinear"}, "Series")
    layer, series = validate(m.document())["layers"]
    assert _cogroutes.REGISTRY[layer["source"]["id"]].plan.resampling == "cubic"
    assert {_cogroutes.REGISTRY[f["id"]].plan.resampling for f in series["source"]["frames"]} == {"bilinear"}
    assert layer["viz"]["resample"] == "bicubic"


def test_with_georest_view_bake_a_notebook_cog_map_is_framed_inline_with_its_tiles(monkeypatch, lc):
    """A notebook run to be published (GEOREST_VIEW_BAKE set to a tile budget)
    saves its COG maps inline, tiles baked in, as maps without COGs are: a
    frame from the local server shows nothing once the kernel is gone."""
    monkeypatch.setenv("GEOREST_VIEW_ASSETS", "cdn")
    monkeypatch.setenv("GEOREST_VIEW_BAKE", "40")
    shown = []
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_display_html", shown.append)
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: pytest.fail("framed from the server"))
    m = mapper()
    m.addLayer(lc)
    assert m.view() is None and len(shown) == 1
    assert shown[0].startswith("<iframe srcdoc=") and "data:image/png;base64," in shown[0]


def test_without_georest_view_bake_a_notebook_cog_map_still_uses_the_server(monkeypatch, lc):
    monkeypatch.setenv("GEOREST_VIEW_ASSETS", "cdn")
    monkeypatch.delenv("GEOREST_VIEW_BAKE", raising=False)
    shown = []
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_colab_base", lambda port: None)
    monkeypatch.setattr(_map, "_display_html", lambda h: pytest.fail("baked inline"))
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: shown.append(url))
    m = mapper()
    m.addLayer(lc)
    assert m.view().startswith("http://127.0.0.1:") and len(shown) == 1


def test_with_georest_view_bake_a_map_too_big_to_save_is_framed_from_the_server(monkeypatch, tmp_path, capsys):
    """A layer a saved page cannot hold (a served vector file of millions of
    features) is not an error in a notebook run to be published: the map is
    framed from the local server, as a lidar map is, and the run says why."""
    import json as _json

    from georest.view import _bake
    pts = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"n": i}, "geometry": {"type": "Point", "coordinates": [-105 + i / 10, 40]}}
        for i in range(3)]}
    path = tmp_path / "points.geojson"
    path.write_text(_json.dumps(pts))
    monkeypatch.setattr(_bake, "VECTOR_BAKE_MAX", 2)
    monkeypatch.setenv("GEOREST_VIEW_ASSETS", "cdn")
    monkeypatch.setenv("GEOREST_VIEW_BAKE", "40")
    framed = []
    monkeypatch.setattr(_map, "_in_notebook", lambda: True)
    monkeypatch.setattr(_map, "_colab_base", lambda port: None)
    monkeypatch.setattr(_map, "_display_html", lambda h: pytest.fail("baked inline"))
    monkeypatch.setattr(_map, "_display_frame", lambda url, h: framed.append(url))
    m = mapper()
    m.addLayer(str(path), {"serve": True}, "Points")
    url = m.view()
    assert url.startswith("http://127.0.0.1:") and framed == [url]
    assert "more than a saved page holds" in capsys.readouterr().out
