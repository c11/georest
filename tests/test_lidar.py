"""georest.lidar: lidar point clouds (COPC) as rasters like any other.

The gridding is tested on synthetic points with known answers; rasters()
end to end with a stand-in for the tiles and the reader; one live read is
gated by LIDAR_LIVE."""
import os

import numpy as np
import pytest
from rasterio.transform import from_origin

from georest import lidar

RES = 1.0
TR = from_origin(0.0, 20.0, RES, RES)  # 20 x 20 m, 1 m cells
SHAPE = (20, 20)


def scene(seed=0):
    """Flat ground at 100 m; a 10 m tree over x 5-9, y 5-9 (first returns
    off its top, ground returns under it); a low-noise point at 500 m."""
    rng = np.random.default_rng(seed)
    rows = []  # x, y, z, classification, intensity, return_number
    for x in np.arange(0.25, 20, 0.5):
        for y in np.arange(0.25, 20, 0.5):
            if 5 <= x < 10 and 10 < y <= 15:  # the tree: rows 5-9 are y 10-15 (north up)
                rows += [(x, y, 110.0, 1, 40, 1), (x, y, 100.0, 2, 10, 2)]
            else:
                rows.append((x, y, 100.0 + rng.normal(0, 0.01), 2, 20, 1))
    rows.append((12.3, 3.3, 500.0, 7, 99, 1))  # low noise
    cols = np.array(rows, dtype="float64").T
    names = ("x", "y", "z", "classification", "intensity", "return_number")
    out = {k: cols[i] for i, k in enumerate(names)}
    for k in ("classification", "return_number"):
        out[k] = out[k].astype(int)
    return out


def test_the_products_on_known_points():
    g = lidar.grid_points(scene(), TR, SHAPE)
    assert set(g) == set(lidar.PRODUCTS)
    tree = (slice(5, 10), slice(5, 10))
    assert np.allclose(g["surface"][tree], 110)
    assert np.allclose(g["ground"], 100, atol=0.05)
    assert np.allclose(g["height_above_ground"][tree], 10, atol=0.05)
    assert np.allclose(g["height_above_ground"][0:3, 0:3], 0, atol=0.05)
    assert np.allclose(g["density"][0:3, 0:3], 4)  # 4 points in each open 1 m cell
    assert np.allclose(g["density"][tree], 8)
    assert np.allclose(g["intensity"][tree], 40) and np.allclose(g["intensity"][0:3, 0:3], 20)  # first returns
    assert np.allclose(g["ground_fraction"][tree], 0.5) and np.allclose(g["ground_fraction"][0:3, 0:3], 1)


def test_noise_is_left_out():
    g = lidar.grid_points(scene(), TR, SHAPE)
    row, col = 16, 12  # where the 500 m noise point is
    assert g["surface"][row, col] < 101


def test_small_ground_gaps_are_filled_and_large_ones_stay_empty():
    pts = scene()
    hole = (pts["x"] >= 14) & (pts["x"] < 16) & (pts["y"] >= 14) & (pts["y"] < 16) & (pts["classification"] == 2)
    pts["classification"] = np.where(hole, 1, pts["classification"])  # 2 x 2 m with no ground return
    g = lidar.grid_points(pts, TR, SHAPE)
    assert np.isfinite(g["ground"][4:6, 14:16]).all()
    empty = lidar.grid_points({k: v[:0] for k, v in pts.items()}, TR, SHAPE)
    assert np.isnan(empty["ground"]).all() and np.isnan(empty["surface"]).all()
    assert (empty["density"] == 0).all()


def test_vertical_feet_are_read_from_the_crs():
    feet = ('COMPD_CS["x", PROJCS["NAD83 / UTM zone 13N", GEOGCS["NAD83"], UNIT["metre",1]], '
            'VERT_CS["NAVD88 height (ftUS)", VERT_DATUM["North American Vertical Datum 1988",2005], '
            'UNIT["US survey foot",0.304800609601219]]]')
    meters = feet.replace('UNIT["US survey foot",0.304800609601219]', 'UNIT["metre",1]')
    assert lidar._vertical_factor(feet) == pytest.approx(0.3048006, rel=1e-6)
    assert lidar._vertical_factor(meters) == 1.0
    assert lidar._vertical_factor(None) == 1.0


# ---------------------------------------------------------------- rasters() end to end with stand-ins

REGION = [-105.30, 40.00, -105.295, 40.004]


@pytest.fixture
def stand_ins(monkeypatch):
    """Two collections over the region (2013 and 2020); every point read is
    the synthetic scene placed at the region's corner, in the grid's CRS."""
    import pandas as pd
    calls = []

    def tiles(region, start=None, end=None):
        return pd.DataFrame([{"id": "A_2013_t1", "collection_label": "CO_A_2013", "datetime": "2013-10-25",
                              "href": "https://example.test/a.copc.laz"},
                             {"id": "B_2020_t1", "collection_label": "CO_B_2020", "datetime": "2020-08-01",
                              "href": "https://example.test/b.copc.laz"}])

    def read(href, bbox, crs, spacing):
        calls.append((href, spacing))
        pts = scene()
        from rasterio.warp import transform_bounds
        w, s, _, _ = transform_bounds("EPSG:4326", crs, *bbox)
        lift = 5.0 if "b.copc" in href else 0.0  # the 2020 trees are taller
        tree = pts["classification"] == 1
        return {**pts, "x": pts["x"] + w, "y": pts["y"] + s, "z": pts["z"] + np.where(tree, lift, 0.0)}

    def elevations(points, units="meters"):
        import pandas as pd
        pts = list(points)
        return pd.DataFrame({"lon": [p[0] for p in pts], "lat": [p[1] for p in pts], "elevation": [100.0] * len(pts)})

    monkeypatch.setattr(lidar, "find", tiles)
    monkeypatch.setattr(lidar, "_read_tile", read)
    monkeypatch.setattr(lidar, "_reference_elevations", elevations)
    return calls


