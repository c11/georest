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
    assert np.allclose(g["canopy_height"][tree], 10, atol=0.05)
    assert np.allclose(g["canopy_height"][0:3, 0:3], 0, atol=0.05)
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
    assert files.bands == list(lidar.PRODUCTS) and files.units["canopy_height"] == "m"
    chm = {}
    for label, path in files.items():
        with rasterio.open(path) as d:
            assert d.descriptions == tuple(lidar.PRODUCTS) and d.res == (1.0, 1.0)
            chm[label] = d.read(lidar.PRODUCTS.index("canopy_height") + 1)
    assert np.nanmax(chm["CO_B_2020"]) == pytest.approx(np.nanmax(chm["CO_A_2013"]) + 5, abs=0.1)
    # points read at a level of detail fit for the cell size
    assert {spacing for _, spacing in stand_ins} == {0.5}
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
def test_live_canopy_over_boulder(tmp_path):
    import rasterio
    files = lidar.rasters([-105.295, 40.000, -105.290, 40.004], resolution=2.0, out=str(tmp_path), verbose=False)
    assert not any("Alameda" in k for k in files)  # Bay Area data that 3DEP's catalog places here
    with rasterio.open(next(iter(files.values()))) as d:
        chm = d.read(lidar.PRODUCTS.index("canopy_height") + 1)
        ground = d.read(lidar.PRODUCTS.index("ground") + 1)
    assert 1500 < np.nanmedian(ground) < 2500  # the Boulder foothills, in meters
    assert np.nanmax(chm) > 5  # trees


def test_lidar_rasters_go_on_the_map_like_any_cog(stand_ins, tmp_path):
    from georest.view._document import validate
    from georest.view._map import mapper
    files = lidar.rasters(REGION, resolution=1.0, out=str(tmp_path), verbose=False)
    m = mapper()
    m.addLayer(files["CO_B_2020"], {"bands": "canopy_height", "min": 0, "max": 20}, "Canopy height")
    m.addTimeLapse(files, {"bands": "canopy_height", "min": 0, "max": 20}, "Canopy height by collection")
    single, lapse = validate(m.document())["layers"]
    assert single["type"] == "cog" and lapse["type"] == "cog.timelapse"
    assert [f["label"] for f in lapse["source"]["frames"]] == ["CO_A_2013", "CO_B_2020"]
