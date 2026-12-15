"""export_html with COG layers: tiles baked beside the page or inline."""
import json
import os
import re

import pytest

pytest.importorskip("rio_tiler")

from georest.view import _bake  # noqa: E402
from georest.view._map import mapper  # noqa: E402

from ..cog.conftest import write_landcover  # noqa: E402


def doc_of(html):
    m = re.search(r'<script[^>]*id="geoview-document"[^>]*>(.*?)</script>', html, re.S)
    assert m, "no inline document"
    return json.loads(m.group(1).replace("<\\/", "</"))


@pytest.fixture
def lc(tmp_path):
    return write_landcover(tmp_path / "lc2019.tif", n=256)


@pytest.fixture
def lc2(tmp_path):
    return write_landcover(tmp_path / "lc2020.tif", n=256, seed=1)


def test_tiles_are_written_beside_the_page_within_the_budget(tmp_path, lc, capsys):
    m = mapper()
    m.addLayer(lc, {}, "Land cover")
    out = tmp_path / "site" / "map.html"
    out.parent.mkdir()
    html = m.export_html(str(out), tile_budget=60)
    doc = doc_of(html)
    (layer,) = doc["layers"]
    baked = layer["source"]["baked"]
    assert baked["url"] == "map_tiles/layer-1/0/{z}/{x}/{y}.png"
    files = [os.path.join(r, f) for r, _, fs in os.walk(out.parent / "map_tiles") for f in fs]
    assert 0 < len(files) <= 60
    zooms = sorted({int(p.split(os.sep)[-3]) for p in files})
    assert zooms[-1] == baked["maxZoom"] and zooms == list(range(zooms[0], zooms[-1] + 1))
    assert re.search(r"Baked zooms \d+-\d+ for Land cover \(\d+ tiles\)\.", capsys.readouterr().out)
    assert doc["cog"] == {"base": None}


def test_the_exported_page_never_points_at_the_local_server(tmp_path, lc):
    m = mapper()
    m.addLayer(lc)
    html = m.export_html(str(tmp_path / "map.html"), tile_budget=20)
    assert "/cog/" not in html and "127.0.0.1" not in html


def test_inline_embeds_data_uris_and_returns_one_file(lc):
    m = mapper()
    m.addLayer(lc)
    html = m.export_html(inline=True, tile_budget=20)
    baked = doc_of(html)["layers"][0]["source"]["baked"]
    assert baked["tiles"] and all(v.startswith("data:image/png;base64,") for v in baked["tiles"].values())
    assert all(re.fullmatch(r"\d+/\d+/\d+", k) for k in baked["tiles"])


def test_no_filename_means_inline(lc):
    m = mapper()
    m.addLayer(lc)
    assert "tiles" in doc_of(m.export_html(tile_budget=10))["layers"][0]["source"]["baked"]


def test_inline_skips_transparent_tiles(lc):
    m = mapper()
    m.addLayer(lc)
    tiles = doc_of(m.export_html(inline=True, tile_budget=200))["layers"][0]["source"]["baked"]["tiles"]
    import base64

    from georest.cog import TRANSPARENT_PNG
    assert not any(base64.b64decode(v.split(",", 1)[1]) == TRANSPARENT_PNG for v in tiles.values())


def test_inline_over_the_limit_is_refused_with_the_fix(lc, monkeypatch):
    monkeypatch.setattr(_bake, "INLINE_MAX_BYTES", 100)
    m = mapper()
    m.addLayer(lc)
    with pytest.raises(ValueError, match=r"export_html\(filename\)|tile_budget"):
        m.export_html(inline=True, tile_budget=20)


def test_a_time_lapse_bakes_every_frame(tmp_path, lc, lc2):
    m = mapper()
    m.addTimeLapse({"2019": lc, "2020": lc2})
    html = m.export_html(str(tmp_path / "tl.html"), tile_budget=40)
    frames = doc_of(html)["layers"][0]["source"]["frames"]
    assert [f["baked"]["url"] for f in frames] == ["tl_tiles/layer-1/0/{z}/{x}/{y}.png",
                                                   "tl_tiles/layer-1/1/{z}/{x}/{y}.png"]
    assert frames[0]["baked"]["maxZoom"] == frames[1]["baked"]["maxZoom"]


def test_the_budget_is_shared_across_layers(tmp_path, lc, lc2):
    m = mapper()
    m.addLayer(lc)
    m.addLayer(lc2)
    m.export_html(str(tmp_path / "two.html"), tile_budget=30)
    files = [f for _, _, fs in os.walk(tmp_path / "two_tiles") for f in fs]
    assert len(files) <= 30


