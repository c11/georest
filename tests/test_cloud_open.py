"""georest.cloud.open: scenes and collections found with stac, opened as
sources (one asset, several as bands, mosaics per date). Asset links point at
local COGs written here, served through patched_stac."""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("rio_tiler")

from rasterio.transform import from_origin  # noqa: E402

from georest.cloud import open as cloud_open  # noqa: E402
from georest.cloud import stac  # noqa: E402
from georest.cloud._static import absolute  # noqa: E402
from georest.cog import COGSource, write_cog  # noqa: E402
from georest.sources import Collection, MosaicSource, StackSource  # noqa: E402

from .cog.conftest import TRANSFORM  # noqa: E402
from .cog.test_source import inner_box, lonlat_of  # noqa: E402
from .support import patched_stac  # noqa: E402

ROOT = "https://stac.example.org/api"
COG = "image/tiff; application=geotiff; profile=cloud-optimized"


class Web:
    def __init__(self, table):
        self.table = {k.rstrip("/"): v for k, v in table.items()}

    def __call__(self, url, params=None, *a, **k):
        hit = self.table.get(url.split("?")[0].rstrip("/"))
        if hit is None:
            from georest.cloud._http import CloudError
            raise CloudError(f"{url}: 404")
        return json.loads(json.dumps(hit))


def scene(iid, cid, assets, dt="2024-07-01T18:00:00Z", cloud=5.0):
    return {"type": "Feature", "stac_version": "1.0.0", "id": iid, "collection": cid,
            "bbox": [-106, 39, -104, 41], "properties": {"datetime": dt, "eo:cloud_cover": cloud},
            "links": [], "assets": {k: {"href": v, "type": COG, "roles": ["data"]} for k, v in assets.items()}}


def collection(cid, item_assets=None):
    return {"type": "Collection", "id": cid, "title": cid, "description": "", "license": "CC-BY-4.0",
            "extent": {"spatial": {"bbox": [[-106, 39, -104, 41]]}, "temporal": {"interval": [[None, None]]}},
            "links": [], "item_assets": item_assets or {}}


def row(iid, cid="lulc", dt="2024-07-01T18:00:00Z", cloud=5.0):
    return {"catalog": ROOT, "collection": cid, "id": iid, "datetime": dt, "cloud_cover": cloud}


@pytest.fixture(autouse=True)
def local_files_are_trusted(monkeypatch):
    """These tests stand local COGs in for catalog links."""
    monkeypatch.setattr(cloud_open, "ALLOW_LOCAL_FILES", True)


@pytest.fixture
def files(tmp_path):
    def lc(name, value, cols=slice(None)):
        a = np.zeros((64, 64), "uint8")
        a[:, cols] = value
        return write_cog(a, tmp_path / name, TRANSFORM, "EPSG:5070", nodata=0)

    red = write_cog(np.full((64, 64), 100, "uint16"), tmp_path / "red.tif", TRANSFORM, "EPSG:5070", nodata=0)
    nir = write_cog(np.full((32, 32), 300, "uint16"), tmp_path / "nir.tif",
                    from_origin(TRANSFORM.c, TRANSFORM.f, 60, 60), "EPSG:5070", nodata=0)
    return {"red": red, "nir": nir, "left": lc("left.tif", 2, slice(0, 32)), "right": lc("right.tif", 7, slice(32, 64)),
            "full": lc("full.tif", 11)}


LULC_ITEM_ASSETS = {"data": {"type": COG, "file:values": [
    {"values": [0], "summary": "No Data"}, {"values": [2], "summary": "Trees"},
    {"values": [7], "summary": "Built area"}, {"values": [11], "summary": "Rangeland"}]}}


def web_for(files, items):
    t = {ROOT + "/collections/lulc": collection("lulc", LULC_ITEM_ASSETS),
         ROOT + "/collections/s2": collection("s2")}
    for it in items:
        t[f"{ROOT}/collections/{it['collection']}/items/{it['id']}"] = it
    return Web(t)


def test_open_one_cog_asset(files):
    it = scene("a", "lulc", {"data": files["full"]})
    with patched_stac(fetch_json=web_for(files, [it])):
        src = cloud_open.open_asset(row("a"))
    assert isinstance(src, COGSource)
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == 11


def test_stac_classes_become_the_legend_with_the_io_palette(files):
    it = scene("a", "io-lulc-annual-v02", {"data": files["full"]})
    t = web_for(files, [it])
    t.table[ROOT + "/collections/io-lulc-annual-v02"] = collection("io-lulc-annual-v02", LULC_ITEM_ASSETS)
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="io-lulc-annual-v02"))
    (band,) = src.describe().bands
    classes = src.describe().classes[band]
    assert classes == {2: ("Trees", "#397d49"), 7: ("Built area", "#c4281b"), 11: ("Rangeland", "#e3e2c3")}