def test_rasters_are_one_cog_per_collection(stand_ins, tmp_path):
    import rasterio
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert list(files) == ["CO_A_2013", "CO_B_2020"]
    assert files.bands == list(lidar.PRODUCTS) and files.units["height_above_ground"] == "m"
    hag = {}
    for label, path in files.items():
        with rasterio.open(path) as d:
            assert d.descriptions == tuple(lidar.PRODUCTS) and d.res == (1.0, 1.0)
            hag[label] = d.read(lidar.PRODUCTS.index("height_above_ground") + 1)
    assert np.nanmax(hag["CO_B_2020"]) == pytest.approx(np.nanmax(hag["CO_A_2013"]) + 5, abs=0.1)
    # points read at a level of detail fit for the cell size
    assert {spacing for _, spacing in stand_ins} == {0.5}  # the rasters read at half a cell, not coarser
    assert set(files.table.columns) >= {"label", "file", "tiles", "points"}


def test_rasters_already_made_are_read_not_remade(stand_ins, tmp_path):
    lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    n = len(stand_ins)
    lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert len(stand_ins) == n


def test_too_large_an_area_says_what_to_do(stand_ins, tmp_path):
    with pytest.raises(ValueError, match="resolution"):
        lidar.rasters([-106, 39, -104, 41], resolution=1.0, out=str(tmp_path), verbose=False)


def test_a_collection_far_from_3deps_ground_is_dropped_and_named(stand_ins, tmp_path, monkeypatch):
    real = lidar._read_tile

    def misplaced(href, bbox, crs, spacing):
        pts = real(href, bbox, crs, spacing)
        if "a.copc" in href:  # data from elsewhere, labeled as here
            pts = {**pts, "z": pts["z"] - 90.0}
        return pts
    monkeypatch.setattr(lidar, "_read_tile", misplaced)
    with pytest.warns(UserWarning, match="CO_A_2013.*3DEP"):
        files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert list(files) == ["CO_B_2020"]


def test_a_collection_with_no_points_here_is_left_out(stand_ins, tmp_path, monkeypatch):
    real = lidar._read_tile

    def elsewhere(href, bbox, crs, spacing):
        pts = real(href, bbox, crs, spacing)
        return {k: v[:0] for k, v in pts.items()} if "a.copc" in href else pts
    monkeypatch.setattr(lidar, "_read_tile", elsewhere)
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert list(files) == ["CO_B_2020"]


def test_the_cache_has_no_doubled_folder(stand_ins, tmp_path):
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert "lidar/lidar" not in next(iter(files.values())).replace(os.sep, "/")


@pytest.mark.skipif(not os.environ.get("LIDAR_LIVE"), reason="set LIDAR_LIVE=1 to read 3DEP lidar")
def test_live_heights_over_boulder(tmp_path):
    import rasterio
    files = lidar.rasters([-105.295, 40.000, -105.290, 40.004], resolution=2.0, out=str(tmp_path), verbose=False)
    assert not any("Alameda" in k for k in files)  # Bay Area data that 3DEP's catalog places here
    with rasterio.open(next(iter(files.values()))) as d:
        hag = d.read(lidar.PRODUCTS.index("height_above_ground") + 1)
        ground = d.read(lidar.PRODUCTS.index("ground") + 1)
    assert 1500 < np.nanmedian(ground) < 2500  # the Boulder foothills, in meters
    assert np.nanmax(hag) > 5  # trees


def test_lidar_rasters_go_on_the_map_like_any_cog(stand_ins, tmp_path):
    from georest.view._document import validate
    from georest.view._map import mapper
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    m = mapper()
    m.addLayer(files["CO_B_2020"], {"bands": "height_above_ground", "min": 0, "max": 20}, "Height above ground")
    m.addTimeLapse(files, {"bands": "height_above_ground", "min": 0, "max": 20}, "Height above ground by collection")
    single, lapse = validate(m.document())["layers"]
    assert single["type"] == "cog" and lapse["type"] == "cog.timelapse"
    assert [f["label"] for f in lapse["source"]["frames"]] == ["CO_A_2013", "CO_B_2020"]


# ---------------------------------------------------------------- points for the map

def _unpack(body):
    """The /cog/lidar response: a JSON header, then lon, lat (float64), z
    and height above ground (float32), intensity (uint16) and class (uint8),
    aligned."""
    import json
    import struct
    n_head = struct.unpack("<I", body[:4])[0]
    head = json.loads(body[4:4 + n_head])
    off = 4 + n_head
    off += (-off) % 8
    n = head["n"]
    out = {}
    for name, dtype in (("lon", "<f8"), ("lat", "<f8"), ("z", "<f4"), ("hag", "<f4"), ("intensity", "<u2"),
                        ("classification", "u1")):
        a = np.frombuffer(body, dtype=dtype, count=n, offset=off)
        out[name] = a
        off += a.nbytes
    return head, out


@pytest.fixture
def point_stand_ins(monkeypatch):
    """One tile; every read returns the scene laid over the asked area in
    degrees (x, y scaled into the bbox), noise included."""
    import pandas as pd
    asked = []

    def tiles(region, start=None, end=None):
        return pd.DataFrame([{"id": "t1", "collection_label": "CO_2013", "datetime": "2013-10-25",
                              "href": "https://example.test/t1.copc.laz"}])

    def read(href, bbox, crs, spacing):
        asked.append(spacing)
        pts = scene()
        w, s, e, n = bbox
        return {**pts, "x": w + pts["x"] / 20 * (e - w), "y": s + pts["y"] / 20 * (n - s)}

    monkeypatch.setattr(lidar, "find", tiles)
    monkeypatch.setattr(lidar, "_read_tile", read)
    lidar._POINT_CACHE.clear()
    return asked


def test_the_points_route_sends_the_views_points_without_noise(point_stand_ins):
    from georest.view import _cogroutes
    src = lidar.LidarPoints(REGION)
    sid = _cogroutes.register_lidar(src)
    w, s, e, n = REGION
    status, body, ctype, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", f"bbox={w},{s},{e},{n}&max=100000")
    assert status == 200 and ctype == "application/octet-stream"
    head, pts = _unpack(body)
    assert head["n"] == len(pts["lon"]) > 0
    assert (pts["lon"] >= w).all() and (pts["lon"] <= e).all() and (pts["lat"] >= s).all() and (pts["lat"] <= n).all()
    assert 7 not in set(pts["classification"]) and pts["z"].max() < 200  # the 500 m noise point is gone
    # the color range is the view's 2nd to 98th percentile, so a stray return cannot stretch it
    assert head["z"] == [pytest.approx(float(np.percentile(pts["z"], 2))),
                         pytest.approx(float(np.percentile(pts["z"], 98)))]