def test_a_map_without_cogs_exports_as_before(tmp_path):
    m = mapper()
    m.addLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    html = m.export_html(str(tmp_path / "plain.html"))
    assert not (tmp_path / "plain_tiles").exists()
    assert doc_of(html)["cog"] is None


def test_tile_cover_and_extent_zoom():
    bounds = [-105.2, 40.0, -105.0, 40.2]
    z0 = _bake.extent_zoom(bounds)
    assert len(_bake.tiles_covering(bounds, z0)) <= 4
    assert len(_bake.tiles_covering(bounds, z0 + 1)) > 4 or z0 == 24


@pytest.mark.parametrize("budget", [20, 30, 60])
def test_the_budget_goes_zoom_by_zoom_top_layer_first(lc, lc2, budget):
    """Layers share the budget a zoom at a time, from the top of the map (the
    layer added last, the one it shows) down: the first layer added must not
    take every zoom while the one drawn over it is baked coarsely."""
    m = mapper()
    m.addLayer(lc, {}, "Under")
    m.addLayer(lc2, {}, "Over")
    doc = doc_of(m.export_html(inline=True, tile_budget=budget))
    under, over = (layer["source"]["baked"]["maxZoom"] for layer in doc["layers"])
    assert over >= under >= over - 1


def test_a_time_lapse_draws_each_tile_for_every_frame_before_the_next_tile(tmp_path, lc, lc2, monkeypatch):
    """A tile's frames are drawn one after another, while the chunks they
    share are still in the chunk cache: NOAA's GFS analysis over the globe
    needs more chunks than the cache holds, and drawn frame by frame each
    tile downloaded its chunks again for every frame (24 frames: over 30
    minutes)."""
    from georest.view._cogroutes import REGISTRY
    asked = []
    real = {}
    m = mapper()
    m.addTimeLapse({"2019": lc, "2020": lc2}, {}, "tl")
    for fi, frame in enumerate(m.document()["layers"][0]["source"]["frames"]):
        src = REGISTRY[frame["id"]].source
        real[fi] = src.tile
        monkeypatch.setattr(src, "tile", lambda z, x, y, plan, fi=fi: asked.append((z, x, y, fi)) or real[fi](z, x, y, plan))
    m.export_html(str(tmp_path / "tl.html"), tile_budget=40)
    tiles = [(z, x, y) for z, x, y, _fi in asked]
    assert len(asked) > 2
    assert [fi for *_t, fi in asked] == [0, 1] * (len(asked) // 2)
    assert tiles[0::2] == tiles[1::2]


@pytest.fixture
def uv(tmp_path):
    import numpy as np

    from georest.cog import write_cog

    from ..cog.conftest import TRANSFORM
    a = np.stack([np.full((64, 64), 10.0, "float32"), np.zeros((64, 64), "float32")])
    return write_cog(a, tmp_path / "uv.tif", TRANSFORM, "EPSG:5070", band_names=["u", "v"])


def _baked_wind(m, budget):
    (layer,) = _bake.bake(m.document(), tile_budget=budget)["layers"]
    frame = layer["source"]["frames"][0] if "frames" in layer["source"] else layer["source"]
    return layer, frame["baked"]


def test_wind_particles_ask_only_for_the_zooms_baked(uv):
    """The particles fetch u/v tiles at the map's zoom up to windMaxTileZoom;
    past the zoom baked they found no tile and drew nothing (the NOAA
    weather notebook's wind maps on georest.io)."""
    m = mapper()
    m.addWindLayer(uv, {})
    ceiling = m.document()["layers"][0]["viz"]["windMaxTileZoom"]
    layer, baked = _baked_wind(m, budget=3)
    assert baked["maxZoom"] < ceiling
    assert layer["viz"]["windMaxTileZoom"] == baked["maxZoom"]


def test_wind_is_baked_no_deeper_than_its_particles_read(uv):
    """Tiles past windMaxTileZoom are never asked for: the budget is not spent on them."""
    m = mapper()
    m.addWindLayer(uv, {})
    ceiling = m.document()["layers"][0]["viz"]["windMaxTileZoom"]
    layer, baked = _baked_wind(m, budget=200)
    assert baked["maxZoom"] == ceiling
    assert layer["viz"]["windMaxTileZoom"] == ceiling
