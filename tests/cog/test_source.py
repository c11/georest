"""COGSource: tiles, render, read, points, statistics and transitions."""
import io

import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.warp import Resampling, calculate_default_transform, reproject
from rasterio.warp import transform as warp_transform

import georest.cog._source as cs
from georest.cog import COGSource, open_cog, point_values, write_cog, zonal_stats
from georest.sources import Collection

from .conftest import CLASSES, TRANSFORM, landcover, write_landcover

# the test grid: 64 x 64 pixels of 30 m from ORIGIN in EPSG:5070


def lonlat_of(row, col, transform=TRANSFORM, crs="EPSG:5070"):
    x, y = transform * (col + 0.5, row + 0.5)
    (lon,), (lat,) = warp_transform(crs, "EPSG:4326", [x], [y])
    return lon, lat


def inner_box(n=64, margin=8):
    """A [w, s, e, n] box in degrees well inside the n x n grid."""
    lon0, lat0 = lonlat_of(n - margin, margin)
    lon1, lat1 = lonlat_of(margin, n - margin)
    return [min(lon0, lon1), min(lat0, lat1), max(lon0, lon1), max(lat0, lat1)]


def to_4326(src, dst, shift=0.0):
    """Reproject a COG to EPSG:4326 (nearest), optionally shifting its grid by
    `shift` pixels, and write it as a COG with the same tags."""
    with rasterio.open(src) as ds:
        t, w, h = calculate_default_transform(ds.crs, "EPSG:4326", ds.width, ds.height, *ds.bounds)
        t = t * rasterio.Affine.translation(shift, shift)
        out = np.zeros((ds.count, h, w), ds.dtypes[0])
        reproject(rasterio.band(ds, 1), out[0], dst_transform=t, dst_crs="EPSG:4326", resampling=Resampling.nearest,
                  src_nodata=ds.nodata, dst_nodata=ds.nodata)
        return write_cog(out, dst, t, "EPSG:4326", band_names=list(ds.descriptions), nodata=ds.nodata,
                         classes=CLASSES)


@pytest.fixture
def lc2019(tmp_path):
    return COGSource(write_landcover(tmp_path / "lc2019.tif", seed=0))


@pytest.fixture
def lc2020(tmp_path):
    return COGSource(write_landcover(tmp_path / "lc2020.tif", seed=1))


@pytest.fixture
def lc2019_4326(tmp_path, lc2019):
    return COGSource(to_4326(lc2019.path, tmp_path / "lc2019_4326.tif"))


@pytest.fixture
def lc2020_shifted(tmp_path, lc2020):
    return COGSource(to_4326(lc2020.path, tmp_path / "lc2020_shifted.tif", shift=0.5))


@pytest.fixture
def ndvi(tmp_path):
    a = np.linspace(-0.2, 0.9, 64 * 64, dtype="float32").reshape(64, 64)
    a[10:20, 10:20] = -9999
    return COGSource(write_cog(a, tmp_path / "ndvi.tif", TRANSFORM, "EPSG:5070", band_names=["ndvi"], nodata=-9999))


@pytest.fixture
def uv(tmp_path):
    u = np.full((64, 64), 10.0, "float32")
    v = np.full((64, 64), -5.0, "float32")
    return COGSource(write_cog(np.stack([u, v]), tmp_path / "uv.tif", TRANSFORM, "EPSG:5070", band_names=["u", "v"]))


def png(data):
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))


def tile_of(lon, lat, z):
    import math
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def test_describe_reads_bands_classes_and_extent(lc2019):
    info = lc2019.describe()
    assert info.bands == ("landcover",) and info.nodata == 0 and info.dtype == "uint8"
    assert info.classes == CLASSES
    assert info.resolution == 30.0 and "5070" in info.crs
    w, s, e, n = info.bounds_4326
    assert -110 < w < e < -95 and 35 < s < n < 45


def test_tile_inside_is_png_and_outside_is_transparent(lc2019):
    lon, lat = lonlat_of(32, 32)
    x, y = tile_of(lon, lat, 14)
    plan = cs.plan_for({}, lc2019.describe())
    img = png(lc2019.tile(14, x, y, plan))
    assert img.shape == (256, 256, 4) and img[..., 3].max() == 255
    far = png(lc2019.tile(14, 0, 0, plan))
    assert far[..., 3].max() == 0


