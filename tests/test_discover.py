"""georest.discover: one search across georest's sources, and stac.search
taking what it finds. Offline: each source's own client is replaced."""
from __future__ import annotations

import json
import time

import pytest

from georest import discover
from georest.cloud import sourcecoop, stac
from georest.cloud._http import CloudError

from .support import patched_stac
from .test_cloud_static import Web, cat, coll, item

# --------------------------------------------------------------------------
# TreeMap: a Source Cooperative dataset with its own static catalog, not in
# STAC Index
# --------------------------------------------------------------------------

TM = "https://data.source.coop/redcastle-resources/treemap"
TM_CAT = TM + "/catalog.json"
TM_COLL = TM + "/treemap/collection.json"
TM_ITEM = TM + "/treemap/TreeMap2023/TreeMap2023.json"
CONUS = (-127.98, 22.77, -65.25, 51.65)
AREA = (-114.2, 46.8, -113.8, 47.1)


def treemap_record():
    return {"type": "Collection", "id": "redcastle-resources/treemap", "account_id": "redcastle-resources",
            "product_id": "treemap", "title": "TreeMap", "visibility": "public", "disabled": False,
            "description": "TreeMap 2023 provides 30-meter forest attribute rasters for the conterminous "
                           "United States, derived from forest inventory data.",
            "keywords": ["forest-inventory", "biomass"], "exts": {"tif": 22, "json": 5},
            "extent": {"spatial": {"bbox": [list(CONUS)]},
                       "temporal": {"interval": [["2023-01-01T00:00:00Z", "2023-12-31T00:00:00Z"]]}}}


def other_record(account, product, title, exts=None, description="Something else."):
    return {"type": "Collection", "id": f"{account}/{product}", "account_id": account, "product_id": product,
            "title": title, "visibility": "public", "disabled": False, "description": description,
            "keywords": [], "exts": exts or {"parquet": 1}, "extent": {"spatial": {"bbox": [[0, 0, 1, 1]]}}}


def treemap_web():
    root = cat(TM_CAT, ["./treemap/collection.json"], cid="treemap")
    c = coll(TM_COLL, "treemap", items=["./TreeMap2023/TreeMap2023.json"], bbox=CONUS)
    return Web({TM_CAT: root, TM_COLL: c,
                TM_ITEM: item(TM_ITEM, "TreeMap2023", "treemap", "2023-07-01T00:00:00Z", None, CONUS)})


@pytest.fixture
def coop(monkeypatch):
    """Source Cooperative's catalog with TreeMap and two others."""
    records = [treemap_record(), other_record("x", "roads", "Road network"),
               other_record("y", "maps", "Tree maps of Paris", exts={"json": 2})]
    raw = "\n".join(json.dumps(r) for r in records).encode()
    monkeypatch.setattr(sourcecoop, "_request", lambda *a, **k: raw)
    monkeypatch.setattr(sourcecoop, "_cache", None)
    yield
    sourcecoop._cache = None


def only(source, monkeypatch, rows=None, error=None, delay=0.0):
    """Replace one source's adapter."""
    def fake(query, bbox, when, limit):
        if delay:
            time.sleep(delay)
        if error:
            raise error
        return [dict(r) for r in rows or []]
    monkeypatch.setitem(discover._SOURCES, source, fake)


# --------------------------------------------------------------------------
# Source Cooperative rows say whether the dataset has its own STAC catalog
# --------------------------------------------------------------------------

def test_sourcecoop_rows_carry_the_dataset_stac_catalog(coop):
    web = treemap_web()
    web.table["https://data.source.coop/y/maps/catalog.json"] = CloudError("404", status=404)
    with patched_stac(fetch_json=web):
        df = discover.search("treemap", sources=["sourcecoop"])
    row = df.iloc[0]
    assert row["source"] == "sourcecoop" and row["id"] == "redcastle-resources/treemap"
    assert row["catalog"] == TM_CAT
    assert row["kind"] == "dataset with a STAC catalog"
    assert "stac.search" in row["reader"]


def test_a_sourcecoop_catalog_listed_in_stac_index_is_named_by_its_slug(coop):
    listing = [{"slug": "treemap-stac", "url": TM_CAT, "isApi": False, "access": "public", "title": "TreeMap"}]
    web = treemap_web()
    web.table[stac._STAC_INDEX_URL] = listing
    with patched_stac(fetch_json=web):
        df = discover.search("treemap", sources=["sourcecoop"])
    assert df.iloc[0]["catalog"] == "treemap-stac"
    assert TM_CAT not in web.urls  # known from STAC Index, not probed