def test_open_a_list_stacks_bands_named_by_asset_on_the_first_grid(files):
    it = scene("b", "s2", {"red": files["red"], "nir": files["nir"]})
    with patched_stac(fetch_json=web_for(files, [it])):
        src = cloud_open.open_asset(row("b", cid="s2"), ["red", "nir"])
    assert isinstance(src, StackSource) and src.describe().bands == ("red", "nir")
    win = src.read(inner_box())
    assert win.data.shape[0] == 2 and win.scale_m == pytest.approx(30.0)
    assert float(win.data[0].mean()) == 100 and float(win.data[1].mean()) == 300
    lon, lat = lonlat_of(30, 30)
    df = src.sample_points([lon], [lat])
    assert df.loc[0, "red"] == 100 and df.loc[0, "nir"] == 300


def test_a_vector_asset_opens_as_a_vector_source(files):
    from georest.vector import VectorSource
    it = scene("c", "s2", {"red": files["red"]})
    it["assets"]["table"] = {"href": "https://x/t.parquet", "type": "application/vnd.apache.parquet"}
    it["assets"]["roads"] = {"href": "https://x/roads", "type": "application/flatgeobuf"}
    with patched_stac(fetch_json=web_for(files, [it])):
        table = cloud_open.open_asset(row("c", cid="s2"), "table")
        roads = cloud_open.open_asset(row("c", cid="s2"), "roads")
    assert isinstance(table, VectorSource) and table.src == "https://x/t.parquet"
    assert isinstance(roads, VectorSource) and roads.src.endswith("georest_format=.fgb")


def test_an_unknown_asset_names_the_ones_there(files):
    it = scene("c", "s2", {"red": files["red"]})
    with patched_stac(fetch_json=web_for(files, [it])), pytest.raises(KeyError, match="red"):
        cloud_open.open_asset(row("c", cid="s2"), "blue")


def test_items_on_one_date_become_one_mosaic_frame(files):
    items = [scene("l", "lulc", {"data": files["left"]}, dt="2024-07-01T18:00:00Z", cloud=20),
             scene("r", "lulc", {"data": files["right"]}, dt="2024-07-01T18:05:00Z", cloud=3),
             scene("f", "lulc", {"data": files["full"]}, dt="2024-07-11T18:00:00Z")]
    rows = [row(i["id"], dt=i["properties"]["datetime"], cloud=i["properties"]["eo:cloud_cover"]) for i in items]
    rows.reverse()  # newest first, as stac.search returns by default
    with patched_stac(fetch_json=web_for(files, items)):
        col = cloud_open.to_collection(rows)
    assert isinstance(col, Collection) and col.labels == ["2024-07-01", "2024-07-11"]
    first = dict(col)["2024-07-01"]
    assert isinstance(first, MosaicSource)
    # least cloudy first: the right half comes from "r", the left from "l"
    lon_l, lat_l = lonlat_of(30, 10)
    lon_r, lat_r = lonlat_of(30, 50)
    df = first.sample_points([lon_l, lon_r], [lat_l, lat_r])
    assert df.iloc[:, 1].tolist() == [2, 7]


def test_group_by_month(files):
    items = [scene("x", "lulc", {"data": files["full"]}, dt="2024-07-01T18:00:00Z"),
             scene("y", "lulc", {"data": files["full"]}, dt="2024-07-21T18:00:00Z"),
             scene("z", "lulc", {"data": files["full"]}, dt="2024-08-02T18:00:00Z")]
    rows = [row(i["id"], dt=i["properties"]["datetime"]) for i in items]
    with patched_stac(fetch_json=web_for(files, items)):
        col = cloud_open.to_collection(rows, by="month")
    assert col.labels == ["2024-07", "2024-08"]


def test_vsi_hrefs_are_kept_as_they_are():
    assert absolute("/vsis3/bucket/key.tif", "https://x.example/a/item.json") == "/vsis3/bucket/key.tif"
    assert absolute("./b.tif", "https://x.example/a/item.json") == "https://x.example/a/b.tif"


def test_open_asset_is_exposed_on_georest_cloud():
    import georest.cloud as gc
    assert gc.open_asset is cloud_open.open_asset and gc.to_collection is cloud_open.to_collection
    assert stac is not None