def test_antimeridian_tile_is_transparent_not_an_error(lc2019):
    plan = cs.plan_for({}, lc2019.describe())
    for x in (-1, 2 ** 3, 2 ** 3 - 1):  # wrapped and edge tiles at zoom 3
        assert png(lc2019.tile(3, x, 2, plan))[..., 3].max() == 0
    assert lc2019.tile(3, 7, 2, plan) == cs.TRANSPARENT_PNG


def test_point_on_nodata_is_nan(ndvi):
    lon, lat = lonlat_of(15, 15)
    df = ndvi.sample_points([lon], [lat])
    assert np.isnan(df.loc[0, "ndvi"])
    lon, lat = lonlat_of(40, 40)
    assert np.isfinite(ndvi.sample_points(lon, lat).loc[0, "ndvi"])


def test_point_outside_the_file_is_nan(ndvi):
    df = ndvi.sample_points([0.0], [0.0])
    assert list(df.columns) == ["point", "ndvi"] and np.isnan(df.loc[0, "ndvi"])


def test_histogram_areas_from_native_pixels(lc2019):
    df = lc2019.reduce(inner_box(), "histogram")
    assert set(df["value"]) == {1, 2} and set(df["name"]) == {"Forest", "Water"}
    assert (df["area_m2"] / df["pixels"]).round(6).tolist() == [900.0, 900.0]
    assert df["scale_m"].iloc[0] == pytest.approx(30.0)


def test_statistics_exclude_nodata(ndvi):
    box = [*lonlat_of(25, 5), *lonlat_of(5, 25)]
    box = [min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])]
    df = ndvi.reduce(box, "min")
    assert df.loc[0, "min"] > -1


def test_geographic_cog_areas_match_projected_within_one_percent(lc2019, lc2019_4326):
    box = inner_box()
    a = lc2019.reduce(box, "histogram")["area_m2"].sum()
    b = lc2019_4326.reduce(box, "histogram")["area_m2"].sum()
    assert b == pytest.approx(a, rel=0.01)


def test_large_area_coarsens_and_reports_the_scale(tmp_path, monkeypatch):
    big = COGSource(write_landcover(tmp_path / "big.tif", n=600))
    monkeypatch.setattr(cs, "MAX_READ_PIXELS", 10_000)
    box = [*lonlat_of(590, 10), *lonlat_of(10, 590)]
    box = [min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])]
    win = big.read(box)
    assert win.data.shape[1] * win.data.shape[2] <= 10_000
    assert win.scale_m > 30
    assert big.reduce(box, "histogram")["scale_m"].iloc[0] == pytest.approx(win.scale_m)


def test_classes_come_from_the_file(lc2019):
    assert lc2019.describe().classes["landcover"][1] == ("Forest", "#228b22")


def test_transitions_across_grids_use_the_first_grid(lc2019, lc2020, lc2020_shifted):
    box = inner_box()
    direct = Collection({"2019": lc2019, "2020": lc2020}).transitions(box)
    shifted = Collection({"2019": lc2019, "2020": lc2020_shifted}).transitions(box)
    # read on 2019's 30 m grid: the same number of pixels as the direct pair
    assert shifted["pixels"].sum() == pytest.approx(direct["pixels"].sum(), rel=0.02)
    d = direct.set_index(["from_value", "to_value"])["pixels"]
    s = shifted.set_index(["from_value", "to_value"])["pixels"].reindex(d.index, fill_value=0)
    assert (d - s).abs().sum() / d.sum() < 0.2


def test_point_series_reads_each_frame_on_its_own_grid(lc2019, lc2020, lc2020_shifted):
    lon, lat = lonlat_of(30, 30)
    df = Collection({"2019": lc2019, "2020": lc2020_shifted}).sample_points([lon], [lat])
    expected_2020 = landcover(64, 1)[30, 30]
    assert df["label"].tolist() == ["2019", "2020"]
    assert df["landcover"].tolist() == [landcover(64, 0)[30, 30], expected_2020]