def test_the_stac_catalog_probe_is_kept_on_disk(coop):
    web = treemap_web()
    with patched_stac(fetch_json=web):
        sourcecoop.stac_catalog("redcastle-resources/treemap")
        sourcecoop.stac_catalog("redcastle-resources/treemap")
    assert web.urls.count(TM_CAT) == 1


def test_datasets_without_json_files_are_not_probed(coop):
    web = treemap_web()
    with patched_stac(fetch_json=web):
        assert sourcecoop.stac_catalog("x/roads") is None
    assert web.urls == []


# --------------------------------------------------------------------------
# TreeMap end to end: found by discover, searched with the row
# --------------------------------------------------------------------------

def test_treemap_is_found_and_its_row_searches_its_catalog(coop):
    web = treemap_web()
    with patched_stac(fetch_json=web):
        found = discover.search("treemap", sources=["sourcecoop"])
        row = found.iloc[0]
        scenes = stac.search(row, bbox=AREA)
    assert list(scenes["id"]) == ["TreeMap2023"]
    assert scenes.loc[0, "collection"] == "treemap"
    assert scenes.loc[0, "datetime"].startswith("2023")


def test_a_sourcecoop_search_row_searches_its_catalog_too(coop):
    with patched_stac(fetch_json=treemap_web()):
        row = sourcecoop.search("treemap").iloc[0]
        assert list(stac.search(row, bbox=AREA)["id"]) == ["TreeMap2023"]


# --------------------------------------------------------------------------
# stac.search: simple to call
# --------------------------------------------------------------------------

def test_the_collection_may_be_left_out_when_the_catalog_has_one():
    with patched_stac(fetch_json=treemap_web()):
        assert list(stac.search(TM_CAT, bbox=AREA)["id"]) == ["TreeMap2023"]


def test_the_old_signature_still_works():
    with patched_stac(fetch_json=treemap_web()):
        assert list(stac.search(TM_CAT, "treemap", bbox=AREA)["id"]) == ["TreeMap2023"]
        assert list(stac.search(TM_CAT, ["treemap"], bbox=AREA, query={"eo:cloud_cover": {"lte": 5}})["id"]) == []


H = "https://two.example/catalog.json"


def two_web():
    return Web({H: cat(H, ["./a/collection.json", "./b/collection.json"]),
                "https://two.example/a/collection.json": coll("https://two.example/a/collection.json", "ndvi-2020",
                                                              items=["./i.json"]),
                "https://two.example/a/i.json": item("https://two.example/a/i.json", "n1", "ndvi-2020",
                                                     "2020-06-01T00:00:00Z", None, (0, 0, 1, 1)),
                "https://two.example/b/collection.json": coll("https://two.example/b/collection.json", "lidar-dtm")})


def test_with_several_collections_words_pick_one_or_the_error_lists_them():
    with patched_stac(fetch_json=two_web()):
        assert list(stac.search(H, query="ndvi")["id"]) == ["n1"]
        with pytest.raises(ValueError, match="ndvi-2020.*lidar-dtm|lidar-dtm.*ndvi-2020"):
            stac.search(H)
        with pytest.raises(ValueError, match="no collection"):
            stac.search(H, query="sentinel")


def test_rows_of_collections_and_catalogs_and_a_one_row_frame_are_taken():
    with patched_stac(fetch_json=two_web()):
        cols = stac.collections(H, "ndvi")
        assert list(stac.search(cols.iloc[0])["id"]) == ["n1"]     # a collections() row
        assert list(stac.search(cols)["id"]) == ["n1"]             # a one-row frame
        with pytest.raises(ValueError, match="one row"):
            stac.search(stac.collections(H))
    row = {"name": TM_CAT, "url": TM_CAT, "kind": "static", "title": "TreeMap"}  # a catalogs() row
    with patched_stac(fetch_json=treemap_web()):
        assert list(stac.search(row, bbox=AREA)["id"]) == ["TreeMap2023"]


def test_a_row_and_a_collection_argument_together_use_the_argument():
    with patched_stac(fetch_json=two_web()):
        row = {"source": "stac", "catalog": H, "collection": "lidar-dtm"}
        assert list(stac.search(row, "ndvi-2020")["id"]) == ["n1"]


# --------------------------------------------------------------------------
# discover.search: many sources at once
# --------------------------------------------------------------------------

