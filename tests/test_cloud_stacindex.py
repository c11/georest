"""Every catalog STAC Index lists, usable by its slug: resolving slugs, the
list kept on disk, how files are read, and the layouts the sweep of STAC
Index (scripts/stac_index_sweep.py) found georest tripping on. Offline."""
from __future__ import annotations

import json

import pytest

from georest.cloud import catalogs, stac
from georest.cloud._http import CloudError

from .support import patched_stac
from .test_cloud_static import Web, cat, coll, fixture, item

INDEX = "https://stacindex.org/api/catalogs"
SC = "https://data.source.coop/planet/disasterdata/catalog.json"


def index_web(extra=None, listing=None):
    t = {INDEX: listing if listing is not None else fixture("stacindex_catalogs")}
    t.update(extra or {})
    return Web(t)


def test_a_stac_index_slug_names_its_catalog():
    web = index_web({SC: cat(SC, ["./ev/collection.json"]),
                     "https://data.source.coop/planet/disasterdata/ev/collection.json":
                         coll("https://data.source.coop/planet/disasterdata/ev/collection.json", "ev")})
    with patched_stac(fetch_json=web):
        df = stac.collections("disaster-data-releases-from-planet-labs-pbc")
    assert list(df["id"]) == ["ev"]
    assert df.loc[0, "catalog"] == "disaster-data-releases-from-planet-labs-pbc"
    assert df.loc[0, "assets"] == "open"  # Source Cooperative files are plain https


def test_slugs_ignore_case_and_unknown_names_say_where_slugs_are():
    with patched_stac(fetch_json=index_web()):
        assert stac._resolve("CBERS")["url"] == "https://stac.scitekno.com.br/v100/"  # as STAC Index lists it
        with pytest.raises(ValueError, match="STAC Index slug"):
            stac._resolve("no-such-catalog")


def test_a_registered_name_never_fetches_stac_index():
    web = index_web()
    with patched_stac(fetch_json=web):
        stac._resolve("earth-search")
    assert INDEX not in web.urls


def test_a_slug_for_a_catalog_georest_registers_is_the_registered_one():
    listing = fixture("stacindex_catalogs") + [{
        "slug": "earth-search", "url": "https://earth-search.aws.element84.com/v1/", "isApi": True,
        "access": "public", "title": "Earth Search", "summary": "AWS"}]
    with patched_stac(fetch_json=index_web(listing=listing)):
        entry = stac._resolve("earth-search")
        assert entry["collections"]  # the registry's own entry, with its featured collections
        df = stac.catalogs(index=True)
    assert list(df["name"]).count("earth-search") == 1  # not listed twice


def test_access_is_inferred_from_host_and_stac_index_access():
    assert catalogs.infer_access("https://planetarycomputer.microsoft.com/api/stac/v1/") == "sign"
    assert catalogs.infer_access("https://cmr.earthdata.nasa.gov/stac/LPCLOUD") == "earthdata"
    assert catalogs.infer_access("https://data.source.coop/a/b/catalog.json") == "open"
    assert catalogs.infer_access("https://api.stac.ceda.ac.uk/", "protected") == "login"
    assert catalogs.infer_access("https://example.org/stac") == "unknown"
    with patched_stac(fetch_json=index_web()):
        df = stac.catalogs(index=True).set_index("name")
    assert df.loc["ceda-stac-api", "assets"] == "login"
    assert df.loc["agroforestry-tree-detection-india-stac-layer", "assets"] == "open"


def test_the_stac_index_list_is_kept_on_disk_between_processes():
    web = index_web()
    with patched_stac(fetch_json=web):
        stac.catalogs(index=True)
        stac._STAC_INDEX.clear()  # as a new process would start
        stac.catalogs(index=True)
    assert web.urls.count(INDEX) == 1


