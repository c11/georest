"""RouteContract: the source contract's questions, asked through the map
server, as the viewer asks them.

A test module subclasses it and provides `served`: (server, id, inside),
where id is a registered source and inside a [w, s, e, n] box with data.
Phase 1 runs it for COGs reached every way; ArcGIS and vector sources join
in phase 4.
"""
import io
import json
import math
import urllib.error
import urllib.request

from PIL import Image


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def post(url, payload, headers=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def tile_of(lon, lat, z):
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def box_polygon(b):
    return {"type": "Polygon", "coordinates": [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]]}


class RouteContract:
    def test_tile_inside_is_a_png_any_origin_may_read(self, served):
        srv, sid, inside = served
        x, y = tile_of((inside[0] + inside[2]) / 2, (inside[1] + inside[3]) / 2, 13)
        status, headers, body = get(f"{srv.base}/cog/{sid}/13/{x}/{y}.png", {"Origin": "https://colab.example"})
        assert status == 200 and headers["Content-Type"] == "image/png"
        assert headers["Access-Control-Allow-Origin"] == "*"
        img = Image.open(io.BytesIO(body))
        assert img.size == (256, 256)

    def test_point_inside_has_values(self, served):
        srv, sid, inside = served
        lon, lat = (inside[0] + inside[2]) / 2, (inside[1] + inside[3]) / 2
        status, _, body = get(f"{srv.base}/cog/point?ids={sid}&lon={lon}&lat={lat}")
        out = json.loads(body)
        assert status == 200 and out["rows"][0]["id"] == sid
        assert any(v is not None for v in out["rows"][0]["values"].values())

    def test_stats_inside(self, served):
        srv, sid, inside = served
        status, headers, body = post(f"{srv.base}/cog/stats", {"ids": [sid], "geometry": box_polygon(inside),
                                                               "stat": "mean"})
        out = json.loads(body)
        assert status == 200 and headers["Access-Control-Allow-Origin"] == "*"
        assert out["rows"][0]["id"] == sid and out["rows"][0]["count"] > 0 and out["scale_m"] > 0

    def test_transitions_inside(self, served):
        srv, sid, inside = served
        status, _, body = post(f"{srv.base}/cog/transitions", {"ids": [sid, sid], "geometry": box_polygon(inside)})
        out = json.loads(body)
        assert status == 200 and sum(r["pixels"] for r in out["rows"]) > 0
        assert all(r["from_value"] == r["to_value"] for r in out["rows"])