def test_each_point_carries_its_height_above_the_ground(point_stand_ins):
    """The scene's tree tops stand 10 m over flat ground: their height above
    ground is 10 m, the ground's is 0, whatever the ground's elevation."""
    from georest.view import _cogroutes
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    w, s, e, n = REGION
    _, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", f"bbox={w},{s},{e},{n}&max=100000")
    head, pts = _unpack(body)
    tops = pts["z"] > 105
    assert tops.any()
    assert np.allclose(pts["hag"][tops], 10, atol=0.3)
    assert np.allclose(pts["hag"][pts["classification"] == 2], 0, atol=0.3)
    lo, hi = head["height_above_ground"]  # the color range, as for elevation and intensity
    assert lo == pytest.approx(float(np.percentile(pts["hag"], 2)), abs=1e-4) and hi == pytest.approx(10, abs=0.3)


def test_without_ground_returns_height_is_above_the_lowest_points(point_stand_ins, monkeypatch):
    from georest.view import _cogroutes
    real = lidar._read_tile

    def unclassified(href, bbox, crs, spacing):
        pts = real(href, bbox, crs, spacing)
        return {**pts, "classification": np.where(pts["classification"] == 2, 1, pts["classification"])}
    monkeypatch.setattr(lidar, "_read_tile", unclassified)
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    w, s, e, n = REGION
    _, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", f"bbox={w},{s},{e},{n}&max=100000")
    head, pts = _unpack(body)
    assert np.allclose(pts["hag"][pts["z"] > 105], 10, atol=0.3) and head["ground"] == "lowest points"


def test_one_stray_return_does_not_stretch_the_color_range(point_stand_ins, monkeypatch):
    from georest.view import _cogroutes
    real = lidar._read_tile

    def with_a_bird(href, bbox, crs, spacing):
        pts = real(href, bbox, crs, spacing)
        pts["z"] = pts["z"].copy()
        pts["z"][0] = 2500.0  # classed as unclassified, not noise
        pts["classification"] = pts["classification"].copy()
        pts["classification"][0] = 1
        return pts
    monkeypatch.setattr(lidar, "_read_tile", with_a_bird)
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    w, s, e, n = REGION
    _, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", f"bbox={w},{s},{e},{n}&max=100000")
    head, pts = _unpack(body)
    assert pts["z"].max() == 2500.0 and head["z"][1] < 120


def test_a_point_budget_is_kept_and_sets_the_level_of_detail(point_stand_ins):
    from georest.view import _cogroutes
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    w, s, e, n = REGION
    _, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", f"bbox={w},{s},{e},{n}&max=500")
    head, pts = _unpack(body)
    assert head["n"] == 500 and head["thinned"] is True
    # points read about as far apart as the budget allows over the view's area
    area = lidar._area_m2((w, s, e, n))
    assert head["spacing"] == pytest.approx(max(lidar.MIN_SPACING, (area / 500) ** 0.5), rel=0.01)
    # COPC's resolution keeps every level down to it, so the read asks for a coarser one
    assert point_stand_ins[-1] == pytest.approx(head["spacing"] * lidar.POINT_READ_FACTOR, rel=0.01)


def test_a_view_outside_the_area_gets_no_points(point_stand_ins):
    from georest.view import _cogroutes
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    status, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}", "bbox=10,10,10.01,10.01&max=1000")
    assert status == 200 and _unpack(body)[0]["n"] == 0


def test_map_add_lidar_points_is_a_document_layer(point_stand_ins):
    from georest.view._document import validate
    from georest.view._map import mapper
    m = mapper()
    m.addLidarPoints(REGION, {"color": "classification", "pointSize": 3}, "Boulder lidar")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "lidar.points" and layer["name"] == "Boulder lidar"
    assert isinstance(layer["source"]["id"], str) and len(layer["source"]["bounds"]) == 4
    assert layer["viz"]["color"] == "classification" and layer["viz"]["pointSize"] == 3
    assert layer["viz"]["collection"] == "CO_2013"


def test_points_are_read_while_python_is_shutting_down(point_stand_ins, monkeypatch):
    """A script's Map.view() serves from an exit hook, when Python refuses new
    thread pools: the tiles are read one after another instead."""
    import concurrent.futures

    class Refused:
        def __init__(self, *a, **k):
            raise RuntimeError("cannot schedule new futures after interpreter shutdown")
    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", Refused)
    pts, head = lidar.LidarPoints(REGION).read(REGION, 1000)
    assert head["n"] > 0


def test_tile_readers_are_kept_open_and_renewed_when_old(monkeypatch):
    opened = []

    class Reader:
        def __init__(self, url):
            opened.append(url)

    monkeypatch.setattr(lidar, "_open_copc", lambda href: Reader(href))
    monkeypatch.setattr(lidar, "_token_left", lambda href: float("inf"))
    lidar._READERS.clear()
    a = lidar._reader("https://x/a.copc.laz")
    b = lidar._reader("https://x/a.copc.laz")
    assert a[0] is b[0] and len(opened) == 1
    monkeypatch.setattr(lidar, "READER_TTL_S", -1)  # older than a token lasts
    lidar._reader("https://x/a.copc.laz")
    assert len(opened) == 2