def test_a_stale_list_on_disk_is_used_when_stac_index_is_down():
    with patched_stac(fetch_json=index_web()):
        stac.catalogs(index=True)
    stac._STAC_INDEX.clear()
    import os
    import time

    from georest.cloud import _cache
    path = _cache._path("stacindex-catalogs")
    old = time.time() - 30 * _cache.DAY
    os.utime(path, (old, old))
    with patched_stac(fetch_json=Web({INDEX: CloudError("down", status=503)})):
        df = stac.catalogs(index=True)
    assert "cbers" in set(df["name"])


# --------------------------------------------------------------------------
# Layouts and server quirks the STAC Index sweep found
# --------------------------------------------------------------------------

def test_tls_trusts_certifi_as_well_as_the_system_store(monkeypatch):
    """Windows' store fills in roots on demand, so Python missed half the
    catalogs ("unable to get local issuer certificate"); certifi's bundle
    is loaded on top of the system's."""
    import ssl

    from georest.cloud import _http
    loaded = []

    class Ctx:
        def load_verify_locations(self, cafile=None, **k):
            loaded.append(cafile)

    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: Ctx())
    _http._context.cache_clear()
    try:
        _http._context()
    finally:
        _http._context.cache_clear()
    import certifi
    assert loaded == [certifi.where()]


def test_a_root_url_with_a_query_string_keeps_it_after_the_path():
    root = "https://api.example.ca/stac/?f=json"
    web = Web({"https://api.example.ca/stac/collections": {"collections": [{"id": "a"}], "links": []}})
    with patched_stac(fetch_json=web):
        df = stac.collections(root)
    assert list(df["id"]) == ["a"]
    assert web.urls[0].startswith("https://api.example.ca/stac/collections?f=json")


def pre10(url, children=(), items=(), collection=False):
    """A STAC 0.x / 1.0.0-beta document: no "type"; a collection is known by extent and license."""
    d = {"stac_version": "1.0.0-beta.2", "id": url.rsplit("/", 2)[-2], "description": "",
         "links": [{"rel": "child", "href": h} for h in children] + [{"rel": "item", "href": h} for h in items]}
    if collection:
        d.update(license="CC0-1.0", extent={"spatial": {"bbox": [[0, 0, 1, 1]]},
                                            "temporal": {"interval": [["2013-01-01T00:00:00Z", None]]}})
    return d


def test_pre_1_0_collections_without_a_type_are_found():
    R = "https://old.example/catalog/catalog.json"
    C = "https://old.example/catalog/iserv/collection.json"
    Y = "https://old.example/catalog/iserv/2013/catalog.json"  # items a level down, as NASA's ISERV has
    I = "https://old.example/catalog/iserv/2013/i1.json"
    web = Web({R: pre10(R, [C]), C: pre10(C, [Y], collection=True), Y: pre10(Y, items=[I]),
               I: item(I, "i1", None, "2013-05-01T00:00:00Z", 3, (0, 0, 1, 1))})
    with patched_stac(fetch_json=web):
        assert list(stac.collections(R)["id"]) == ["iserv"]
        assert list(stac.search(R, "iserv")["id"]) == ["i1"]


def test_a_catalog_that_holds_items_but_no_collections_is_searchable():
    """USGS 3DEP lidar's static catalog is one Catalog with 2,285 item links."""
    R = "https://lidar.example/ept/catalog.json"
    I = "https://lidar.example/ept/AK_2012.json"
    root = cat(R, items=["./AK_2012.json"], cid="usgs-3dep-lidar")
    web = Web({R: root, I: item(I, "AK_2012", None, "2012-07-01T00:00:00Z", None, (-150, 60, -149, 61))})
    with patched_stac(fetch_json=web):
        df = stac.collections(R)
        assert list(df["id"]) == ["usgs-3dep-lidar"]
        assert list(stac.search(R, "usgs-3dep-lidar", bbox=(-151, 59, -148, 62))["id"]) == ["AK_2012"]


