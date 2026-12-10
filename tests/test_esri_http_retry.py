"""A connection a server drops partway (reset, or a body cut short) is tried
once more: georest's ArcGIS requests only read, so asking again is safe, and
busy public servers (the Forest Service's, USGS's) drop one now and then."""
import http.client
import io
import json

import pytest

from georest.esri import _http


class _Response(io.BytesIO):
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _server(failures):
    """urlopen that fails with each of ``failures`` in turn, then answers."""
    calls = []

    def urlopen(req, timeout=None):
        calls.append(req)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        return _Response(json.dumps({"features": []}).encode())

    return urlopen, calls


@pytest.mark.parametrize("failure", [ConnectionResetError(10054, "reset by the remote host"),
                                     http.client.IncompleteRead(b"{", 10),
                                     http.client.RemoteDisconnected("closed")],
                         ids=["reset", "cut short", "disconnected"])
@pytest.mark.parametrize("post", [False, True], ids=["GET", "POST"])
def test_a_dropped_connection_is_tried_once_more(monkeypatch, failure, post):
    urlopen, calls = _server([failure])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    data = _http._request("https://example.com/arcgis/rest/services/X/FeatureServer/0/query",
                          {"where": "1=1", "token": ""}, None, post=post, parse_json=True)
    assert data == {"features": []} and len(calls) == 2


def test_a_connection_dropped_twice_is_an_error_naming_it(monkeypatch):
    urlopen, calls = _server([ConnectionResetError(10054, "reset"), ConnectionResetError(10054, "reset")])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="connection was dropped"):
        _http._request("https://example.com/arcgis/rest/services/X/FeatureServer/0/query",
                       {"where": "1=1", "token": ""}, None, post=False, parse_json=True)
    assert len(calls) == 2


@pytest.mark.parametrize("code", [502, 503, 504])
def test_a_gateway_error_is_tried_once_more(monkeypatch, code):
    import urllib.error
    err = urllib.error.HTTPError("https://example.com", code, "Bad Gateway", {}, io.BytesIO(b""))
    urlopen, calls = _server([err])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    data = _http._request("https://example.com/arcgis/rest/services/X/ImageServer/computeStatisticsHistograms",
                          {"f": "json", "token": ""}, None, post=False, parse_json=True)
    assert data == {"features": []} and len(calls) == 2


def test_a_client_error_is_not_tried_again(monkeypatch):
    import urllib.error
    err = urllib.error.HTTPError("https://example.com", 400, "Bad Request", {}, io.BytesIO(b""))
    urlopen, calls = _server([err])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match=r"\(400\)"):
        _http._request("https://example.com/arcgis/rest/services/X/FeatureServer/0/query",
                       {"where": "1=1", "token": ""}, None, post=False, parse_json=True)
    assert len(calls) == 1