def test_a_multiband_file_takes_its_band_names_from_stac(tmp_path):
    img = write_cog(np.stack([np.full((64, 64), v, "uint8") for v in (10, 20, 30, 40)]), tmp_path / "naip.tif",
                    TRANSFORM, "EPSG:5070")  # no band descriptions: b1..b4 in the file
    eo = [{"name": n.title(), "common_name": n} for n in ("red", "green", "blue", "nir")]
    it = scene("n", "naip", {"image": img})
    t = web_for({}, [it])
    t.table[ROOT + "/collections/naip"] = collection("naip", {"image": {"type": COG, "eo:bands": eo}})
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("n", cid="naip"), "image")
    assert src.describe().bands == ("red", "green", "blue", "nir")
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).loc[0, "nir"] == 40


def test_stac_11_bands_and_a_count_mismatch(tmp_path):
    img = write_cog(np.stack([np.full((64, 64), 1, "uint8")] * 2), tmp_path / "two.tif", TRANSFORM, "EPSG:5070")
    t = web_for({}, [scene("a", "c11", {"data": img}), scene("b", "bad", {"data": img})])
    t.table[ROOT + "/collections/c11"] = collection("c11", {"data": {"bands": [{"name": "HH"}, {"name": "HV"}]}})
    t.table[ROOT + "/collections/bad"] = collection("bad", {"data": {"eo:bands": [{"common_name": "red"}]}})
    with patched_stac(fetch_json=t):
        assert cloud_open.open_asset(row("a", cid="c11"), "data").describe().bands == ("HH", "HV")
        # one name for two bands: the file's own names stay
        assert cloud_open.open_asset(row("b", cid="bad"), "data").describe().bands == ("b1", "b2")


def test_to_collection_fetches_the_collection_once(files):
    items = [scene(i, "lulc", {"data": files["full"]}, dt=f"2024-07-{d:02d}T18:00:00Z")
             for i, d in (("x", 1), ("y", 2), ("z", 3), ("w", 3))]
    rows = [row(i["id"], dt=i["properties"]["datetime"]) for i in items]
    web = web_for(files, items)
    seen = []

    def counting(url, *a, **k):
        seen.append(url.split("?")[0].rstrip("/"))
        return web(url, *a, **k)

    with patched_stac(fetch_json=counting):
        col = cloud_open.to_collection(rows)
    assert col.labels == ["2024-07-01", "2024-07-02", "2024-07-03"]
    assert seen.count(ROOT + "/collections/lulc") == 1
    assert sorted(u for u in seen if "/items/" in u) == sorted(f"{ROOT}/collections/lulc/items/{i}" for i in "xyzw")


def test_classes_in_the_items_own_stac_1_1_bands_become_the_legend(files):
    # TreeMap's catalog: no item_assets, the classes on the item's asset, inside "bands"
    it = scene("a", "treemap", {"FORTYPCD": files["full"]})
    it["assets"]["FORTYPCD"]["bands"] = [{"name": "FORTYPCD", "classification:classes": [
        {"value": 11, "name": "Ponderosa pine", "color_hint": "1B9E77"},
        {"value": 7, "name": "Lodgepole pine"},
    ]}]
    t = web_for(files, [it])
    t.table[ROOT + "/collections/treemap"] = collection("treemap")  # no item_assets
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="treemap"), "FORTYPCD")
    (band,) = src.describe().bands
    classes = src.describe().classes[band]
    assert classes[11] == ("Ponderosa pine", "#1b9e77")
    assert classes[7][0] == "Lodgepole pine" and classes[7][1].startswith("#")


def test_classes_in_item_assets_stac_1_1_bands_become_the_legend(files):
    it = scene("a", "lulc2", {"data": files["full"]})
    t = web_for(files, [it])
    t.table[ROOT + "/collections/lulc2"] = collection("lulc2", {"data": {"bands": [{"classification:classes": [
        {"value": 2, "description": "Trees", "color_hint": "397d49"}]}]}})
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="lulc2"))
    (band,) = src.describe().bands
    assert src.describe().classes[band] == {2: ("Trees", "#397d49")}


def test_a_class_marked_nodata_is_not_a_legend(files):
    # Planetary Computer's MRMS rainfall: a continuous band whose only class is
    # its no-data value, marked "nodata": true. It is not a class layer.
    it = scene("a", "mrms", {"cog": files["red"]})
    it["assets"]["cog"]["raster:bands"] = [{"nodata": -1, "unit": "mm", "classification:classes": [
        {"name": "no-data", "value": -1, "nodata": True,
         "description": "No coverage or missing value (no-data)"}]}]
    t = web_for(files, [it])
    t.table[ROOT + "/collections/mrms"] = collection("mrms")
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="mrms"), "cog")
    assert not src.describe().classes


