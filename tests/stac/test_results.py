import urllib.error

import pytest

from georest.stac import _http
from georest.stac._results import Results, row_from_collection, row_from_item

from .fakes import PC, PORTOLAN, fixture


def test_item_row_has_the_common_fields_and_absolute_hrefs():
    item = fixture("pc_search_io_lulc")["features"][0]
    row = row_from_item(item, "planetary-computer", PC + "/collections/io-lulc-annual-v02/items/" + item["id"])
    assert row["kind"] == "item" and row["id"] == item["id"] and row["catalog"] == "planetary-computer"
    assert row["collection"] == "io-lulc-annual-v02"
    assert len(row["bbox"]) == 4 and row["datetime"]
    assert row["assets"]["data"]["href"].startswith("https://")
    assert row["assets"]["data"]["opens_as"] == "cog"
    assert row["_raw"] is item


def test_static_collection_row_resolves_relative_hrefs():
    coll = fixture("portolan_gebieden")
    url = PORTOLAN + "/kadaster/bestuurlijke_gebieden/collection.json"
    row = row_from_collection(coll, "portolan-nl", url)
    assert row["kind"] == "collection" and row["url"] == url
    assert row["assets"]["gemeentegebied"]["href"] == PORTOLAN + "/kadaster/bestuurlijke_gebieden/gemeentegebied.parquet"
    assert row["assets"]["gemeentegebied"]["opens_as"] == "geoparquet"
    assert row["assets"]["pmtiles"]["opens_as"] == "pmtiles-vector"
    assert row["assets"]["thumbnail"]["opens_as"] is None
    assert row["bbox"] == [3.205182, 50.733413, 7.244186, 53.582785]


def test_results_to_frame_carries_failures():
    r = Results([{"kind": "item", "id": "a", "assets": {}}], failed=[{"catalog": "x", "error": "timed out"}])
    df = r.to_frame()
    assert list(df["id"]) == ["a"] and df.attrs["failed"] == [{"catalog": "x", "error": "timed out"}]
    assert r.failed == [{"catalog": "x", "error": "timed out"}]
    assert Results().failed == [] and Results().to_frame().empty


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_get_json_retries_then_names_the_url(monkeypatch):
    calls = []

    def fail(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, None)

    monkeypatch.setattr(_http.urllib.request, "urlopen", fail)
    monkeypatch.setattr(_http, "BACKOFF", (0, 0, 0))
    with pytest.raises(_http.STACError) as e:
        _http.get_json("https://example.com/stac/search", body={"a": 1})
    assert len(calls) == 4 and "https://example.com/stac/search" in str(e.value) and e.value.status == 503

    answers = iter([urllib.error.HTTPError("u", 503, "x", {}, None), _Resp(b'{"ok": true}')])

    def flaky(req, timeout=None):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(_http.urllib.request, "urlopen", flaky)
    assert _http.get_json("https://example.com/x") == {"ok": True}


def test_a_400_is_not_retried_and_keeps_the_servers_reason(monkeypatch):
    import io
    calls = []

    def bad(req, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {},
                                     io.BytesIO(b'{"description": "datetime value is invalid"}'))

    monkeypatch.setattr(_http.urllib.request, "urlopen", bad)
    with pytest.raises(_http.STACError, match="datetime value is invalid"):
        _http.get_json("https://example.com/search", body={})
    assert len(calls) == 1


def test_requests_name_georest():
    assert _http.USER_AGENT.startswith("georest/")