def test_sources_run_together_and_rank_by_relevance(monkeypatch):
    only("directory", monkeypatch, [{"title": "Wildland fire perimeters", "kind": "ArcGIS feature layer",
                                    "summary": "Wildfire perimeters since 2016", "url": "https://x/fs",
                                    "reader": "georest.nifc.perimeters.find_fires"}])
    only("agol", monkeypatch, [{"title": "Parcels", "summary": "wildfire risk parcels", "url": "https://y"},
                               {"title": "Wildfire perimeters 2024", "url": "https://z", "id": "abc"}])
    for s in ("iipp", "edw", "stac", "sourcecoop", "sciencebase"):
        only(s, monkeypatch, [])
    df = discover.search("wildfire perimeters")
    assert list(df.columns[: len(discover.COLUMNS)]) == list(discover.COLUMNS)
    assert list(df["title"]) == ["Wildfire perimeters 2024", "Wildland fire perimeters"]  # "parcels" lacks a word
    assert df.attrs["failed"] == []
    assert set(df.attrs["seconds"]) == set(discover.SOURCES)


def test_a_failing_or_slow_source_is_reported_not_raised(monkeypatch):
    for s in discover.SOURCES:
        only(s, monkeypatch, [])
    only("agol", monkeypatch, error=RuntimeError("portal down"))
    only("sciencebase", monkeypatch, [{"title": "late"}], delay=3)
    t0 = time.time()
    df = discover.search("x", timeout=1)
    assert time.time() - t0 < 2.5
    failed = {f["source"]: f["error"] for f in df.attrs["failed"]}
    assert "portal down" in failed["agol"] and "timed out" in failed["sciencebase"]


def test_sources_can_be_chosen_and_unknown_ones_are_refused(monkeypatch):
    calls = []
    for s in discover.SOURCES:
        monkeypatch.setitem(discover._SOURCES, s, lambda q, b, w, n, s=s: calls.append(s) or [])
    discover.search("x", sources=["stac", "edw"])
    assert sorted(calls) == ["edw", "stac"]
    with pytest.raises(ValueError, match="sources"):
        discover.search("x", sources=["google"])


def test_limit_is_per_source(monkeypatch):
    for s in discover.SOURCES:
        only(s, monkeypatch, [])
    only("agol", monkeypatch, [{"title": f"fire {i}"} for i in range(30)])
    assert len(discover.search("fire", limit=4)) == 4


# --------------------------------------------------------------------------
# The adapters
# --------------------------------------------------------------------------

def test_directory_rows_name_their_reader():
    rows = discover._SOURCES["directory"]("earthquakes", None, None, 5)
    assert rows[0]["reader"] == "georest.usgs.earthquakes.search"
    assert rows[0]["id"] == "usgs-earthquakes"


def test_portal_rows_pass_bbox_and_keep_the_item(monkeypatch):
    from georest.esri import portal
    seen = {}

    def fake(query, portal="iipp", limit=20, **filters):
        seen.update(query=query, portal=portal, limit=limit, **filters)
        return [{"id": "abc", "title": "NAIP 2023", "type": "Image Service", "snippet": "Imagery",
                 "url": "https://imagery.example/ImageServer", "tags": ["naip"], "data_url": None}]

    monkeypatch.setattr(portal, "searchPortal", fake)
    rows = discover._SOURCES["iipp"]("naip", AREA, None, 7)
    assert seen == {"query": "naip", "portal": "iipp", "limit": 7, "bbox": "-114.2,46.8,-113.8,47.1"}
    assert rows[0]["url"] == "https://imagery.example/ImageServer" and rows[0]["id"] == "abc"
    assert rows[0]["kind"] == "Image Service"


def test_edw_rows_have_readable_titles(monkeypatch):
    from georest.usfs import edw
    monkeypatch.setattr(edw, "search_edw_services", lambda query="", theme="": [
        {"name": "EDW/EDW_MTBS_01", "type": "MapServer", "url": "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MTBS_01/MapServer",
         "theme": "environment", "description": "Burn severity"}])
    rows = discover._SOURCES["edw"]("burn severity", None, None, 5)
    assert rows[0]["title"] == "MTBS" and rows[0]["kind"] == "MapServer"


def test_sciencebase_rows(monkeypatch):
    import pandas as pd

    from georest.usgs import sciencebase
    monkeypatch.setattr(sciencebase, "search", lambda q, limit=None, **k: pd.DataFrame([
        {"id": "5e", "title": "Lidar of Montana", "summary": "Point clouds", "item_type": "Data Release",
         "url": "https://www.sciencebase.gov/catalog/item/5e"}]))
    rows = discover._SOURCES["sciencebase"]("lidar", None, None, 5)
    assert rows[0]["id"] == "5e" and rows[0]["reader"] == "georest.usgs.sciencebase.files"


