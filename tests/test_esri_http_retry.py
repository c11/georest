"""A connection a server drops partway (reset, or a body cut short) is tried
once more: georest's ArcGIS requests only read, so asking again is safe, and
busy public servers (the Forest Service's, USGS's) drop one now and then."""
import http.client
import io
import json
import socket
import urllib.error

import pytest

from georest.esri import _http


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """Retries pause first; the clock is a list here, so no test sleeps."""
    slept = []
    monkeypatch.setattr(_http, "_sleep", slept.append)
    return slept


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


@pytest.mark.parametrize("failure", [
    urllib.error.URLError(TimeoutError(10060, "the connected party did not properly respond")),
    socket.timeout("timed out"),
    urllib.error.URLError(ConnectionRefusedError(10061, "refused")),
], ids=["connect timed out", "read timed out", "refused"])
def test_a_connection_that_times_out_is_tried_once_more_after_a_pause(monkeypatch, waits, failure):
    """A busy Forest Service server (EDW) sometimes does not answer at all
    (WinError 10060); a couple of seconds later it does."""
    urlopen, calls = _server([failure])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    data = _http._request("https://apps.fs.usda.gov/arcx/rest/services/EDW/X/MapServer/0",
                          {"f": "json", "token": ""}, None, post=False, parse_json=True)
    assert data == {"features": []} and len(calls) == 2
    assert waits == [2.0]


def test_a_host_that_does_not_exist_is_not_tried_again(monkeypatch, waits):
    urlopen, calls = _server([urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))])
    monkeypatch.setattr(_http.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="getaddrinfo"):
        _http._request("https://no-such-host.example/arcgis/rest/services/X/MapServer",
                       {"f": "json", "token": ""}, None, post=False, parse_json=True)
    assert len(calls) == 1 and waits == []
