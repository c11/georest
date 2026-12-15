"""georest.cloud on static STAC catalogs (Portolan among them), STAC Index,
many catalogs at once, and what each file opens as. Offline: recorded
responses from tests/fixtures/stac, served through patched_stac."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from georest.cloud import stac
from georest.cloud._http import CloudError

from .support import patched_stac

FIX = Path(__file__).resolve().parent / "fixtures" / "stac"
PORTOLAN = "https://data.source.coop/cholmes/portolan-nl"


def fixture(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


class Web:
    """fetch_json from a table of URL -> JSON (or an exception), recording calls."""

    def __init__(self, table):
        self.table = {k.rstrip("/"): v for k, v in table.items()}
        self.urls = []

    def __call__(self, url, params=None, *a, **k):
        self.urls.append(url)
        hit = self.table.get(url.split("?")[0].rstrip("/"))
        if hit is None:
            raise CloudError(f"{url}: no recorded answer (404)")
        if isinstance(hit, Exception):
            raise hit
        return json.loads(json.dumps(hit))


def portolan_web(extra=None):
    t = {PORTOLAN + "/catalog.json": fixture("portolan_catalog"),
         PORTOLAN + "/kadaster/catalog.json": fixture("portolan_kadaster"),
         PORTOLAN + "/kadaster/bestuurlijke_gebieden/collection.json": fixture("portolan_gebieden")}
    t.update(extra or {})
    return Web(t)


def cat(url, children=(), items=(), cid="c"):
    return {"type": "Catalog", "id": cid, "title": cid, "description": "", "stac_version": "1.0.0",
            "links": [{"rel": "self", "href": url}] + [{"rel": "child", "href": h} for h in children]
            + [{"rel": "item", "href": h} for h in items]}


def coll(url, cid, items=(), bbox=(0, 0, 1, 1)):
    d = cat(url, items=items, cid=cid)
    d.update(type="Collection", license="CC0-1.0",
             extent={"spatial": {"bbox": [list(bbox)]}, "temporal": {"interval": [[None, None]]}},
             assets={"t": {"href": "./t.parquet", "type": "application/vnd.apache.parquet"}})
    return d


def item(url, iid, cid, dt, cloud, bbox):
    w, s, e, n = bbox
    return {"type": "Feature", "stac_version": "1.0.0", "id": iid, "collection": cid, "bbox": list(bbox),
            "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]},
            "properties": {"datetime": dt, "eo:cloud_cover": cloud},
            "links": [{"rel": "self", "href": url}],
            "assets": {"data": {"href": "./data.tif",
                                "type": "image/tiff; application=geotiff; profile=cloud-optimized"}}}


H = "https://h.example/cat"
FC = (-105.3, 40.5, -105.0, 40.7)


def tree():
    """A static catalog: root -> a -> (back to root, collection b with three items)."""
    return Web({
        H + "/catalog.json": cat(H + "/catalog.json", ["./a/catalog.json"]),
        H + "/a/catalog.json": cat(H + "/a/catalog.json", ["../catalog.json", "./b/collection.json"], cid="a"),
        H + "/a/b/collection.json": coll(H + "/a/b/collection.json", "b",
                                         items=["./i1.json", "./i2.json", "./i3.json"]),
        H + "/a/b/i1.json": item(H + "/a/b/i1.json", "i1", "b", "2024-07-01T18:00:00Z", 5, FC),
        H + "/a/b/i2.json": item(H + "/a/b/i2.json", "i2", "b", "2024-08-01T18:00:00Z", 60, FC),
        H + "/a/b/i3.json": item(H + "/a/b/i3.json", "i3", "b", "2024-07-15T18:00:00Z", 2, (10, 10, 11, 11)),
    })


def test_portolan_collections_are_found_by_walking():
    with patched_stac(fetch_json=portolan_web()):
        df = stac.collections("portolan-nl", "gebieden")
    assert list(df["id"]) == ["bestuurlijke_gebieden"] and df.loc[0, "catalog"] == "portolan-nl"


def test_a_static_catalog_url_works_without_registering_it():
    with patched_stac(fetch_json=portolan_web()):
        df = stac.collections(PORTOLAN + "/catalog.json", "gebieden")
    assert list(df["id"]) == ["bestuurlijke_gebieden"]


def test_collection_assets_say_what_they_open_as():
    with patched_stac(fetch_json=portolan_web()):
        a = stac.assets("portolan-nl", "bestuurlijke_gebieden").set_index("key")
    assert a.loc["gemeentegebied", "href"] == PORTOLAN + "/kadaster/bestuurlijke_gebieden/gemeentegebied.parquet"
    assert a.loc["gemeentegebied", "opens_as"] == "geoparquet"
    assert a.loc["pmtiles", "opens_as"] == "pmtiles-vector"
    assert a.loc["thumbnail", "opens_as"] is None


def test_walk_visits_each_document_once_and_resolves_relative_links():
    web = tree()
    with patched_stac(fetch_json=web):
        df = stac.collections(H + "/catalog.json")
    assert list(df["id"]) == ["b"]
    assert len(web.urls) == len(set(web.urls))


def test_walk_stops_at_the_page_budget_with_a_warning(monkeypatch):
    from georest.cloud import _static
    t = {}
    for i in range(10):
        u = f"https://h.example/{i}/catalog.json"
        t[u] = cat(u, [f"https://h.example/{i + 1}/catalog.json"])
    web = Web(t)
    monkeypatch.setattr(_static, "PAGE_BUDGET", 5)
    with patched_stac(fetch_json=web), pytest.warns(UserWarning, match="5 documents"):
        stac.collections("https://h.example/0/catalog.json")
    assert len(web.urls) == 5


def test_static_search_filters_on_the_client():
    with patched_stac(fetch_json=tree()):
        df = stac.search(H + "/catalog.json", "b", bbox=(-105.2, 40.55, -105.1, 40.65),
                         datetime="2024-07-01/2024-07-31", max_cloud_cover=30)
    assert list(df["id"]) == ["i1"]
    with patched_stac(fetch_json=tree()):
        df = stac.search(H + "/catalog.json", "b", newest_first=True)
    assert list(df["id"]) == ["i2", "i3", "i1"]
    with patched_stac(fetch_json=tree()):
        df = stac.search(H + "/catalog.json", "b", query={"eo:cloud_cover": {"lt": 10}}, newest_first=False)
    assert list(df["id"]) == ["i1", "i3"]


def test_static_search_says_which_operators_it_takes():
    with patched_stac(fetch_json=tree()), pytest.raises(ValueError, match="gte"):
        stac.search(H + "/catalog.json", "b", query={"eo:cloud_cover": {"like": 10}})


def test_static_search_assets_are_absolute():
    with patched_stac(fetch_json=tree()):
        a = stac.assets(H + "/catalog.json", "b", "i1")
    assert a.loc[0, "href"] == H + "/a/b/data.tif" and a.loc[0, "opens_as"] == "cog"


def test_api_item_assets_say_what_they_open_as():
    item0 = fixture("es_search_s2_page1")["features"][0]
    web = Web({"https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a/items/" + item0["id"]: item0})
    with patched_stac(fetch_json=web):
        a = stac.assets("earth-search", "sentinel-2-l2a", item0["id"]).set_index("key")
    assert a.loc["red", "opens_as"] == "cog" and a.loc["red-jp2", "opens_as"] == "raster"


def test_catalogs_with_stac_index_list_known_ones_first():
    with patched_stac(fetch_json=Web({"https://stacindex.org/api/catalogs": fixture("stacindex_catalogs")})):
        df = stac.catalogs(index=True)
    known = stac.catalogs(index=False)
    assert list(df["name"][: len(known)]) == list(known["name"])
    assert len(df) == len(known) + len(fixture("stacindex_catalogs"))
    assert set(df["kind"]) <= {"api", "static"}
    assert "portolan-nl" in list(known["name"])


def test_catalogs_query_matches_words():
    with patched_stac(fetch_json=Web({"https://stacindex.org/api/catalogs": fixture("stacindex_catalogs")})):
        df = stac.catalogs("planetary")
    assert df.loc[0, "name"] == "planetary-computer"


def test_find_collections_keeps_answering_when_a_catalog_fails():
    web = portolan_web({"https://earth-search.aws.element84.com/v1/collections": CloudError("timed out")})
    with patched_stac(fetch_json=web), pytest.warns(UserWarning, match="earth-search"):
        df = stac.find_collections("gebieden", catalogs=["earth-search", "portolan-nl"])
    assert list(df["id"]) == ["bestuurlijke_gebieden"]
    assert df.attrs["failed"] == [{"catalog": "earth-search", "error": "timed out"}]


def test_a_broken_child_link_is_skipped_with_a_warning_and_the_rest_walked():
    with patched_stac(fetch_json=portolan_web()), pytest.warns(UserWarning, match="rijkswaterstaat"):
        df = stac.collections("portolan-nl")
    assert list(df["id"]) == ["bestuurlijke_gebieden"]


def test_a_catalog_whose_root_fails_raises():
    with patched_stac(fetch_json=Web({})), pytest.raises(CloudError):
        stac.collections("portolan-nl")


def test_catalogs_lists_every_catalog_stac_index_lists_by_default():
    with patched_stac(fetch_json=Web({"https://stacindex.org/api/catalogs": fixture("stacindex_catalogs")})):
        assert len(stac.catalogs()) == len(stac.catalogs(index=False)) + len(fixture("stacindex_catalogs"))


def test_a_static_catalog_is_walked_once_for_its_collections_and_their_files():
    # stac.collections, then a collection's files (stac.assets, open_asset): one walk, not one per call
    web = portolan_web()
    with patched_stac(fetch_json=web):
        stac.collections("portolan-nl")
        walked = len(web.urls)
        stac.assets("portolan-nl", "bestuurlijke_gebieden")
        stac.assets("portolan-nl", "bestuurlijke_gebieden")
    assert len(web.urls) == walked


def test_a_static_catalogs_walk_is_kept_for_a_while_then_walked_again(monkeypatch):
    web = portolan_web()
    now = [1000.0]
    monkeypatch.setattr(stac, "_clock", lambda: now[0])
    with patched_stac(fetch_json=web):
        stac.collections("portolan-nl")
        walked = len(web.urls)
        now[0] += stac.STATIC_WALK_SECONDS + 1
        stac.collections("portolan-nl")
    assert len(web.urls) == 2 * walked
