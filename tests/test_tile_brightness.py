"""A tile service's gray pictures read as data (georest.tiles.brightness), so
the map colors them with a ramp of its own and Query and Chart area answer
with the brightness. A local server stands in for the tile service: a world
of three zoom levels, dark everywhere but one tile."""
import functools
import http.server
import io
import threading

import numpy as np
import pytest

pytest.importorskip("rio_tiler")
from PIL import Image  # noqa: E402

from georest import tiles  # noqa: E402
from georest.view import mapper  # noqa: E402

#: the one lit tile at the deepest level (z2: x 1, y 1 is 90 W to 0, 0 to 66.5 N)
LIT = (2, 1, 1)
GRAY = 200


def _png(gray, alpha):
    a = np.zeros((256, 256, 4), np.uint8)
    a[..., :3], a[..., 3] = gray, alpha
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def _lit(z, x, y):
    """Whether tile z/x/y covers the lit tile (its parents do)."""
    lz, lx, ly = LIT
    return z <= lz and (lx >> (lz - z), ly >> (lz - z)) == (x, y)


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    root = tmp_path / "tiles"
    for z in range(3):
        for x in range(2 ** z):
            for y in range(2 ** z):
                d = root / str(z) / str(y)
                d.mkdir(parents=True, exist_ok=True)
                # dark tiles are transparent, as night lights' are
                (d / f"{x}.png").write_bytes(_png(GRAY, GRAY) if _lit(z, x, y) else _png(0, 0))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/{{z}}/{{y}}/{{x}}.png"
    httpd.shutdown()
    httpd.server_close()


def test_a_gray_tile_service_reads_as_brightness(service):
    src = tiles.brightness(service, max_zoom=2)
    info = src.describe()
    assert info.bands == ("brightness",)
    assert info.crs == "EPSG:3857"
    df = src.sample_points([-45.0, 100.0], [30.0, -30.0])
    assert df["brightness"].tolist() == [GRAY, 0]


def test_a_missing_tile_reads_as_dark(service):
    src = tiles.brightness(service.replace(".png", "-none.png"), max_zoom=2)
    assert src.sample_points([-45.0], [30.0])["brightness"].tolist() == [0]


def test_an_area_s_brightness_is_averaged(service):
    src = tiles.brightness(service, max_zoom=2)
    df = src.reduce([-80.0, 10.0, -10.0, 50.0], "mean")
    assert df.loc[df["band"] == "brightness", "mean"].iloc[0] == pytest.approx(GRAY)


def test_the_map_colors_the_brightness_with_a_ramp_of_its_own(service):
    from georest.view import _cogroutes
    m = mapper()
    m.addLayer(tiles.brightness(service, max_zoom=2), {"palette": ["000000", "ff0000"], "min": 0, "max": 255},
               "Lights")
    layer = m.document()["layers"][0]
    assert layer["type"] == "cog"
    assert layer["viz"]["palette"] == ["000000", "ff0000"]
    status, png, ctype, _ = _cogroutes.handle("GET", f"/cog/{layer['source']['id']}/{'/'.join(map(str, LIT))}.png", "")
    assert status == 200 and ctype == "image/png"
    rgba = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))
    # 200 of 255 along black to red
    assert tuple(rgba[128, 128]) == pytest.approx((round(255 * GRAY / 255), 0, 0, 255), abs=2)


@pytest.mark.parametrize("template, why", [
    ("https://example.com/wms?bbox={bbox-epsg-3857}", "{z}, {x} and {y}"),
    ("https://example.com/{time}/{z}/{y}/{x}.png", "{time}"),
    ("https://{s}.example.com/{z}/{x}/{y}.png", "{s}"),
])
def test_a_template_it_cannot_read_is_refused(template, why):
    with pytest.raises(ValueError, match=__import__("re").escape(why)):
        tiles.brightness(template, max_zoom=8)


def test_a_service_that_does_not_say_its_deepest_level_needs_max_zoom(service):
    with pytest.raises(ValueError, match="max_zoom"):
        tiles.brightness(service)