def test_stac_rows_from_catalog_collections_filtered_by_place_and_time(monkeypatch):
    listing = [{"slug": "tiny", "url": "https://tiny.example/stac", "isApi": True, "access": "public",
                "title": "Tiny", "summary": "A small catalog of land cover maps"}]
    tiny = {"collections": [
        {"id": "lc-us", "title": "Land cover, United States", "description": "Annual land cover",
         "extent": {"spatial": {"bbox": [[-125, 24, -66, 50]]},
                    "temporal": {"interval": [["2001-01-01T00:00:00Z", "2021-12-31T00:00:00Z"]]}}},
        {"id": "lc-eu", "title": "Land cover, Europe", "description": "",
         "extent": {"spatial": {"bbox": [[-10, 35, 30, 70]]}, "temporal": {"interval": [[None, None]]}}}],
        "links": []}
    web = Web({stac._STAC_INDEX_URL: listing, "https://tiny.example/stac/collections": tiny})
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: [stac._resolve("tiny")])
    with patched_stac(fetch_json=web):
        rows = discover._SOURCES["stac"]("land cover", AREA, "2010/2015", 10)
    ids = [(r["catalog"], r["collection"]) for r in rows]
    assert ("tiny", "lc-us") in ids and ("tiny", "lc-eu") not in ids
    with patched_stac(fetch_json=web):
        later = discover._SOURCES["stac"]("land cover", AREA, "2022/2023", 10)
    assert all(r["collection"] != "lc-us" for r in later)  # it ends in 2021


def test_stac_collection_lists_are_kept_on_disk(monkeypatch):
    web = Web({"https://tiny.example/stac/collections": {"collections": [{"id": "a", "title": "Fire"}], "links": []}})
    entry = {"name": "tiny", "url": "https://tiny.example/stac", "kind": "api", "assets": "open",
             "collections": {}, "title": "Tiny", "notes": None}
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: [entry])
    with patched_stac(fetch_json=web):
        discover._SOURCES["stac"]("fire", None, None, 5)
        discover._HARVESTED.clear()  # as a new process would start
        discover._SOURCES["stac"]("fire", None, None, 5)
    assert [u.split("?")[0] for u in web.urls].count("https://tiny.example/stac/collections") == 1


@pytest.mark.parametrize("query,title,keep", [
    ("wildfire perimeters", "Wildfire Perimeters", True),
    ("wildfire perimeters", "Wildfire perimeter", True),       # plural and singular
    ("land cover", "Annual landcover", False),
    ("land cover", "Land Cover of Canada", True),
])
def test_matching_words(query, title, keep):
    assert (discover._score(query, title, "") > 0) is keep


# --------------------------------------------------------------------------
# Live (STAC_LIVE=1)
# --------------------------------------------------------------------------

def _live():
    from .support import LIVE_STAC
    if not LIVE_STAC:
        pytest.skip("network test; set STAC_LIVE=1 (or EDW_LIVE=1) to enable")


def test_live_treemap_is_found_with_its_catalog_and_searched():
    _live()
    found = discover.search("treemap", sources=["sourcecoop"])
    row = found[found["id"] == "redcastle-resources/treemap"].iloc[0]
    assert row["catalog"] and row["kind"] == "dataset with a STAC catalog"
    scenes = stac.search(row, bbox=AREA)
    assert scenes["datetime"].str.startswith("2023").any()


def test_live_every_source_answers_land_cover():
    _live()
    df = discover.search("land cover", timeout=90)
    assert df.attrs["failed"] == [], df.attrs["failed"]
    assert set(df["source"]) >= {"stac", "sourcecoop", "agol"}


def test_words_in_the_title_rank_above_words_in_the_summary(monkeypatch):
    for s in discover.SOURCES:
        only(s, monkeypatch, [])
    only("directory", monkeypatch, [{"title": "Fire atlas", "summary": "burn severity mosaics"}])
    only("sciencebase", monkeypatch, [{"title": "Severity of burns in Montana", "summary": "Maps", "files": 2}])
    assert list(discover.search("burn severity")["title"]) == ["Severity of burns in Montana", "Fire atlas"]


def test_words_pick_the_collection_whose_title_holds_them():
    """Both collections mention NDVI; only one has it in its title."""
    web = two_web()
    web.table["https://two.example/b/collection.json"]["description"] = "A terrain model, no NDVI here"
    with patched_stac(fetch_json=web):
        assert list(stac.search(H, query="ndvi")["id"]) == ["n1"]


