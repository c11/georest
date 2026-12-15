"""A series of services found by one search goes on the map as any service
does: a portal search reads every page it is asked for, a search result is
named by its title, and a list of tile services found by a search plays as a
time lapse, each frame labeled by the date in its title (Esri's World
Imagery Wayback releases are such a series)."""
import pytest

from georest.esri import portal
from georest.view import mapper


def _item(i, title=None, type_="WMTS"):
    url = (f"https://tiles.example.com/MapServer/tile/{i}/{{level}}/{{row}}/{{col}}" if type_ == "WMTS"
           else f"https://metadata.example.com/arcgis/rest/services/Release_{i}/MapServer")
    return {"id": f"id{i}", "title": title or f"Item {i}", "type": type_, "owner": "esri_imagery", "url": url}


def test_a_search_reads_every_page_up_to_its_limit(monkeypatch):
    items = [_item(i) for i in range(250)]
    asked = []

    def fetch(url, params):
        asked.append(dict(params))
        start, num = int(params.get("start", 1)), int(params["num"])
        page = items[start - 1:start - 1 + num]
        nxt = start + num if start - 1 + num < len(items) else -1
        return {"results": page, "nextStart": nxt, "total": len(items)}

    monkeypatch.setattr(portal, "fetch_json", fetch)
    got = portal.searchPortal("", portal="agol", raw_q="x", limit=250)
    assert len(got) == 250 and [g["id"] for g in got] == [f"id{i}" for i in range(250)]
    assert [p.get("start", 1) for p in asked] == [1, 101, 201] and all(p["num"] <= 100 for p in asked)
    asked.clear()
    assert len(portal.searchPortal("", portal="agol", raw_q="x", limit=120)) == 120
    assert len(asked) == 2 and asked[1]["num"] == 20


def test_a_search_stops_when_the_portal_has_no_more(monkeypatch):
    monkeypatch.setattr(portal, "fetch_json", lambda url, params: {"results": [_item(1), _item(2)], "nextStart": -1})
    assert len(portal.searchPortal("", portal="agol", raw_q="x", limit=500)) == 2


WAYBACK = [_item(i, f"World Imagery (Wayback {d})") for i, d in
           enumerate(["2019-01-09", "2014-02-20", "2023-05-03"])]


def test_a_search_result_is_named_by_its_title():
    m = mapper()
    m.addLayer(WAYBACK[0])
    assert m.document()["layers"][0]["name"] == "World Imagery (Wayback 2019-01-09)"


def test_tile_services_found_by_a_search_play_as_a_time_lapse_by_the_dates_in_their_titles():
    m = mapper()
    m.addTimeLapse(WAYBACK + [_item(9, "World Imagery (Wayback 2014-02-20) Metadata", "Map Service")])
    layer = m.document()["layers"][0]
    assert layer["type"] == "xyz.timelapse"
    assert [f["label"] for f in layer["source"]["frames"]] == ["2014-02-20", "2019-01-09", "2023-05-03"]
    assert layer["source"]["frames"][0]["url"].endswith("/tile/1/{z}/{y}/{x}")
    assert layer["name"] == "World Imagery (Wayback)"


def test_tile_services_without_dates_are_labeled_by_title_in_search_order():
    m = mapper()
    m.addTimeLapse([_item(1, "North"), _item(2, "South")], name="Two")
    assert [f["label"] for f in m.document()["layers"][0]["source"]["frames"]] == ["North", "South"]


def test_a_list_with_nothing_to_draw_as_tiles_still_says_what_it_takes():
    m = mapper()
    with pytest.raises((NotImplementedError, ValueError), match="time"):
        m.addTimeLapse([_item(1, "A metadata layer", "Map Service")])


BASE_ONLY = {"id": "abc123", "title": "World Imagery (Wayback 2026-11-18)", "type": "WMTS",
             "owner": "esri_imagery", "url": "https://tiles.example.com/arcgis/rest/services/World_Imagery/WMTS",
             "item_url": "https://www.arcgis.com/sharing/rest/content/items/abc123"}
