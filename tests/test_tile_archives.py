"""Tile archives (georest.tilearchive): PMTiles read in place by range from
any store, and MBTiles (a local SQLite file), raster and vector. Raster
archives are served by the view server as map tiles (/pmtiles/<id>/z/x/y)
and drawn as tile layers; vector archives open as georest.vector sources,
so the vector path draws, queries and charts them. Small archives are made
here: PMTiles with the pmtiles writer (raster) or GDAL (vector), MBTiles
with sqlite3 (raster) or GDAL (vector)."""
import io
import json
import os
import re
import sqlite3
import urllib.request

import pytest

gpd = pytest.importorskip("geopandas")
pmtiles_writer = pytest.importorskip("pmtiles.writer")
from PIL import Image  # noqa: E402
from pmtiles.tile import Compression, TileType, zxy_to_tileid  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from georest import tilearchive, vector  # noqa: E402
from georest.view import _archives, mapper  # noqa: E402
from georest.view._inputs import classify  # noqa: E402

#: a box over northern Colorado, where every archive here has its tiles
BOUNDS = (-105.5, 40.0, -104.5, 40.8)
LEGEND = {"Forest": "228b22", "Water": "1e90ff"}


def _png(color, size=256):
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(buf, "PNG")
    return buf.getvalue()


def _tiles_over(bounds, zooms):
    from georest.view._bake import tiles_covering
    return [(z, x, y) for z in zooms for x, y in tiles_covering(bounds, z)]


def _color(z, x, y):
    return ((z * 40) % 256, (x * 7) % 256, (y * 11) % 256, 255)


def write_raster_pmtiles(path, zooms=range(0, 7), metadata=None):
    """A PNG PMTiles archive over BOUNDS: each tile one color (from its z, x, y)."""
    tiles = sorted(_tiles_over(BOUNDS, zooms), key=lambda t: zxy_to_tileid(*t))
    with pmtiles_writer.write(str(path)) as w:
        for z, x, y in tiles:
            w.write_tile(zxy_to_tileid(z, x, y), _png(_color(z, x, y)))
        w.finalize({"tile_type": TileType.PNG, "tile_compression": Compression.NONE,
                    "min_lon_e7": int(BOUNDS[0] * 1e7), "min_lat_e7": int(BOUNDS[1] * 1e7),
                    "max_lon_e7": int(BOUNDS[2] * 1e7), "max_lat_e7": int(BOUNDS[3] * 1e7),
                    "center_zoom": 3, "center_lon_e7": int(-105.0 * 1e7), "center_lat_e7": int(40.4 * 1e7)},
                   {"name": "Land cover", **(metadata or {})})
    return str(path)


def write_raster_mbtiles(path, zooms=range(0, 7), metadata=None):
    """A PNG MBTiles file over BOUNDS (rows counted from the south, as MBTiles does)."""
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    meta = {"name": "Land cover", "format": "png", "bounds": ",".join(map(str, BOUNDS)), "minzoom": "0",
            "maxzoom": str(max(zooms)), "type": "overlay", **(metadata or {})}
    con.executemany("INSERT INTO metadata VALUES (?, ?)", list(meta.items()))
    for z, x, y in _tiles_over(BOUNDS, zooms):
        con.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (z, x, (2 ** z - 1) - y, _png(_color(z, x, y))))
    con.commit()
    con.close()
    return str(path)