def test_a_catalog_still_being_read_at_the_deadline_is_not_waited_for_again(monkeypatch):
    """A slow host held every new process for the whole timeout; after two
    searches run out of time on it, it is remembered as slow (retried after
    a day) unless it finishes."""
    import threading

    from georest.cloud import _cache
    gate = threading.Event()
    monkeypatch.setattr(discover, "_read_collections", lambda e: gate.wait(5) and [])
    entry = {"name": "slow", "url": "https://slow.example/stac", "kind": "api"}
    lists, pending = discover._collections_of([entry], time.time() + 0.3)
    assert pending == ["slow"]
    assert _cache.get("failed-collections-https://slow.example/stac", 60) is None  # one more chance
    discover._HARVESTED.clear()
    discover._IN_FLIGHT.clear()  # as a new process would start
    lists, pending = discover._collections_of([entry], time.time() + 0.3)
    assert pending == ["slow"]
    assert _cache.get("failed-collections-https://slow.example/stac", 60) is not None
    gate.set()


def test_the_same_collection_twice_is_one_row(monkeypatch):
    entry = {"name": "dup", "url": "https://dup.example/stac", "kind": "api", "title": "Dup", "notes": None}
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: [entry, dict(entry, url="https://dup.example/stac/")])
    monkeypatch.setattr(discover, "_collections_of", lambda entries, deadline: (
        {e["url"]: [{"id": "land_cover", "title": "land_cover"}] for e in entries}, []))
    rows = discover._SOURCES["stac"]("land cover", None, None, 10)
    assert [r["collection"] for r in rows if r.get("collection")] == ["land_cover"]


def test_a_row_without_a_summary_ranks_below_one_with(monkeypatch):
    for s in discover.SOURCES:
        only(s, monkeypatch, [])
    only("directory", monkeypatch, [{"title": "Land cover"}])
    only("sciencebase", monkeypatch, [{"title": "Land cover", "summary": "Annual maps of land cover", "files": 1}])
    assert list(discover.search("land cover")["source"]) == ["sciencebase", "directory"]


# --------------------------------------------------------------------------
# Relevance: what can be opened ranks above what cannot; sources mix
# --------------------------------------------------------------------------

def _set(monkeypatch, **by_source):
    for s in discover.SOURCES:
        only(s, monkeypatch, by_source.get(s, []))


def test_a_sciencebase_folder_ranks_below_a_stac_collection(monkeypatch):
    _set(monkeypatch,
         sciencebase=[{"title": "Land Cover", "kind": "Folder", "summary": "A folder", "files": 0}],
         stac=[{"title": "Land cover of the United States", "kind": "STAC collection", "summary": "Annual maps",
                "catalog": "pc", "collection": "lc"}])
    assert list(discover.search("land cover")["source"]) == ["stac", "sciencebase"]


def test_a_sciencebase_item_with_files_ranks_above_one_without(monkeypatch):
    _set(monkeypatch, sciencebase=[{"title": "Lidar", "kind": "", "summary": "x", "files": 0, "id": "empty"},
                                   {"title": "Lidar", "kind": "Data Release", "summary": "x", "files": 3,
                                    "id": "release"}])
    assert list(discover.search("lidar")["id"]) == ["release", "empty"]


def test_an_arcgis_web_map_ranks_below_a_service(monkeypatch):
    _set(monkeypatch, agol=[{"title": "TreeMap", "kind": "Web Map", "summary": "x", "id": "map"},
                            {"title": "TreeMap", "kind": "Image Service", "summary": "x", "id": "svc"}])
    assert list(discover.search("treemap")["id"]) == ["svc", "map"]


def test_a_deprecated_collection_ranks_below_a_current_one(monkeypatch):
    _set(monkeypatch, stac=[
        {"title": "USFS TreeMap v2016 [deprecated]", "kind": "STAC collection", "summary": "x", "id": "old"},
        {"title": "TreeMap 2023", "kind": "STAC collection", "summary": "x", "id": "new"}])
    assert list(discover.search("treemap")["id"]) == ["new", "old"]


def test_a_sourcecoop_dataset_with_a_catalog_or_known_files_ranks_first(monkeypatch):
    _set(monkeypatch, sourcecoop=[
        {"title": "Snow cover", "kind": "dataset", "summary": "x", "id": "a/none", "format": "md"},
        {"title": "Snow cover", "kind": "dataset (tif)", "summary": "x", "id": "a/tif", "format": "tif"},
        {"title": "Snow cover", "kind": "dataset with a STAC catalog", "summary": "x", "id": "a/stac",
         "catalog": "https://data.source.coop/a/stac/catalog.json", "format": "tif"}])
    assert list(discover.search("snow cover")["id"]) == ["a/stac", "a/tif", "a/none"]