def test_a_reader_is_renewed_before_its_signed_link_expires(monkeypatch):
    """Signing tokens are reused until near their expiry, so a reader opened
    late in a token's life must not outlive it (a map left open an hour
    answered 403)."""
    opened = []

    class Reader:
        def __init__(self, url):
            opened.append(url)

    monkeypatch.setattr(lidar, "_open_copc", lambda href: Reader(href))
    lidar._READERS.clear()
    monkeypatch.setattr(lidar, "_token_left", lambda href: 60.0)  # about to expire
    lidar._reader("https://usgslidareuwest.blob.core.windows.net/usgs-3dep-copc/a.copc.laz")
    lidar._reader("https://usgslidareuwest.blob.core.windows.net/usgs-3dep-copc/a.copc.laz")
    assert len(opened) == 2
    monkeypatch.setattr(lidar, "_token_left", lambda href: 3000.0)
    lidar._reader("https://usgslidareuwest.blob.core.windows.net/usgs-3dep-copc/a.copc.laz")
    lidar._reader("https://usgslidareuwest.blob.core.windows.net/usgs-3dep-copc/a.copc.laz")
    assert len(opened) == 3


def test_a_read_refused_for_its_signature_reopens_and_retries(monkeypatch):
    calls = []

    def once(href, bbox, crs, spacing):
        calls.append(href)
        if len(calls) == 1:
            raise OSError("HTTP 403: Server failed to authenticate the request")
        return {"x": np.zeros(1)}
    monkeypatch.setattr(lidar, "_read_tile_once", once)
    lidar._READERS["https://x/a.copc.laz"] = (object(), None, 0.0, 1e18)
    assert len(lidar._read_tile("https://x/a.copc.laz", (0, 0, 1, 1), "EPSG:4326", 1.0)["x"]) == 1
    assert len(calls) == 2 and "https://x/a.copc.laz" not in lidar._READERS  # the stale reader was dropped
    # other errors are not retried
    monkeypatch.setattr(lidar, "_read_tile_once", lambda *a: (_ for _ in ()).throw(ValueError("bad file")))
    with pytest.raises(ValueError):
        lidar._read_tile("https://x/a.copc.laz", (0, 0, 1, 1), "EPSG:4326", 1.0)


# ---------------------------------------------------------------- the surface model, for 3D

def _terrarium(png):
    """A Terrarium PNG's elevations, in meters."""
    import io
    import warnings

    import rasterio
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", rasterio.errors.NotGeoreferencedWarning)
        with rasterio.MemoryFile(io.BytesIO(png).read()) as f, f.open() as d:
            r, g, b = d.read().astype("float64")[:3]
    return r * 256 + g + b / 256 - 32768


def _tile_of(lon, lat, z):
    import math
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def test_the_surface_model_is_served_as_terrain_tiles(point_stand_ins, monkeypatch, tmp_path):
    """The top of everything (tree tops over the ground) as Terrarium tiles a
    3D view can lay imagery on; outside the lidar the tile is buried far
    below any ground, so the real terrain shows there. The surface is made
    once for the whole area (lidar.rasters, cached), then cut into tiles."""
    from rasterio.warp import transform_bounds

    from georest.view import _cogroutes

    def read(href, bbox, crs, spacing):  # the scene laid over the asked area, in the asked CRS
        pts = scene()
        w, s, e, n = transform_bounds("EPSG:4326", crs, *bbox) if crs != "EPSG:4326" else bbox
        return {**pts, "x": w + pts["x"] / 20 * (e - w), "y": s + pts["y"] / 20 * (n - s)}

    def elevations(points, units="meters"):
        import pandas as pd
        pts = list(points)
        return pd.DataFrame({"lon": [p[0] for p in pts], "lat": [p[1] for p in pts], "elevation": [100.0] * len(pts)})
    monkeypatch.setattr(lidar, "_read_tile", read)
    monkeypatch.setattr(lidar, "_reference_elevations", elevations)
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path))
    monkeypatch.setattr(lidar, "SURFACE_RESOLUTION", 12.0)  # the stand-in's points are about 10 m apart
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    w, s, e, n = REGION
    z = 14
    x, y = _tile_of((w + e) / 2, (s + n) / 2, z)
    status, body, ctype, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}/surface/{z}/{x}/{y}.png", "")
    assert status == 200 and ctype == "image/png"
    h = _terrarium(body)
    inside = h > 0
    assert inside.any() and (~inside).any()  # the lidar covers part of this tile
    assert h[inside].min() == pytest.approx(100, abs=0.5) and h[inside].max() == pytest.approx(110, abs=0.5)
    assert h[~inside].max() < -100
    # a tile away from the lidar is all buried
    _, far, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}/surface/{z}/{x + 5}/{y}.png", "")
    assert _terrarium(far).max() < -100
    # the bare-earth model: the ground under the tree, not its top
    status, body, _, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}/ground/{z}/{x}/{y}.png", "")
    assert status == 200
    g = _terrarium(body)
    assert g[g > 0].min() == pytest.approx(100, abs=0.5) and g[g > 0].max() == pytest.approx(100, abs=0.5)


# ---------------------------------------------------------------- Map.addLayer with lidar

def test_add_layer_takes_lidar_points_and_their_colorings(point_stand_ins):
    from georest.view._document import validate
    from georest.view._map import mapper
    m = mapper()
    pts = lidar.LidarPoints(REGION)
    for color in ("elevation", "height_above_ground", "intensity", "classification"):
        m.addLayer(pts, {"color": color}, color)
    layers = validate(m.document())["layers"]
    assert [lyr["type"] for lyr in layers] == ["lidar.points"] * 4
    assert [lyr["viz"]["color"] for lyr in layers] == ["height", "height_above_ground", "intensity", "classification"]
    assert len({lyr["source"]["id"] for lyr in layers}) == 1  # one source, registered once


def test_points_take_their_colors_from_another_layer(point_stand_ins, tmp_path):
    """Draping, two ways: points colored by a layer under them, or the lidar's
    surface model draped with it (3D). The layer is named, or is what
    addLayer returned."""
    from georest.view._document import validate
    from georest.view._map import mapper
    m = mapper()
    pts = lidar.LidarPoints(REGION)
    image = m.addLayer("https://tiles.example.test/{z}/{x}/{y}.png", name="Imagery")
    image = image or next(lyr for lyr in m.document()["layers"] if lyr["name"] == "Imagery")
    m.addLayer(pts, {"color": image}, "Points in its colors")
    m.addLayer(pts, {"color": "Imagery", "show": "surface"}, "Imagery on the lidar surface")
    _, colored, surface = validate(m.document())["layers"]
    assert colored["viz"]["color"] == {"layer": image["id"]}
    assert surface["viz"]["color"] == {"layer": image["id"]} and surface["viz"]["show"] == "surface"