def test_render_returns_rgba_and_clip_masks_outside_the_geometry(ndvi):
    box = inner_box()
    full = ndvi.render(box, "EPSG:4326", 40, 40, {"min": -0.2, "max": 0.9})
    assert full.shape == (4, 40, 40) and full[3].mean() > 200
    w, s, e, n = box
    tri = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [w, n], [w, s]]]}
    clipped = ndvi.render(box, "EPSG:4326", 40, 40, {"min": -0.2, "max": 0.9}, geometry=tri, clip=True)
    assert clipped[3, 0, -1] == 0 and clipped[3, -1, 0] == 255  # top right is outside the triangle


def test_render_outline_draws_the_boundary(ndvi):
    box = inner_box()
    w, s, e, n = box
    inner = [w + (e - w) / 4, s + (n - s) / 4, e - (e - w) / 4, n - (n - s) / 4]
    geom = {"type": "Polygon", "coordinates": [[[inner[0], inner[1]], [inner[2], inner[1]], [inner[2], inner[3]],
                                                [inner[0], inner[3]], [inner[0], inner[1]]]]}
    img = ndvi.render(box, "EPSG:4326", 40, 40, {"min": -0.2, "max": 0.9}, geometry=geom, outline="#ff00ff")
    magenta = (img[0] == 255) & (img[1] == 0) & (img[2] == 255)
    assert magenta.sum() > 40 and not magenta[20, 20]


def test_wind_render_encodes_u_and_v(uv):
    img = uv.render(inner_box(), "EPSG:4326", 8, 8, {"windParticles": True})
    assert img[0, 4, 4] == round((10 + 40) / 80 * 255) and img[1, 4, 4] == round((-5 + 40) / 80 * 255)


def test_zonal_stats_picks_histogram_for_classed_bands(lc2019, ndvi):
    assert "pixels" in zonal_stats(lc2019.path, inner_box()).columns
    assert "mean" in zonal_stats(ndvi.path, inner_box()).columns
    assert "mean" in zonal_stats(lc2019.path, inner_box(), thematic=False).columns


def test_reduce_per_feature_has_label_column(lc2019):
    a, b = inner_box(), inner_box(margin=20)
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"NAME": "big"}, "geometry": {"type": "Polygon", "coordinates": [
            [[a[0], a[1]], [a[2], a[1]], [a[2], a[3]], [a[0], a[3]], [a[0], a[1]]]]}},
        {"type": "Feature", "properties": {"NAME": "small"}, "geometry": {"type": "Polygon", "coordinates": [
            [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]]}}]}
    df = lc2019.reduce(fc, "histogram", label="NAME")
    totals = df.groupby("label")["pixels"].sum()
    assert list(df["label"].unique()) == ["big", "small"] and totals["big"] > totals["small"]


def test_open_cog_and_point_values(lc2019, lc2020):
    col = open_cog([lc2019.path, lc2020.path])
    assert isinstance(col, Collection) and col.labels == ["lc2019", "lc2020"]
    assert open_cog({"a": lc2019.path}).labels == ["a"]
    assert isinstance(open_cog(lc2019.path), COGSource)
    lon, lat = lonlat_of(30, 30)
    df = point_values([lc2019.path, lc2020.path], lon, lat)
    assert df["label"].tolist() == ["lc2019", "lc2020"]


def test_reduce_refuses_earth_engine_options(lc2019):
    with pytest.raises(TypeError, match="tile_scale"):
        lc2019.reduce(inner_box(), "mean", tile_scale=4)


def test_a_tile_far_from_the_file_is_answered_without_opening_it(lc2019, monkeypatch):
    src = lc2019
    src.describe()  # the bounds are known once the file is checked

    def no_reads():
        raise AssertionError("opened the file for a tile it cannot reach")

    monkeypatch.setattr(src, "_reader", no_reads)
    assert src.tile_array(10, 0, 0) is None  # the far northwest of the world


# ---- resampling for display ----

def _center_tile(src, z=18):
    lon, lat = lonlat_of(40, 40)
    x, y = tile_of(lon, lat, z)
    return x, y, z