def test_an_icechunk_dataset_ranks_below_a_zarr_one(monkeypatch):
    # georest.multidim reads Zarr, not Icechunk repositories (Source Cooperative's
    # International Precipitation Radar is one), so Icechunk is not ranked up
    _set(monkeypatch, sourcecoop=[
        {"title": "Rain radar", "kind": "dataset (icechunk)", "summary": "x", "id": "a/ice", "format": "icechunk"},
        {"title": "Rain radar", "kind": "dataset (zarr)", "summary": "x", "id": "a/zarr", "format": "zarr"}])
    assert list(discover.search("rain radar")["id"]) == ["a/zarr", "a/ice"]


def test_close_scores_mix_sources_in_the_top_rows(monkeypatch):
    _set(monkeypatch,
         agol=[{"title": f"Radar imagery {i}", "kind": "Image Service", "summary": "radar"} for i in range(6)],
         stac=[{"title": "Radar imagery, Sentinel-1", "kind": "STAC collection"}])  # half a point lower
    top = list(discover.search("radar imagery")["source"])[:3]
    assert "stac" in top and top.count("agol") == 2


def test_hidden_ranking_fields_are_not_columns(monkeypatch):
    _set(monkeypatch, sciencebase=[{"title": "Lidar", "summary": "x", "files": 2}])
    assert list(discover.search("lidar").columns) == list(discover.COLUMNS)


def test_sciencebase_and_sourcecoop_adapters_pass_what_ranking_needs(monkeypatch, coop):
    import pandas as pd

    from georest.usgs import sciencebase
    monkeypatch.setattr(sciencebase, "search", lambda q, limit=None, **k: pd.DataFrame([
        {"id": "5e", "title": "Lidar", "summary": "x", "item_type": "Folder", "files": 0, "url": "u"}]))
    assert discover._SOURCES["sciencebase"]("lidar", None, None, 5)[0]["files"] == 0
    with patched_stac(fetch_json=treemap_web()):
        rows = discover._SOURCES["sourcecoop"]("treemap", None, None, 5)
    assert rows[0]["format"] == "tif"


def test_each_arcgis_kind_moves_its_own_way(monkeypatch):
    """A service up, a web map down, each against an item type that is neither."""
    _set(monkeypatch, agol=[{"title": "Lidar", "kind": "Vector Tile Package", "summary": "x", "id": "other"},
                            {"title": "Lidar", "kind": "Feature Service", "summary": "x", "id": "svc"}])
    assert list(discover.search("lidar")["id"]) == ["svc", "other"]
    _set(monkeypatch, agol=[{"title": "Lidar", "kind": "Web Mapping Application", "summary": "x", "id": "app"},
                            {"title": "Lidar", "kind": "Vector Tile Package", "summary": "x", "id": "other"}])
    assert list(discover.search("lidar")["id"]) == ["other", "app"]


def test_a_stac_collection_ranks_above_a_stac_catalog(monkeypatch):
    _set(monkeypatch, stac=[{"title": "Snow cover", "kind": "STAC catalog (api)", "summary": "x", "id": "cat"},
                            {"title": "Snow cover", "kind": "STAC collection", "summary": "x", "id": "col"}])
    assert list(discover.search("snow cover")["id"]) == ["col", "cat"]


def test_a_catalog_walk_that_stops_warns_nothing_even_when_another_thread_resets_the_filters(monkeypatch):
    # discover reads catalogs in threads; a catch_warnings around one walk is
    # undone when another thread's ends (they share one filter list), so the
    # walk's "Stopped walking" warning printed under the caller's cell.
    import warnings

    from georest.cloud import stac

    def chain(url, params=None, **kwargs):
        warnings.resetwarnings()          # what another thread's catch_warnings exit does
        warnings.simplefilter("error")
        n = int(url.split("/")[-2])
        return {"type": "Catalog", "id": str(n), "stac_version": "1.0.0", "description": "",
                "links": [{"rel": "child", "href": f"https://h.example/{n + 1}/catalog.json"}]}

    monkeypatch.setattr(stac, "fetch_json", chain)
    with warnings.catch_warnings():
        assert discover._read_collections({"url": "https://h.example/0/catalog.json", "kind": "static"}) == []


# --------------------------------------------------------------------------
# stac.search with no catalog: every catalog
# --------------------------------------------------------------------------

H3 = "https://three.example/catalog.json"