def test_a_walk_goes_deep_before_wide_so_a_budget_still_finds_collections(monkeypatch):
    """Earth Engine's catalog: 135 provider catalogs, each with collections.
    Breadth first, 40 documents were all providers and no collection."""
    from georest.cloud import _static
    R = "https://gee.example/catalog.json"
    table = {R: cat(R, [f"./p{i}/catalog.json" for i in range(50)])}
    for i in range(50):
        p = f"https://gee.example/p{i}/catalog.json"
        c = f"https://gee.example/p{i}/c/collection.json"
        table[p] = cat(p, ["./c/collection.json"], cid=f"p{i}")
        table[c] = coll(c, f"c{i}")
    monkeypatch.setattr(_static, "PAGE_BUDGET", 10)
    with patched_stac(fetch_json=Web(table)), pytest.warns(UserWarning, match="Stopped walking"):
        df = stac.collections(R)
    assert len(df) >= 4 and df.attrs["truncated"]


def test_items_links_to_feature_collections_are_followed_with_paging():
    """An ArcGIS Hub (OGC API Records) collection, listed in STAC Index as static:
    a Collection whose items are pages of a FeatureCollection."""
    C = "https://hub.example/api/search/v1/collections/all"
    P1, P2 = C + "/items", C + "/items?page=2"
    c = {"type": "Collection", "id": "all", "title": "Everything", "description": "",
         "links": [{"rel": "items", "href": P1}]}
    f = item("x", "r1", None, "2020-01-01T00:00:00Z", None, (0, 0, 1, 1))
    g = item("x", "r2", None, "2021-01-01T00:00:00Z", None, (0, 0, 1, 1))
    web = WebQ({C: c, P1: {"type": "FeatureCollection", "features": [f],
                           "links": [{"rel": "next", "href": P2}]},
                P2: {"type": "FeatureCollection", "features": [g], "links": []}})

    def post(url, body, *a, **k):
        raise CloudError(f"Request failed (404): {url}", status=404)

    with patched_stac(fetch_json=web, post_json_body=post):
        assert list(stac.collections(C)["id"]) == ["all"]
        assert sorted(stac.search(C, "all")["id"]) == ["r1", "r2"]


class WebQ(Web):
    """Web that keeps query strings in the lookup."""

    def __call__(self, url, params=None, *a, **k):
        import urllib.parse
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        self.urls.append(full)
        hit = self.table.get(full) or self.table.get(full.split("?")[0].rstrip("/"))
        if hit is None:
            raise CloudError(f"{full}: no recorded answer (404)", status=404)
        if isinstance(hit, Exception):
            raise hit
        return json.loads(json.dumps(hit))


API = "https://api.example/stac"


def _items(*ids):
    return {"type": "FeatureCollection", "links": [],
            "features": [item(f"{API}/collections/c/items/{i}", i, "c", f"2024-0{n + 1}-01T00:00:00Z", 1,
                              (0, 0, 1, 1)) for n, i in enumerate(ids)]}


def test_a_server_that_refuses_sortby_is_asked_again_without_it():
    """api.fotoshi.com answers 400 "Unsupported sort field"; Panoramax 400s on the sortby list."""
    bodies = []

    def post(url, body, *a, **k):
        bodies.append(dict(body))
        if "sortby" in body:
            raise CloudError("Request failed (400): x\n{\"message\":\"Unsupported sort field\"}", status=400)
        return _items("old", "new")

    with patched_stac(post_json_body=post):
        df = stac.search(API, "c", max_items=5)
    assert [("sortby" in b) for b in bodies] == [True, False]
    assert list(df["id"]) == ["new", "old"]  # sorted here instead