def test_an_unknown_color_names_the_choices(point_stand_ins):
    from georest.view._map import mapper
    m = mapper()
    with pytest.raises(ValueError, match="height_above_ground.*classification.*layer"):
        m.addLayer(lidar.LidarPoints(REGION), {"color": "NAIP"})
    with pytest.raises(ValueError, match="points.*surface"):
        m.addLayer(lidar.LidarPoints(REGION), {"show": "mesh"})


def test_rasters_are_made_while_python_is_shutting_down(stand_ins, tmp_path, monkeypatch):
    """The 3D surface is made by rasters() inside a script's Map.view(),
    served from an exit hook, where Python refuses new thread pools."""
    import concurrent.futures

    class Refused:
        def __init__(self, *a, **k):
            raise RuntimeError("cannot schedule new futures after interpreter shutdown")
    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", Refused)
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    assert len(files) == 2


# ---------------------------------------------------------------- query and chart area

@pytest.fixture
def fixed_scene(point_stand_ins, monkeypatch):
    """The scene laid over REGION once (not over each asked box): a 10 m
    tree at x 25-50%, y 50-75% of the region, ground at 100 m."""
    def read(href, bbox, crs, spacing):
        pts = scene()
        w, s, e, n = REGION
        x, y = w + pts["x"] / 20 * (e - w), s + pts["y"] / 20 * (n - s)
        keep = (x >= bbox[0]) & (x <= bbox[2]) & (y >= bbox[1]) & (y <= bbox[3])
        return {k: (v[keep] if hasattr(v, "__len__") else v) for k, v in {**pts, "x": x, "y": y}.items()}
    monkeypatch.setattr(lidar, "_read_tile", read)
    w, s, e, n = REGION
    return (w + 0.375 * (e - w), s + 0.625 * (n - s))  # the tree's middle


def test_a_column_is_every_point_within_a_radius_with_its_profile(fixed_scene):
    lon, lat = fixed_scene
    q = lidar.LidarPoints(REGION).column(lon, lat, radius=15)
    p = q["points"]
    assert q["n"] == len(p["z"]) > 0 and q["radius_m"] == 15
    assert max(abs(d) for d in p["d"]) <= 15  # the side view's distance, east of the spot, in meters
    tops = [h for h, z in zip(p["hag"], p["z"]) if z > 105]
    assert tops and all(abs(h - 10) < 0.5 for h in tops)
    s = q["summary"]
    assert s["max_height_m"] == pytest.approx(10, abs=0.5)
    assert s["canopy_cover"] == pytest.approx(1.0)  # every first return is a tree top
    assert s["ground_elevation_m"] == pytest.approx(100, abs=0.5)
    assert s["classes"] == {"Unclassified": len(tops), "Ground": q["n"] - len(tops)}
    prof = q["profile"]  # counts by height above ground, per class
    assert len(prof["height_m"]) == len(prof["count"]) and sum(prof["count"]) == q["n"]
    assert set(prof["by_class"]) == {"Unclassified", "Ground"}