def three_web():
    return Web({H3: cat(H3, ["./a/collection.json", "./s/collection.json"]),
                "https://three.example/a/collection.json": coll("https://three.example/a/collection.json",
                                                                "ndvi-2021", items=["./i.json"]),
                "https://three.example/a/i.json": item("https://three.example/a/i.json", "n2", "ndvi-2021",
                                                       "2021-06-01T00:00:00Z", None, (0, 0, 1, 1)),
                "https://three.example/s/collection.json": coll("https://three.example/s/collection.json",
                                                                "snow-cover")})


def every_catalog(monkeypatch):
    """Two static catalogs stand for every catalog: STAC Index lists them by slug."""
    from georest.cloud import catalogs as registry
    listing = [{"slug": "two", "url": H, "isApi": False, "access": "public", "title": "Two"},
               {"slug": "three", "url": H3, "isApi": False, "access": "public", "title": "Three"}]
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: [registry.from_index(r) for r in listing])
    monkeypatch.setattr(discover, "_HARVESTED", {})
    table = {"https://stacindex.org/api/catalogs": listing, **two_web().table, **three_web().table}
    return Web(table)


def test_with_no_catalog_every_catalog_is_searched(monkeypatch):
    web = every_catalog(monkeypatch)
    with patched_stac(fetch_json=web):
        scenes = stac.search(query="ndvi")
    assert list(scenes["id"]) == ["n2", "n1"]  # newest first, across catalogs
    assert list(scenes["catalog"]) == ["three", "two"]
    assert list(scenes["collection"]) == ["ndvi-2021", "ndvi-2020"]


def test_with_no_catalog_a_collection_id_is_searched_wherever_it_is(monkeypatch):
    web = every_catalog(monkeypatch)
    with patched_stac(fetch_json=web):
        assert list(stac.search(collections="ndvi-2020")["id"]) == ["n1"]


def test_with_no_catalog_max_items_applies_to_the_whole_result(monkeypatch):
    web = every_catalog(monkeypatch)
    with patched_stac(fetch_json=web):
        scenes = stac.search(query="ndvi", max_items=1)
    assert list(scenes["id"]) == ["n2"]
    assert scenes.attrs["truncated"] is True


def test_with_no_catalog_one_that_fails_is_reported_not_raised(monkeypatch):
    web = every_catalog(monkeypatch)
    down = "https://three.example/a/collection.json"

    def fetch(url, *a, **k):  # the collection answers when listed, then goes down
        if url.rstrip("/") == down and web.urls.count(down) >= 1:
            raise CloudError("down", status=503)
        return web(url, *a, **k)

    with patched_stac(fetch_json=fetch), pytest.warns(UserWarning, match="could not be searched"):
        scenes = stac.search(query="ndvi")
    assert list(scenes["id"]) == ["n1"]
    assert [(f["catalog"], f["collection"]) for f in scenes.attrs["failed"]] == [("three", "ndvi-2021")]


def test_with_no_catalog_words_or_collections_say_what_to_find():
    with pytest.raises(ValueError, match="query="):
        stac.search(bbox=AREA)


def test_with_no_catalog_a_collection_two_catalogs_link_to_is_searched_once(monkeypatch):
    """STAC Index lists catalogs that only link to another's collections
    (GeoPlatform's links Earth Search's Sentinel-2): searched once, under
    the first catalog listed."""
    from georest.cloud import catalogs as registry
    web = every_catalog(monkeypatch)
    H4 = "https://four.example/catalog.json"
    web.table[H4] = cat(H4, ["https://two.example/a/collection.json"])
    listing = web.table["https://stacindex.org/api/catalogs"] + [
        {"slug": "four", "url": H4, "isApi": False, "access": "public", "title": "Four"}]
    web.table["https://stacindex.org/api/catalogs"] = listing
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: [registry.from_index(r) for r in listing])
    with patched_stac(fetch_json=web):
        scenes = stac.search(collections="ndvi-2020")
    assert list(scenes["id"]) == ["n1"] and list(scenes["catalog"]) == ["two"]


def test_with_no_catalog_a_slow_collection_is_reported_after_timeout(monkeypatch):
    web = every_catalog(monkeypatch)
    slow = "https://three.example/a/collection.json"

    def fetch(url, *a, **k):  # listed quickly, then slow to search
        if url.rstrip("/") == slow and web.urls.count(slow) >= 1:
            time.sleep(5)
        return web(url, *a, **k)

    started = time.time()
    with patched_stac(fetch_json=fetch), pytest.warns(UserWarning, match="could not be searched"):
        scenes = stac.search(query="ndvi", timeout=1.5)
    assert time.time() - started < 4.5
    assert list(scenes["id"]) == ["n1"]
    assert scenes.attrs["failed"][0]["collection"] == "ndvi-2021"
    assert "timed out" in scenes.attrs["failed"][0]["error"]