def test_no_post_search_falls_back_to_get_search_then_collection_items():
    """openEO back ends list collections but have no /search (404 to a POST)."""
    def post(url, body, *a, **k):
        raise CloudError("Request failed (404): Cannot POST /search", status=404)

    web = WebQ({API + "/collections/c/items": _items("a")})
    with patched_stac(post_json_body=post, fetch_json=web):
        df = stac.search(API, "c", bbox=(0, 0, 1, 1), max_items=3)
    assert list(df["id"]) == ["a"]
    assert any("/search?" in u for u in web.urls)          # GET /search was tried
    assert any("/collections/c/items?" in u and "bbox=" in u for u in web.urls)


def test_an_api_root_whose_collections_endpoint_fails_is_walked_by_its_child_links():
    """CMR-STAC's root is a catalog of providers; CBERS's root links a static catalog."""
    root = {"type": "Catalog", "id": "root", "description": "", "conformsTo": [],
            "links": [{"rel": "child", "href": API + "/p1/collection.json"}]}
    web = Web({API: root, API + "/collections": CloudError("Request failed (404)", status=404),
               API + "/p1/collection.json": coll(API + "/p1/collection.json", "p1c")})
    with patched_stac(fetch_json=web):
        df = stac.collections(API)
    assert list(df["id"]) == ["p1c"]


# --------------------------------------------------------------------------
# Live (STAC_LIVE=1): catalogs the sweep found georest failing on
# --------------------------------------------------------------------------

@pytest.mark.parametrize("slug", ["google-earth-engine", "usgs-3dep-lidar", "nasa-iserv", "paituli-stac-finland"])
def test_live_stac_index_catalogs_that_used_to_fail_list_collections(slug):
    from .support import LIVE_STAC
    if not LIVE_STAC:
        pytest.skip("network test; set STAC_LIVE=1 (or EDW_LIVE=1) to enable")
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert len(stac.collections(slug, max_items=20))


def test_a_walk_does_not_sink_its_budget_into_one_deep_branch(monkeypatch):
    """MSC GeoMet's first child is a date with a deep tree of its own; depth
    first spent the whole budget there and found no collection."""
    from georest.cloud import _static
    R = "https://deep.example/catalog.json"
    table = {R: cat(R, ["./d0/catalog.json", "./air/collection.json"])}
    for i in range(30):  # a chain of catalogs, none a collection
        u = f"https://deep.example/{'/'.join(f'd{j}' for j in range(i + 1))}/catalog.json"
        table[u] = cat(u, [f"./d{i + 1}/catalog.json"], cid=f"d{i}")
    table["https://deep.example/air/collection.json"] = coll("https://deep.example/air/collection.json", "air")
    monkeypatch.setattr(_static, "PAGE_BUDGET", 10)
    with patched_stac(fetch_json=Web(table)), pytest.warns(UserWarning, match="Stopped walking"):
        df = stac.collections(R)
    assert "air" in set(df["id"])


def test_links_with_spaces_are_encoded():
    """JRC LUCAS: ./AT (NUTS 0 region)/collection.json."""
    from georest.cloud._static import absolute
    assert absolute("./AT (NUTS 0 region)/collection.json", "https://x.example/stac/catalog.json") == \
        "https://x.example/stac/AT%20(NUTS%200%20region)/collection.json"
    assert absolute("./a%20b/c.json", "https://x.example/") == "https://x.example/a%20b/c.json"  # not twice


def test_a_stac_index_json_url_is_static_whatever_isapi_says():
    """boettiger-lab and ers-open-data are listed as APIs but are catalog.json files."""
    entry = catalogs.from_index({"slug": "b", "url": "https://s3.example/stac/catalog.json", "isApi": True,
                                 "access": "public"})
    assert entry["kind"] == "static"


def test_a_url_keeps_its_trailing_slash():
    """api.fgdc.gov/states/al/ answers; without the slash it is a 404."""
    entry = catalogs.from_index({"slug": "al", "url": "https://api.example.gov/states/al/", "isApi": False})
    assert entry["url"] == "https://api.example.gov/states/al/"
    assert catalogs.resolve("https://api.example.gov/states/al/")["url"] == "https://api.example.gov/states/al/"