ITEM_DATA = {"templateUrl": "https://tiles.example.com/arcgis/rest/services/World_Imagery/WMTS/1.0.0/"
                            "default028mm/MapServer/tile/3692/{level}/{row}/{col}"}


def test_a_wmts_item_listed_without_a_template_has_it_read_from_the_item(monkeypatch):
    asked = []
    monkeypatch.setattr(portal, "fetch_json", lambda url, params=None, **k: asked.append(url) or ITEM_DATA)
    assert portal.getTileTemplate(BASE_ONLY) == ITEM_DATA["templateUrl"]
    assert asked == ["https://www.arcgis.com/sharing/rest/content/items/abc123/data"]
    asked.clear()
    assert portal.getTileTemplate(WAYBACK[0]) == WAYBACK[0]["url"] and asked == []   # already a template


def test_such_an_item_is_a_frame_of_its_series_and_a_layer_of_its_own(monkeypatch):
    monkeypatch.setattr(portal, "fetch_json", lambda url, params=None, **k: ITEM_DATA)
    m = mapper()
    m.addTimeLapse(WAYBACK + [BASE_ONLY])
    frames = m.document()["layers"][0]["source"]["frames"]
    assert frames[-1]["label"] == "2026-11-18" and frames[-1]["url"].endswith("/tile/3692/{z}/{y}/{x}")
    m2 = mapper()
    m2.addLayer(BASE_ONLY)
    layer = m2.document()["layers"][0]
    assert layer["type"] == "xyz" and layer["source"]["url"].endswith("/tile/3692/{z}/{y}/{x}")
    assert layer["name"] == "World Imagery (Wayback 2026-11-18)"


def test_search_results_say_where_their_item_is(monkeypatch):
    monkeypatch.setattr(portal, "fetch_json", lambda url, params: {"results": [_item(1)], "nextStart": -1})
    assert portal.searchPortal("", portal="agol", raw_q="x")[0]["item_url"] == \
        "https://www.arcgis.com/sharing/rest/content/items/id1"


META = [_item(20 + i, f"World Imagery (Wayback {d}) Metadata", "Map Service")
        for i, d in enumerate(["2019-01-09", "2014-02-20", "2023-05-03"])]


def test_each_frame_carries_the_service_found_with_the_same_date():
    m = mapper()
    m.addTimeLapse(WAYBACK + META)
    frames = m.document()["layers"][0]["source"]["frames"]
    assert [f["label"] for f in frames] == ["2014-02-20", "2019-01-09", "2023-05-03"]
    assert [f["service"] for f in frames] == [META[1]["url"], META[0]["url"], META[2]["url"]]
    # a frame with no service of its date has none
    m2 = mapper()
    m2.addTimeLapse(WAYBACK + META[:1])
    assert [("service" in f) for f in m2.document()["layers"][0]["source"]["frames"]] == [False, True, False]


def test_wayback_finds_the_releases_and_their_metadata_between_two_dates(monkeypatch):
    import georest.esri as esri
    asked = {}

    def search(query, **kw):
        asked.update(kw)
        return WAYBACK + META + [_item(99, "Something else")]

    monkeypatch.setattr(portal, "searchPortal", search)
    got = esri.wayback(start="2015-01-01", end="2020-12-31")
    assert [g["title"] for g in got] == ["World Imagery (Wayback 2019-01-09)", "World Imagery (Wayback 2019-01-09) Metadata"]
    assert asked["portal"] == "agol" and "esri_imagery" in asked["raw_q"] and asked["limit"] >= 500
    every = esri.wayback()
    assert len(every) == 6
    m = mapper()
    m.addTimeLapse(every)
    assert len(m.document()["layers"][0]["source"]["frames"]) == 3