@pytest.fixture
def stored(tmp_path):
    """Sea surface temperature as NOAA's OISST COGs store it: int16 hundredths
    of a degree, -999 for land, and no scale in the file itself."""
    a = np.full((64, 64), 3050, "int16")
    a[:, :16] = -999
    return write_cog(a, tmp_path / "sst.tif", TRANSFORM, "EPSG:5070", nodata=-999)


def test_a_stac_scale_and_offset_turn_stored_numbers_into_values(stored):
    # Planetary Computer's OISST: the scale is in the item's raster:bands
    it = scene("a", "oisst", {"sst": stored})
    it["assets"]["sst"]["raster:bands"] = [{"unit": "Celsius", "scale": 0.01, "nodata": -999, "data_type": "int16"}]
    t = web_for({}, [it])
    t.table[ROOT + "/collections/oisst"] = collection("oisst")
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="oisst"), "sst")
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == pytest.approx(30.5)
    box = inner_box()
    assert src.reduce(box, "mean").loc[0, "mean"] == pytest.approx(30.5)
    assert src.reduce(box, "min").loc[0, "min"] == pytest.approx(30.5)  # land stays no data, not -9.99
    win = src.read(box)
    assert np.ma.getmaskarray(win.data).any() and float(win.data.max()) == pytest.approx(30.5)


def test_a_scale_and_offset_in_item_assets_stac_1_1_bands(stored):
    it = scene("a", "kelvin", {"sst": stored})
    t = web_for({}, [it])
    t.table[ROOT + "/collections/kelvin"] = collection("kelvin", {"sst": {"bands": [{"scale": 0.1, "offset": -200}]}})
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="kelvin"), "sst")
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == pytest.approx(105.0)
    assert src.describe().dtype == "float32"


def test_earth_search_offset_already_applied_to_the_pixels_is_not_applied_again(stored):
    """Earth Search's Sentinel-2 L2A items from processing baseline 04.00 on
    (its "_1_" items, and older scenes ESA reprocessed) list offset -0.1 in
    raster:bands but say earthsearch:boa_offset_applied: the file's numbers
    already had the offset taken off, so reflectance is the number times the
    scale. Applying -0.1 again made forest red read about -0.05."""
    it = scene("a", "sentinel-2-l2a", {"red": stored})
    it["properties"]["earthsearch:boa_offset_applied"] = True
    it["assets"]["red"]["raster:bands"] = [{"nodata": 0, "scale": 0.0001, "offset": -0.1}]
    t = web_for({}, [it])
    t.table[ROOT + "/collections/sentinel-2-l2a"] = collection("sentinel-2-l2a")
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="sentinel-2-l2a"), "red")
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == pytest.approx(0.305)
    # an item that has not had it applied keeps the offset
    it["properties"]["earthsearch:boa_offset_applied"] = False
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="sentinel-2-l2a"), "red")
    assert src.sample_points([lon], [lat]).iloc[0, 1] == pytest.approx(0.205)


def test_a_scale_of_one_leaves_the_file_as_it_is(stored):
    it = scene("a", "plain", {"sst": stored})
    it["assets"]["sst"]["raster:bands"] = [{"scale": 1.0, "offset": 0.0}]
    t = web_for({}, [it])
    t.table[ROOT + "/collections/plain"] = collection("plain")
    with patched_stac(fetch_json=t):
        src = cloud_open.open_asset(row("a", cid="plain"), "sst")
    lon, lat = lonlat_of(30, 30)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == 3050
    assert src.describe().dtype == "int16"


def test_mtbs_classes_draw_in_the_standard_mtbs_severity_colors():
    # Planetary Computer names MTBS's classes but gives no colors; MTBS's own
    # (as Earth Engine's MTBS images carry them) are used, not a generic palette.
    names = ["Unburned to low", "Low", "Moderate", "High", "Increased Greenness", "Non-Mapping Area"]
    doc = {"item_assets": {"burn-severity": {"classification:classes": [
        {"value": v, "description": n} for v, n in enumerate(names, start=1)]}}}
    classes = cloud_open._classes("mtbs", "burn-severity", None, doc)
    assert {v: c for v, (_, c) in classes.items()} == {
        1: "#006400", 2: "#7fffd4", 3: "#ffff00", 4: "#ff0000", 5: "#7fff00", 6: "#ffffff"}