def test_bilinear_tiles_are_smooth_where_nearest_tiles_are_blocks(ndvi):
    x, y, z = _center_tile(ndvi)
    nearest = ndvi.tile_array(z, x, y, ["ndvi"])
    smooth = ndvi.tile_array(z, x, y, ["ndvi"], resampling="bilinear")
    assert len(np.unique(nearest.compressed())) < 40       # about 5 by 5 cells of 30 m
    assert len(np.unique(smooth.compressed())) > 1000       # interpolated between them
    # bilinear stays within its neighbor cells' values (one row of this gradient apart, at the
    # tile's edge); it fills between cells and never overshoots
    row = 1.1 / (64 * 64 - 1) * 64
    assert smooth.min() >= nearest.min() - row and smooth.max() <= nearest.max() + row


def test_the_viz_resample_reaches_tiles_and_renders(ndvi):
    from georest.sources._viz import plan_for
    x, y, z = _center_tile(ndvi)
    viz = {"min": -0.2, "max": 0.9, "palette": ["000000", "ffffff"]}
    assert ndvi.tile(z, x, y, plan_for(viz, ndvi.describe())) != \
        ndvi.tile(z, x, y, plan_for({**viz, "resample": "bilinear"}, ndvi.describe()))
    box = inner_box()
    near = ndvi.render(box, "EPSG:4326", 400, 400, viz)
    smooth = ndvi.render(box, "EPSG:4326", 400, 400, {**viz, "resample": "bicubic"})
    assert not np.array_equal(near, smooth)


def test_query_reads_the_cell_not_the_smoothed_display(ndvi):
    lon, lat = lonlat_of(40, 40)
    expected = float(np.linspace(-0.2, 0.9, 64 * 64, dtype="float32").reshape(64, 64)[40, 40])
    assert ndvi.sample_points([lon], [lat]).loc[0, "ndvi"] == pytest.approx(expected)


def test_a_zoomed_out_tile_prints_no_warning(cog_tif):
    """Drawing a file at a zoom coarser than its own overviews is what a map
    zoomed out does: rio-tiler's ZoomOutsideNativeRangeWarning is a hint, and
    printed under a notebook cell (a saved map, a report) it reads as an error."""
    import warnings

    src = COGSource(cog_tif)
    with warnings.catch_warnings(record=True) as caught:
        tile = src.tile_array(0, 0, 0)
    assert tile is not None
    assert [w for w in caught if "ZoomOutsideNativeRange" in type(w.message).__name__] == []


def _run_fresh(code):
    """stderr of ``code`` run in a fresh Python, under the default warning
    filters a script or notebook has (pytest swaps the filters per test, and
    georest.cog sets its own when imported)."""
    import os
    import subprocess
    import sys
    import textwrap

    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    env.pop("PYTHONWARNINGS", None)
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True,
                          env=env, timeout=300)
    assert done.returncode == 0, done.stderr
    return done.stderr


def test_a_cog_without_overviews_reads_without_rio_tilers_warning(tmp_path):
    # Planetary Computer's MRMS rainfall COGs are valid COGs with no overviews.
    # georest checks every file itself; rio-tiler's note that it has none
    # printed under every notebook cell that read one. A series is read in
    # threads, where warnings.catch_warnings around the reader does not hold.
    import rasterio
    from rio_cogeo.cogeo import cog_translate
    from rio_cogeo.profiles import cog_profiles

    plain = tmp_path / "plain.tif"
    with rasterio.open(plain, "w", driver="GTiff", width=600, height=600, count=1, dtype="float32",
                       crs="EPSG:5070", transform=TRANSFORM, nodata=-1) as ds:
        ds.write(np.ones((1, 600, 600), "float32"))
    path = tmp_path / "no_overviews.tif"
    cog_translate(str(plain), str(path), cog_profiles.get("deflate"), overview_level=0, quiet=True)
    with rasterio.open(path) as ds:
        assert not ds.overviews(1)
    stderr = _run_fresh(f"""
        from georest.cog import open_cog
        series = open_cog({{str(i): {str(path)!r} for i in range(8)}})
        print(series.reduce({inner_box()!r}, "mean"))
    """)
    assert "Overviews" not in stderr, stderr