def _plots():
    rows = []
    for i in range(12):
        x, y = -105.4 + 0.08 * (i % 4), 40.1 + 0.2 * (i // 4)
        rows.append({"plot": i, "forest": ["conifer", "aspen", "grass"][i % 3], "geometry": Point(x, y)})
    return gpd.GeoDataFrame(rows, crs=4326)


def write_vector_archive(path, driver):
    import pyogrio
    pyogrio.write_dataframe(_plots(), str(path), driver=driver, layer="plots", MINZOOM=0, MAXZOOM=10)
    return str(path)


@pytest.fixture
def raster_pm(tmp_path):
    return write_raster_pmtiles(tmp_path / "landcover.pmtiles", metadata={"classLegendDict": LEGEND})


@pytest.fixture
def vector_pm(tmp_path):
    return write_vector_archive(tmp_path / "plots.pmtiles", "PMTiles")


def _tile(sid, z, x, y):
    status, body, ctype, headers = _archives.handle("GET", f"/pmtiles/{sid}/{z}/{x}/{y}", "")
    return status, body, ctype, headers


# ---- reading archives

def test_a_raster_pmtiles_describes_itself(raster_pm):
    a = tilearchive.open_tiles(raster_pm)
    info = a.info()
    assert info["format"] == "pmtiles" and info["kind"] == "raster" and info["tile_type"] == "png"
    assert info["min_zoom"] == 0 and info["max_zoom"] == 6
    assert info["bounds"] == pytest.approx(list(BOUNDS))
    assert info["name"] == "Land cover"
    assert a.metadata()["classLegendDict"] == LEGEND


def test_a_raster_pmtiles_gives_each_tile_and_none_for_a_missing_one(raster_pm):
    a = tilearchive.open_tiles(raster_pm)
    z, x, y = _tiles_over(BOUNDS, [5])[0]
    img = Image.open(io.BytesIO(a.tile(z, x, y)))
    assert img.getpixel((10, 10)) == _color(z, x, y)
    assert a.tile(5, 0, 0) is None  # outside the archive


def test_a_vector_pmtiles_says_it_is_vector_and_opens_as_a_vector_source(vector_pm):
    a = tilearchive.open_tiles(vector_pm)
    assert a.info()["kind"] == "vector" and a.info()["tile_type"] == "mvt"
    src = a.vector_source()
    assert isinstance(src, vector.VectorSource)
    assert src.layers() == ["plots"]


def test_vector_pmtiles_features_by_bbox_in_degrees(vector_pm):
    src = vector.open_vector(vector_pm)
    info = src.info()
    assert info["bounds"][0] == pytest.approx(-105.4, abs=0.01) and info["bounds"][3] == pytest.approx(40.5, abs=0.01)
    df = src.read(bbox=(-105.45, 40.05, -105.25, 40.15))
    # the two plots in that box (plots 0 and 1), at full detail, in degrees
    assert sorted(set(df["plot"])) == [0, 1]
    assert df.crs.to_epsg() == 4326
    xs = sorted(round(g.centroid.x, 3) for g in df.geometry)
    assert xs[0] == pytest.approx(-105.4, abs=1e-3) and xs[-1] == pytest.approx(-105.32, abs=1e-3)


def test_tile_archives_are_not_claimed_as_vectors_before_they_are_opened():
    # a .pmtiles may be raster or vector: what it is is in its header
    assert not vector.is_vector("https://example.com/a.pmtiles")
    assert not vector.is_vector("s3://b/a.mbtiles")


# ---- served as map tiles

def test_map_add_layer_serves_a_raster_pmtiles_as_tiles(raster_pm):
    m = mapper()
    m.addLayer(raster_pm, {}, "LC")
    (layer,) = m.document()["layers"]
    assert layer["type"] == "tilearchive"
    src = layer["source"]
    assert set(src) == {"id", "bounds", "maxZoom", "minZoom", "format"}
    assert src["maxZoom"] == 6 and src["format"] == "png"
    assert raster_pm not in json.dumps(layer)  # the document carries the id, never the path
    z, x, y = _tiles_over(BOUNDS, [4])[0]
    status, body, ctype, headers = _tile(src["id"], z, x, y)
    assert status == 200 and ctype == "image/png"
    assert body == tilearchive.open_tiles(raster_pm).tile(z, x, y)
    assert headers["Access-Control-Allow-Origin"] == "*"


def test_a_missing_tile_is_transparent_and_an_unknown_id_is_not_found(raster_pm):
    m = mapper()
    m.addLayer(raster_pm)
    sid = m.document()["layers"][0]["source"]["id"]
    status, body, ctype, _ = _tile(sid, 5, 0, 0)
    assert status == 200 and ctype == "image/png"
    assert Image.open(io.BytesIO(body)).getpixel((0, 0))[3] == 0
    assert _tile("nope", 1, 0, 0)[0] == 404
    assert _archives.handle("GET", f"/pmtiles/{sid}/a/b/c", "")[0] == 400


def test_the_view_server_routes_pmtiles_requests(raster_pm):
    from georest.view._server import ViewServer
    m = mapper()
    m.addLayer(raster_pm)
    sid = m.document()["layers"][0]["source"]["id"]
    srv = ViewServer()
    base = srv.start(port=0)
    try:
        z, x, y = _tiles_over(BOUNDS, [3])[0]
        with urllib.request.urlopen(f"{base}/pmtiles/{sid}/{z}/{x}/{y}.png") as r:
            assert r.headers["Content-Type"] == "image/png"
            assert r.read() == tilearchive.open_tiles(raster_pm).tile(z, x, y)
    finally:
        srv.stop()


def test_auto_viz_reads_the_legend_an_archive_carries(raster_pm):
    m = mapper()
    m.addLayer(raster_pm, {"autoViz": True})
    layer = m.document()["layers"][0]
    assert layer["viz"]["classLegendDict"] == LEGEND
    assert layer["name"] == "Land cover"


def test_a_legend_given_in_viz_wins_and_colors_lose_their_hash(raster_pm):
    m = mapper()
    m.addLayer(raster_pm, {"autoViz": True, "classLegendDict": {"Snow": "#ffffff"}, "canAreaChart": True})
    viz = m.document()["layers"][0]["viz"]
    assert viz["classLegendDict"] == {"Snow": "ffffff"} and viz["canAreaChart"] is True


def test_a_palette_ramp_in_metadata_becomes_palette_min_max(tmp_path):
    path = write_raster_pmtiles(tmp_path / "ndvi.pmtiles",
                                metadata={"palette": ["#ffffff", "#006400"], "min": 0, "max": 1, "units": "NDVI"})
    assert tilearchive.archive_viz(tilearchive.open_tiles(path).metadata()) == {
        "palette": ["ffffff", "006400"], "min": 0, "max": 1, "units": "NDVI", "name": "Land cover"}


def test_an_html_legend_is_not_guessed_into_classes():
    # TileJSON's legend is HTML for people: no classes come from it
    assert "classLegendDict" not in tilearchive.archive_viz({"legend": "<b>Forest</b>"})


def test_a_json_legend_list_becomes_classes():
    meta = {"legend": json.dumps([{"label": "Forest", "color": "#228b22"}, {"label": "Water", "color": "1e90ff"}])}
    assert tilearchive.archive_viz(meta)["classLegendDict"] == LEGEND


def test_a_vector_pmtiles_goes_on_the_map_through_the_vector_path(vector_pm):
    m = mapper()
    m.addLayer(vector_pm, {}, "Plots")
    layer = m.document()["layers"][0]
    assert layer["type"] == "geojson" and len(layer["source"]["geojson"]["features"]) >= 12
    m.addLayer(vector_pm, {"serve": True, "classProperty": "forest", "class_values": ["conifer", "aspen", "grass"],
                           "class_palette": ["006400", "b5e61d", "f0e68c"], "class_names": ["C", "A", "G"]}, "Served")
    served = m.document()["layers"][1]
    assert served["type"] == "vector"
    from georest.view import _vectorroutes
    status, body, _, _ = _vectorroutes.handle("GET", f"/vector/{served['source']['id']}/FeatureServer/0/query",
                                              "f=geojson&geometry=-105.45,40.05,-105.25,40.15&inSR=4326")
    assert status == 200
    assert sorted({f["properties"]["plot"] for f in json.loads(body)["features"]}) == [0, 1]


def test_viz_layer_names_the_vector_layer_of_an_archive(vector_pm):
    m = mapper()
    m.addLayer(vector_pm, {"layer": "plots"})
    assert m.document()["layers"][0]["name"] == "plots"
    with pytest.raises(Exception, match="nope"):
        mapper().addLayer(vector_pm, {"layer": "nope"})


# ---- MBTiles

def test_a_raster_mbtiles_serves_its_tiles_with_rows_from_the_north(tmp_path):
    path = write_raster_mbtiles(tmp_path / "lc.mbtiles")
    a = tilearchive.open_tiles(path)
    info = a.info()
    assert info["format"] == "mbtiles" and info["kind"] == "raster" and info["tile_type"] == "png"
    assert info["bounds"] == pytest.approx(list(BOUNDS)) and info["max_zoom"] == 6
    z, x, y = _tiles_over(BOUNDS, [6])[-1]
    assert Image.open(io.BytesIO(a.tile(z, x, y))).getpixel((5, 5)) == _color(z, x, y)
    assert a.tile(6, 0, 0) is None
    m = mapper()
    m.addLayer(path, {}, "LC")
    layer = m.document()["layers"][0]
    assert layer["type"] == "tilearchive"
    assert _tile(layer["source"]["id"], z, x, y)[1] == a.tile(z, x, y)


def test_a_vector_mbtiles_reads_as_features(tmp_path):
    path = write_vector_archive(tmp_path / "plots.mbtiles", "MBTiles")
    assert tilearchive.open_tiles(path).info()["kind"] == "vector"
    df = vector.read_vector(path, bbox=(-105.45, 40.05, -105.25, 40.15))
    assert sorted(set(df["plot"])) == [0, 1]
    m = mapper()
    m.addLayer(path)
    assert m.document()["layers"][0]["type"] == "geojson"


def test_a_remote_mbtiles_says_to_download_it():
    with pytest.raises(ValueError, match=r"storage\.download"):
        tilearchive.open_tiles("https://example.com/a.mbtiles")


def test_a_file_that_is_not_an_archive_says_what_it_is(tmp_path):
    bad = tmp_path / "bad.pmtiles"
    bad.write_bytes(b"not a pmtiles archive at all" * 10)
    with pytest.raises(ValueError, match="not a PMTiles archive"):
        tilearchive.open_tiles(str(bad))
    with pytest.raises(FileNotFoundError, match="No file"):
        tilearchive.open_tiles(str(tmp_path / "missing.pmtiles"))


# ---- in a store, read by range (a local S3 stand-in)

@pytest.fixture(scope="module")
def s3_endpoint():
    moto_server = pytest.importorskip("moto.server")
    server = moto_server.ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://{host}:{port}"
    server.stop()


@pytest.fixture
def s3(s3_endpoint, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    import s3fs
    fs = s3fs.S3FileSystem(client_kwargs={"endpoint_url": s3_endpoint})
    if not fs.exists("georest-tiles"):
        fs.mkdir("georest-tiles")
    return {"endpoint_url": s3_endpoint}


def test_a_raster_pmtiles_in_s3_is_read_by_range(raster_pm, s3):
    from georest import storage
    url = storage.upload(raster_pm, "s3://georest-tiles/landcover.pmtiles", storage_options=s3)
    a = tilearchive.open_tiles(url, storage_options=s3)
    assert a.info()["kind"] == "raster"
    z, x, y = _tiles_over(BOUNDS, [6])[0]
    assert a.tile(z, x, y) == tilearchive.open_tiles(raster_pm).tile(z, x, y)
    m = mapper()
    m.addLayer(url, {"storage_options": s3})
    sid = m.document()["layers"][0]["source"]["id"]
    assert _tile(sid, z, x, y)[1] == a.tile(z, x, y)


def test_a_vector_pmtiles_in_s3_reads_features_by_bbox(vector_pm, s3):
    from georest import storage
    url = storage.upload(vector_pm, "s3://georest-tiles/plots.pmtiles", storage_options=s3)
    df = vector.read_vector(url, storage_options=s3, bbox=(-105.45, 40.05, -105.25, 40.15))
    assert sorted(set(df["plot"])) == [0, 1]
    m = mapper()
    m.addLayer(url, {"storage_options": s3})
    assert m.document()["layers"][0]["type"] == "geojson"


# ---- what addLayer was given

@pytest.mark.parametrize("url", ["https://example.com/a.pmtiles", "s3://b/a.pmtiles", "gs://b/x/a.PMTiles",
                                 "az://c/a.pmtiles", "https://example.com/a.pmtiles?sig=1"])
def test_classify_knows_remote_tile_archives(url):
    assert classify(url) == ("tilearchive", url)


def test_classify_knows_local_tile_archives(raster_pm, tmp_path):
    assert classify(raster_pm) == ("tilearchive", raster_pm)
    mb = write_raster_mbtiles(tmp_path / "a.mbtiles")
    assert classify(mb) == ("tilearchive", mb)
    with pytest.raises(ValueError, match="No file"):
        classify(str(tmp_path / "missing.pmtiles"))


def test_a_tile_archive_object_is_its_own_kind(raster_pm):
    a = tilearchive.open_tiles(raster_pm)
    assert classify(a) == ("tilearchive", a)
    m = mapper()
    m.addLayer(a)
    assert m.document()["layers"][0]["type"] == "tilearchive"


# ---- found by STAC search

def _item(href, **asset):
    return {"type": "Feature", "stac_version": "1.0.0", "id": "x", "bbox": list(BOUNDS),
            "geometry": None, "properties": {"datetime": "2024-01-01T00:00:00Z"},
            "assets": {"tiles": {"href": href, "type": "application/vnd.pmtiles", **asset}}, "links": []}


@pytest.fixture
def local_files(monkeypatch):
    from georest.cloud import open as cloud_open
    monkeypatch.setattr(cloud_open, "ALLOW_LOCAL_FILES", True)


def test_pmtiles_are_no_longer_left_for_later():
    from georest.cloud.open import LATER
    assert "pmtiles-raster" not in LATER and "pmtiles-vector" not in LATER


def test_open_asset_opens_a_raster_pmtiles_as_a_tile_archive(raster_pm, local_files):
    from georest.cloud import open_asset
    src = open_asset(_item(raster_pm, **{"pmtiles:tile_type": "png"}), "tiles")
    assert isinstance(src, tilearchive.TileArchive) and src.info()["kind"] == "raster"


def test_open_asset_opens_a_vector_pmtiles_as_a_vector_source(vector_pm, local_files):
    from georest.cloud import open_asset
    src = open_asset(_item(vector_pm), "tiles")
    assert isinstance(src, vector.VectorSource) and src.layers() == ["plots"]


def test_stac_rows_with_pmtiles_go_on_the_map(raster_pm, vector_pm, local_files):
    m = mapper()
    m.addLayer(_item(raster_pm, **{"pmtiles:tile_type": "png"}), {"asset": "tiles"}, "Raster")
    m.addLayer(_item(vector_pm), {"asset": "tiles"}, "Vector")
    assert [lay["type"] for lay in m.document()["layers"]] == ["tilearchive", "geojson"]


def test_open_asset_without_a_name_falls_back_to_a_tile_archive(raster_pm, local_files):
    from georest.cloud import open_asset
    src = open_asset(_item(raster_pm, **{"pmtiles:tile_type": "png"}))
    assert isinstance(src, tilearchive.TileArchive)


# ---- saved pages

def doc_of(html):
    m = re.search(r'<script[^>]*id="geoview-document"[^>]*>(.*?)</script>', html, re.S)
    assert m, "no inline document"
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_a_raster_archive_bakes_its_tiles_beside_the_page(tmp_path, raster_pm, capsys):
    m = mapper()
    m.addLayer(raster_pm, {}, "LC")
    out = tmp_path / "site" / "map.html"
    out.parent.mkdir()
    doc = doc_of(m.export_html(str(out), tile_budget=40))
    (layer,) = doc["layers"]
    baked = layer["source"]["baked"]
    assert baked["url"] == "map_tiles/layer-1/{z}/{x}/{y}.png"
    files = [os.path.join(r, f) for r, _, fs in os.walk(out.parent / "map_tiles") for f in fs]
    assert 0 < len(files) <= 40
    zooms = sorted({int(p.split(os.sep)[-3]) for p in files})
    assert zooms[-1] == baked["maxZoom"] and zooms == list(range(zooms[0], zooms[-1] + 1))
    z, x, y = (int(v) for v in files[0].replace(os.sep, "/").rsplit("/", 3)[1:3] + [
        os.path.splitext(os.path.basename(files[0]))[0]])
    assert open(files[0], "rb").read() == tilearchive.open_tiles(raster_pm).tile(z, x, y)
    assert "id" not in layer["source"] and "/pmtiles/" not in json.dumps(doc)
    assert re.search(r"Baked zooms \d+-\d+ for LC \(\d+ tiles\)\.", capsys.readouterr().out)


def test_a_raster_archive_bakes_inline_as_data_uris(raster_pm):
    m = mapper()
    m.addLayer(raster_pm, {}, "LC")
    doc = doc_of(m.export_html(inline=True, tile_budget=20))
    tiles = doc["layers"][0]["source"]["baked"]["tiles"]
    assert tiles and all(v.startswith("data:image/png;base64,") for v in tiles.values())


def test_the_archive_bake_shares_the_budget_with_cogs(tmp_path, raster_pm):
    m = mapper()
    m.addLayer(raster_pm, {}, "A")
    m.addLayer(raster_pm, {}, "B")
    out = tmp_path / "map.html"
    m.export_html(str(out), tile_budget=30)
    files = [f for _, _, fs in os.walk(tmp_path / "map_tiles") for f in fs]
    assert len(files) <= 30


def test_an_archive_whose_shallowest_zoom_passes_the_budget_is_left_unbaked(tmp_path, capsys):
    """An archive that starts deep (as imagery tiles do, from zoom 12) covers
    many tiles at its shallowest zoom. Baking that zoom whatever the budget
    put 200 tiles into a 20 tile page, and an inline page past its size limit
    failed Map.view() outright; the archive is left as served instead."""
    deep = write_raster_pmtiles(tmp_path / "deep.pmtiles", zooms=range(9, 11))
    m = mapper()
    m.addLayer(deep, {}, "Deep")
    doc = doc_of(m.export_html(inline=True, tile_budget=4))
    (layer,) = doc["layers"]
    assert "baked" not in layer["source"]
    assert "Deep is not baked" in capsys.readouterr().out
    out = tmp_path / "site" / "map.html"
    out.parent.mkdir()
    m.export_html(str(out), tile_budget=4)
    assert not os.path.exists(out.parent / "map_tiles")


def test_a_served_vector_archive_bakes_as_geojson(tmp_path, vector_pm):
    m = mapper()
    m.addLayer(vector_pm, {"serve": True}, "Plots")
    doc = doc_of(m.export_html(str(tmp_path / "map.html")))
    assert doc["layers"][0]["type"] == "geojson"


def test_center_object_fits_a_tile_archive(raster_pm):
    m = mapper()
    m.centerObject(raster_pm)
    m.centerObject(tilearchive.open_tiles(raster_pm))
    from georest.view._map import bounds_of
    assert bounds_of(raster_pm) == pytest.approx(list(BOUNDS))


# ---- over http, by range (a local web server that answers Range requests)

@pytest.fixture
def web(tmp_path):
    import http.server
    import threading
    asked = []

    class Ranged(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.do_GET(head=True)

        def do_GET(self, head=False):
            path = tmp_path / self.path.lstrip("/").split("?", 1)[0]
            if not path.is_file():
                self.send_response(404)
                self.end_headers()
                return
            body = path.read_bytes()
            rng = self.headers.get("Range")
            asked.append(rng)
            if rng and rng.startswith("bytes="):
                a, _, b = rng[len("bytes="):].partition("-")
                start, end = int(a), min(int(b) if b else len(body) - 1, len(body) - 1)
                part = body[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            else:
                part = body
                self.send_response(200)
            self.send_header("Content-Length", str(len(part)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if not head:
                self.wfile.write(part)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ranged)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", asked
    srv.shutdown()


def test_a_raster_pmtiles_over_http_is_read_by_range(tmp_path, web, raster_pm):
    import shutil
    shutil.copy(raster_pm, tmp_path / "served.pmtiles")
    base, asked = web
    a = tilearchive.open_tiles(f"{base}/served.pmtiles")
    z, x, y = _tiles_over(BOUNDS, [6])[0]
    assert a.tile(z, x, y) == tilearchive.open_tiles(raster_pm).tile(z, x, y)
    assert asked and all(r and r.startswith("bytes=") for r in asked)


def test_a_vector_pmtiles_over_http_reads_features_by_bbox(tmp_path, web, vector_pm):
    import shutil
    shutil.copy(vector_pm, tmp_path / "served.pmtiles")
    base, _ = web
    df = vector.read_vector(f"{base}/served.pmtiles", bbox=(-105.45, 40.05, -105.25, 40.15))
    assert sorted(set(df["plot"])) == [0, 1]