def test_with_no_catalog_walk_warnings_stay_out_of_the_caller(monkeypatch):
    """Collections are searched in threads that can outlive the call (a slow
    catalog past timeout); a walk's warnings from them landed in whatever ran
    next (a later notebook cell). Failures are in attrs["failed"] instead."""
    import warnings
    web = every_catalog(monkeypatch)
    web.table["https://three.example/a/i.json"] = CloudError("down", status=503)
    with patched_stac(fetch_json=web), warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        scenes = stac.search(query="ndvi")
    assert list(scenes["id"]) == ["n1"]
    assert not [w for w in seen if "while walking" in str(w.message)], [str(w.message) for w in seen]


# --------------------------------------------------------------------------
# How many at once, and what is happening
# --------------------------------------------------------------------------

class Concurrency:
    """Wraps a function; records the most calls running at once."""

    def __init__(self, fn, pause=0.05):
        import threading
        self.fn, self.pause, self.now, self.most, self.lock = fn, pause, 0, 0, threading.Lock()

    def __call__(self, *a, **k):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            time.sleep(self.pause)
            return self.fn(*a, **k)
        finally:
            with self.lock:
                self.now -= 1


def many_catalogs(monkeypatch, n=6):
    import uuid
    tag = uuid.uuid4().hex[:8]  # not in the on-disk cache
    entries = [{"name": f"c{i}", "url": f"https://c{i}-{tag}.example/stac", "kind": "api", "title": f"C{i}",
                "notes": None} for i in range(n)]
    monkeypatch.setattr(discover, "_stac_catalogs", lambda: entries)
    monkeypatch.setattr(discover, "_HARVESTED", {})
    for s in discover.SOURCES:
        if s != "stac":
            only(s, monkeypatch, [])
    return entries


def test_stac_catalog_lists_are_read_at_most_workers_at_once(monkeypatch):
    many_catalogs(monkeypatch)
    reader = Concurrency(lambda e: [{"id": "land_cover", "title": f"Land cover of {e['name']}"}])
    monkeypatch.setattr(discover, "_read_collections", reader)
    df = discover.search("land cover", sources="stac", workers=2)
    assert reader.most == 2
    assert len(df[df["collection"] == "land_cover"]) == 6


def test_workers_is_a_whole_number_at_least_one():
    with pytest.raises(ValueError, match="workers"):
        discover.search("x", workers=0)


def test_verbose_prints_what_each_source_is_doing(monkeypatch, capsys):
    many_catalogs(monkeypatch, 3)
    monkeypatch.setattr(discover, "_read_collections", lambda e: [{"id": "land_cover", "title": "Land cover"}])
    only("agol", monkeypatch, [{"title": "Land cover 2020", "summary": "land cover"}])
    discover.search("land cover", verbose=True)
    out = capsys.readouterr().out
    assert "sources" in out and "agol" in out and "stac" in out
    assert "catalogs" in out  # the STAC catalogs' lists, as they are read
    # what matched the words, not every row a source listed (every collection of every catalog)
    assert "agol 1 match," in out and "stac 3 matches," in out


def test_quiet_by_default_outside_a_notebook(monkeypatch, capsys):
    """The MCP server talks over stdout: a library call must not print there."""
    for s in discover.SOURCES:
        only(s, monkeypatch, [])
    discover.search("x")
    assert capsys.readouterr().out == ""


def test_with_no_catalog_workers_caps_requests_at_once(monkeypatch):
    web = every_catalog(monkeypatch)
    fetch = Concurrency(web, pause=0.02)
    with patched_stac(fetch_json=fetch):
        scenes = stac.search(query="ndvi", workers=1)
    assert fetch.most == 1
    assert list(scenes["id"]) == ["n2", "n1"]


def test_with_no_catalog_verbose_names_the_collections_being_searched(monkeypatch, capsys):
    web = every_catalog(monkeypatch)
    with patched_stac(fetch_json=web):
        stac.search(query="ndvi", verbose=True)
    out = capsys.readouterr().out
    assert "collections" in out and "ndvi-20" in out


def test_find_collections_reads_at_most_workers_catalogs_at_once(monkeypatch):
    import pandas as pd
    calls = Concurrency(lambda name, query, max_items=500: pd.DataFrame([{"catalog": name, "id": "x"}]))
    monkeypatch.setattr(stac, "collections", calls)
    df = stac.find_collections("x", ["a", "b", "c", "d"], workers=2)
    assert calls.most == 2 and sorted(df["catalog"]) == ["a", "b", "c", "d"]