def test_query_points_carry_where_they_are_and_their_return_number(fixed_scene):
    """For the side view in 3D (east and north of the spot), colors from
    another layer (lon, lat), and coloring by return number."""
    lon, lat = fixed_scene
    q = lidar.LidarPoints(REGION).column(lon, lat, radius=15)
    p = q["points"]
    n = len(p["z"])
    for k in ("e", "n", "lon", "lat", "return_number"):
        assert len(p[k]) == n, k
    assert p["e"] == p["d"]  # a column's side view looks north: its distance is east
    assert all(e ** 2 + no ** 2 <= 15 ** 2 + 0.1 for e, no in zip(p["e"], p["n"]))
    assert all(abs(x - lon) < 0.001 and abs(y - lat) < 0.001 for x, y in zip(p["lon"], p["lat"]))
    assert set(p["return_number"]) <= {1, 2, 3, 4, 5, 6, 7}
    w, s, e, nn = REGION
    a = lidar.LidarPoints(REGION).within({"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, nn], [w, nn], [w, s]]]})
    assert len(a["points"]["e"]) == len(a["points"]["return_number"]) == len(a["points"]["z"])
    assert min(a["points"]["e"]) >= -0.5 and min(a["points"]["n"]) >= -0.5  # from the area's southwest corner


def test_chart_area_profiles_the_points_inside_a_polygon(fixed_scene):
    w, s, e, n = REGION
    ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]
    q = lidar.LidarPoints(REGION).within({"type": "Polygon", "coordinates": [ring]})
    sm = q["summary"]
    assert sm["max_height_m"] == pytest.approx(10, abs=0.5)
    assert sm["canopy_cover"] == pytest.approx(0.0625, abs=0.01)  # the tree covers a sixteenth of the area
    assert q["area_m2"] == pytest.approx(lidar._area_m2(REGION), rel=0.01)
    # half the region: only the tree's half is inside
    half = [[w, s], [w + (e - w) / 2, s], [w + (e - w) / 2, n], [w, n], [w, s]]
    q2 = lidar.LidarPoints(REGION).within({"type": "Polygon", "coordinates": [half]})
    assert q2["summary"]["canopy_cover"] == pytest.approx(0.125, abs=0.02)


def test_query_and_chart_area_routes(fixed_scene):
    import json

    from georest.view import _cogroutes
    lon, lat = fixed_scene
    sid = _cogroutes.register_lidar(lidar.LidarPoints(REGION))
    status, body, ctype, _ = _cogroutes.handle("GET", f"/cog/lidar/{sid}/column", f"lon={lon}&lat={lat}&radius=15")
    assert status == 200 and ctype.startswith("application/json")
    assert json.loads(body)["summary"]["max_height_m"] == pytest.approx(10, abs=0.5)
    w, s, e, n = REGION
    poly = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    status, body, _, _ = _cogroutes.handle("POST", f"/cog/lidar/{sid}/area", "", json.dumps({"geometry": poly}).encode())
    assert status == 200 and json.loads(body)["summary"]["canopy_cover"] == pytest.approx(0.0625, abs=0.01)


def test_chart_area_takes_an_uploaded_feature_collection(fixed_scene):
    w, s, e, n = REGION
    half = {"type": "Polygon", "coordinates": [[[w, s], [w + (e - w) / 2, s], [w + (e - w) / 2, n], [w, n], [w, s]]]}
    fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": half}]}
    q = lidar.LidarPoints(REGION).within(fc)
    assert q["summary"]["canopy_cover"] == pytest.approx(0.125, abs=0.02)


def test_add_layer_checks_how_layer_colors_are_sampled(point_stand_ins):
    """A layer's colors on the points: "smooth" (a 3x3 1-2-1 kernel, the
    default in the viewer), "bilinear" or "nearest"."""
    from georest.view._map import mapper
    m = mapper()
    pts = lidar.LidarPoints(REGION)
    for how in ("nearest", "bilinear", "smooth"):
        m.addLayer(pts, {"colorSampling": how}, how)
        assert m.document()["layers"][-1]["viz"]["colorSampling"] == how
    with pytest.raises(ValueError, match="colorSampling"):
        m.addLayer(pts, {"colorSampling": "cubic"}, "Q")


def test_chart_area_maps_canopy_heights_by_area(fixed_scene):
    """How much of the area is how tall: each cell's tallest return above
    ground (a canopy height model), as percent of the area by height."""
    w, s, e, n = REGION
    q = lidar.LidarPoints(REGION).within({"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]})
    c = q["canopy"]
    assert c["cell_m"] >= 1 and len(c["height_m"]) == len(c["percent"])
    assert sum(c["percent"]) == pytest.approx(100, abs=0.5)
    tall = sum(p for h, p in zip(c["height_m"], c["percent"]) if h >= 9)
    assert tall == pytest.approx(100 / 16, abs=2.5)  # the tree's sixteenth of the area
    assert "heatmap" not in q


# ---------------------------------------------------------------- tree tops and crowns

def _canopy(tmp_path=None):
    """A 1 m canopy height grid, 80 x 80 m in UTM 13N near Boulder: a 20 m
    cone (crown radius 5 m), an 8 m cone (2.5 m), a flat-topped 15 m crown,
    and a 1 m shrub."""
    from rasterio.transform import from_origin
    yy, xx = np.mgrid[0:80, 0:80] + 0.5
    chm = np.zeros((80, 80), "float32")
    for cx, cy, h, r in ((20.5, 20.5, 20, 5), (55.5, 25.5, 8, 2.5), (40.5, 60.5, 1, 2)):
        chm = np.maximum(chm, h * np.clip(1 - np.hypot(xx - cx, yy - cy) / r, 0, None))
    flat = np.hypot(xx - 62.5, yy - 62.5)
    chm = np.maximum(chm, np.where(flat < 2.5, 15, 15 * np.clip(1 - (flat - 2.5) / 3, 0, None)))
    transform = from_origin(476000, 4430080, 1, 1)
    if tmp_path is None:
        return chm, transform
    import rasterio
    path = tmp_path / "lidar.tif"
    bands = {p: np.zeros_like(chm) for p in lidar.PRODUCTS}
    bands["height_above_ground"] = chm
    with rasterio.open(path, "w", driver="GTiff", width=80, height=80, count=len(lidar.PRODUCTS), dtype="float32",
                       crs="EPSG:32613", transform=transform) as d:
        d.write(np.stack([bands[p] for p in lidar.PRODUCTS]))
        d.descriptions = lidar.PRODUCTS
    return path


def test_tree_tops_are_the_highest_point_in_a_window_that_grows_with_height(tmp_path):
    """Local maxima of the smoothed canopy height in a circle whose radius
    grows with height (a taller tree has a wider crown), one per tree: not
    the shrub under min_height, and once for a flat top."""
    t = lidar.trees(_canopy(tmp_path))
    tops = t.tops.sort_values("height_m", ascending=False).reset_index(drop=True)
    assert len(tops) == 3
    assert list(tops["height_m"].round()) == [20, 15, 8]  # found on a smoothed canopy, measured on the true one
    assert {"lon", "lat", "height_m", "crown_area_m2", "crown_diameter_m"} <= set(tops.columns)
    assert -105.3 < tops["lon"][0] < -105.2 and 40.0 < tops["lat"][0] < 40.1
    # where the tallest is: the 20 m cone's middle, 20 m east and 20 m south of the corner
    import rasterio.warp
    (x,), (y,) = rasterio.warp.transform("EPSG:4326", "EPSG:32613", [tops["lon"][0]], [tops["lat"][0]])
    assert abs(x - 476020.5) <= 1 and abs(y - 4430059.5) <= 1


def test_crowns_are_the_canopy_each_top_drains_and_come_as_geojson(tmp_path):
    t = lidar.trees(_canopy(tmp_path))
    tops = t.tops.sort_values("height_m", ascending=False).reset_index(drop=True)
    # the 20 m cone is above 2 m out to 4.5 m: about 64 m2
    assert 45 < tops["crown_area_m2"][0] < 80
    assert tops["crown_area_m2"][0] > tops["crown_area_m2"][2]
    assert t.crowns["type"] == "FeatureCollection" and len(t.crowns["features"]) == 3
    f = max(t.crowns["features"], key=lambda f: f["properties"]["height_m"])
    assert f["geometry"]["type"] in ("Polygon", "MultiPolygon") and f["properties"]["crown_area_m2"] > 45
    assert t.points["type"] == "FeatureCollection" and t.points["features"][0]["geometry"]["type"] == "Point"


def test_trees_take_a_grid_and_a_window_of_their_own():
    chm, transform = _canopy()
    t = lidar.trees((chm, transform, "EPSG:32613"), min_height=10)
    assert sorted(t.tops["height_m"].round()) == [15, 20]  # the 8 m cone is under 10 m now
    # a window of one's own: 40 m across finds only the tallest in each 40 m
    assert len(lidar.trees((chm, transform, "EPSG:32613"), window=lambda h: 3).tops) == 3
    assert len(lidar.trees((chm, transform, "EPSG:32613"), window=lambda h: 40).tops) < 3
    with pytest.raises(ValueError, match="height_above_ground"):
        lidar.trees("not a file.tif")


def test_points_read_for_one_campaign_are_not_another_campaigns(monkeypatch):
    """The view's point cache is per source: two campaigns over the same box
    (Denver, 2008 and 2013) each get their own points."""
    import pandas as pd
    lidar._POINT_CACHE.clear()

    def read(href, bbox, crs, spacing):
        z = 2008.0 if "2008" in href else 2013.0
        n = 50
        return {"x": np.linspace(bbox[0], bbox[2], n), "y": np.linspace(bbox[1], bbox[3], n), "z": np.full(n, z),
                "classification": np.full(n, 2, "uint8"), "intensity": np.zeros(n, "uint16"),
                "return_number": np.ones(n, "uint8")}
    monkeypatch.setattr(lidar, "_read_tile", read)

    def source(year):
        p = lidar.LidarPoints.__new__(lidar.LidarPoints)
        p.bbox, p.collection = tuple(REGION), f"campaign {year}"
        p.tiles = pd.DataFrame({"href": [f"https://example.test/{year}/tile.copc.laz"]})
        return p
    a, _ = source(2008).read(REGION, 1000)
    b, _ = source(2013).read(REGION, 1000)
    assert set(a["z"]) == {2008.0} and set(b["z"]) == {2013.0}


def test_height_above_ground_follows_a_slope_between_cells():
    """The ground under each point is interpolated between the cells'
    centers (bilinear), not flat across a cell: on a 50% slope a 10 m tree
    measures 10 m wherever it stands in its cell."""
    rng = np.random.default_rng(1)
    lat0 = 40.0
    mx = rng.uniform(0, 60, 6000)
    my = rng.uniform(0, 60, 6000)
    ground_z = 100 + 0.5 * mx
    lon = -105 + mx / (111_320 * np.cos(np.radians(lat0)))
    lat = lat0 + my / 110_540
    tree = rng.uniform(5, 55, (300, 2))
    tlon = -105 + tree[:, 0] / (111_320 * np.cos(np.radians(lat0)))
    tlat = lat0 + tree[:, 1] / 110_540
    tz = 100 + 0.5 * tree[:, 0] + 10
    hag, what = lidar._height_above_ground(np.r_[lon, tlon], np.r_[lat, tlat], np.r_[ground_z, tz],
                                           np.r_[np.full(6000, 2), np.full(300, 5)], 3.0)
    assert what == "ground returns"
    assert np.abs(hag[6000:] - 10).max() < 0.2  # flat 3 m cells were off by up to 0.75 m
    assert np.abs(hag[:6000]).max() < 0.3


def test_a_lidar_layer_can_show_its_bare_earth_model_in_3d(point_stand_ins):
    from georest.view._map import mapper
    m = mapper()
    m.addLayer(lidar.LidarPoints(REGION), {"show": "ground"}, "Bare earth (3D)")
    assert m.document()["layers"][-1]["viz"]["show"] == "ground"


def test_tree_tops_and_crowns_stand_at_their_elevations_when_the_ground_is_known(tmp_path):
    """From lidar.rasters' file (which has the ground): a top's point is at
    the ground plus its height, a crown's outline on the ground, so a 3D view
    draws them where they are."""
    import rasterio
    path = _canopy(tmp_path)
    with rasterio.open(path, "r+") as d:
        d.write(np.full((80, 80), 1650, "float32"), lidar.PRODUCTS.index("ground") + 1)
    t = lidar.trees(path)
    top = max(t.points["features"], key=lambda f: f["properties"]["height_m"])
    assert top["geometry"]["coordinates"][2] == pytest.approx(1650 + 20, abs=0.5)
    crown = max(t.crowns["features"], key=lambda f: f["properties"]["height_m"])
    ring = crown["geometry"]["coordinates"][0]
    assert all(len(c) == 3 and c[2] == pytest.approx(1650, abs=0.5) for c in ring)
    assert t.tops["ground_m"].max() == pytest.approx(1650, abs=0.5)
    # without a ground: plain 2D coordinates
    chm, transform = _canopy()
    assert len(lidar.trees((chm, transform, "EPSG:32613")).points["features"][0]["geometry"]["coordinates"]) == 2


# ---------------------------------------------------------------- home ignition zones

def _wui():
    """A 100 x 100 m canopy in UTM 13N: a 10 x 10 m house in the middle (its
    roof 6 m up, as lidar sees it), a 15 m tree 5 m east of its wall, and a
    second 10 m house 40 m west with a tree on its north wall."""
    import rasterio.warp
    from rasterio.transform import from_origin
    yy, xx = np.mgrid[0:100, 0:100] + 0.5
    chm = np.zeros((100, 100), "float32")
    chm[45:55, 45:55] = 6  # the house's roof
    chm = np.maximum(chm, 15 * np.clip(1 - np.hypot(xx - 62, yy - 50) / 3, 0, None))  # crown edge 5 m out from x=55
    chm[5:15, 5:15] = 6  # the other house, far west and north
    chm = np.maximum(chm, 10 * np.clip(1 - np.hypot(xx - 10, yy - 3) / 2, 0, None))
    transform = from_origin(476000, 4430100, 1, 1)

    def footprint(c0, r0, size):
        xs = [476000 + c0, 476000 + c0 + size]
        ys = [4430100 - r0, 4430100 - r0 - size]
        ring = [(xs[0], ys[0]), (xs[1], ys[0]), (xs[1], ys[1]), (xs[0], ys[1]), (xs[0], ys[0])]
        lon, lat = rasterio.warp.transform("EPSG:32613", "EPSG:4326", [p[0] for p in ring], [p[1] for p in ring])
        return {"type": "Feature", "properties": {"name": f"house {c0}"},
                "geometry": {"type": "Polygon", "coordinates": [list(map(list, zip(lon, lat)))]}}
    homes = {"type": "FeatureCollection", "features": [footprint(45, 45, 10), footprint(5, 5, 10)]}
    return chm, transform, homes


def test_home_ignition_zones_measure_the_canopy_around_each_structure():
    chm, transform, homes = _wui()
    z = lidar.home_ignition_zones((chm, transform, "EPSG:32613"), homes)
    t = z.table
    assert len(t) == 2 and list(t["name"]) == ["house 45", "house 5"]
    middle = t.iloc[0]
    # the tree's crown starts 5 m out: nothing in the first 1.5 m, some of 1.5-9.1 m, less of 9.1-30.5 m
    assert middle["cover_0"] == 0
    assert 0 < middle["cover_1"] < 0.5
    assert 0 < middle["cover_2"] < middle["cover_1"]
    assert middle["nearest_tree_m"] == pytest.approx(5, abs=1.5)
    assert middle["tallest_1"] == pytest.approx(13, abs=2.5)  # the tree's top, as the 1 m cells have it
    # the house's own roof and its neighbor's are not canopy
    far = t.iloc[1]
    assert far["cover_0"] > 0  # its tree touches the wall
    assert far["nearest_tree_m"] < 1.5


def test_home_ignition_zones_come_as_rings_to_map():
    chm, transform, homes = _wui()
    z = lidar.home_ignition_zones((chm, transform, "EPSG:32613"), homes)
    assert z.rings["type"] == "FeatureCollection"
    zones = {f["properties"]["zone"] for f in z.rings["features"]}
    assert zones == {"0-5 ft", "5-30 ft", "30-100 ft"}
    f = next(f for f in z.rings["features"] if f["properties"]["zone"] == "5-30 ft" and f["properties"]["name"] == "house 45")
    assert 0 < f["properties"]["canopy_cover"] < 0.5
    # each structure, with its measures, for coloring the footprints
    assert z.structures["features"][0]["properties"]["nearest_tree_m"] == pytest.approx(5, abs=1.5)


def test_home_ignition_zones_count_ladder_fuels_from_the_points(point_stand_ins, monkeypatch):
    """Ladder fuels: of the returns over 1 m in a zone, the share 1 to 4 m up
    (shrubs and low branches that carry fire into the crowns)."""
    chm, transform, homes = _wui()
    import rasterio.warp

    def points(src, box, spacing):
        # every cell of the middle house's 5-30 ft zone east of it: 3 returns at 2 m, 1 at 12 m
        xs, ys = np.meshgrid(np.arange(476057.5, 476064.5, 1.0), np.arange(4430045.5, 4430054.5, 1.0))
        x = np.repeat(xs.ravel(), 4)
        y = np.repeat(ys.ravel(), 4)
        hag = np.tile([2.0, 2.0, 2.0, 12.0], xs.size)
        lon, lat = rasterio.warp.transform("EPSG:32613", "EPSG:4326", list(x), list(y))
        n = len(hag)
        return {"x": np.array(lon), "y": np.array(lat), "z": 100 + hag, "hag": hag,
                "classification": np.full(n, 1, "uint8"), "intensity": np.zeros(n), "return_number": np.ones(n)}
    monkeypatch.setattr(lidar, "_points_in", points)
    z = lidar.home_ignition_zones((chm, transform, "EPSG:32613"), homes, points=lidar.LidarPoints(REGION))
    assert z.table.iloc[0]["ladder_1"] == pytest.approx(0.75, abs=0.01)
    assert np.isnan(z.table.iloc[1]["ladder_1"])  # no returns over 1 m read there


def test_a_roof_wider_than_its_footprint_is_not_a_tree():
    """Lidar sees eaves past a footprint's walls, and footprints are often
    drawn a little small: those roof cells are not vegetation. A crown whose
    top is on a roof is the roof."""
    chm, transform, homes = _wui()
    chm[43:57, 43:57] = np.maximum(chm[43:57, 43:57], 6)  # the roof 2 m past the walls all around
    z = lidar.home_ignition_zones((chm, transform, "EPSG:32613"), homes)
    middle = z.table.iloc[0]
    assert middle["cover_0"] == 0
    assert middle["nearest_tree_m"] == pytest.approx(5, abs=1.5)


# ---------------------------------------------------------------- memory: tiles gridded as they are read

def test_points_gridded_in_parts_match_points_gridded_at_once():
    pts = scene()
    west = pts["x"] < 9.0
    grid = lidar.PointGrid(TR, SHAPE)
    grid.add({k: v[west] for k, v in pts.items()})
    grid.add({k: v[~west] for k, v in pts.items()})
    assert grid.points == len(pts["x"])
    parts, whole = grid.result(), lidar.grid_points(pts, TR, SHAPE)
    for k in lidar.PRODUCTS:
        np.testing.assert_allclose(parts[k], whole[k], equal_nan=True, err_msg=k)


def test_a_flights_tiles_are_gridded_as_they_are_read_not_all_held_at_once(stand_ins, tmp_path, monkeypatch):
    """A flight of many tiles never has every tile's points in memory: at
    most the tiles being read, and the one being gridded."""
    import gc
    import weakref

    import pandas as pd

    def tiles(region, start=None, end=None):
        return pd.DataFrame([{"id": f"A_{i}", "collection_label": "CO_A_2013", "datetime": "2013-10-25",
                              "href": f"https://example.test/a{i}.copc.laz"} for i in range(12)])

    read = lidar._read_tile
    alive, most = [0], [0]

    def gone():
        alive[0] -= 1

    def tracked(href, bbox, crs, spacing):
        gc.collect()
        pts = {k: np.array(v) for k, v in read(href, bbox, crs, spacing).items()}
        alive[0] += 1
        weakref.finalize(pts["x"], gone)
        most[0] = max(most[0], alive[0])
        return pts

    monkeypatch.setattr(lidar, "find", tiles)
    monkeypatch.setattr(lidar, "_read_tile", tracked)
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), workers=2, verbose=False)
    assert list(files) == ["CO_A_2013"] and files.table["points"].iloc[0] == 12 * len(scene()["x"])
    assert most[0] <= 3, f"{most[0]} tiles' points were held at once"
