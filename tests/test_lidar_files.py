"""Lidar from any file, not only USGS 3DEP: COPC, LAZ and LAS, local or in
a store, gridded into rasters, drawn as points, and opened from STAC. LAZ
files are written here with laspy; S3 is a local moto server."""
import numpy as np
import pytest

laspy = pytest.importorskip("laspy")

from georest import lidar  # noqa: E402

CRS = 26913  # UTM 13N, Boulder
X0, Y0 = 476000.0, 4428000.0


def _write(path, lift=0.0):
    """A 40 x 40 m plot: ground (class 2) at 1600 m every meter, and a 10 m
    (plus lift) tree (class 1) over its middle 10 x 10 m."""
    from pyproj import CRS as P
    gx, gy = np.meshgrid(np.arange(0.25, 40, 1.0), np.arange(0.25, 40, 1.0))
    tx, ty = np.meshgrid(np.arange(15.5, 25, 1.0), np.arange(15.5, 25, 1.0))
    x = np.concatenate([gx.ravel(), tx.ravel()]) + X0
    y = np.concatenate([gy.ravel(), ty.ravel()]) + Y0
    z = np.concatenate([np.full(gx.size, 1600.0), np.full(tx.size, 1610.0 + lift)])
    cls = np.concatenate([np.full(gx.size, 2), np.full(tx.size, 1)]).astype("uint8")
    header = laspy.LasHeader(point_format=6, version="1.4")
    header.offsets = [X0, Y0, 0]
    header.scales = [0.01, 0.01, 0.01]
    header.add_crs(P.from_epsg(CRS))
    las = laspy.LasData(header)
    las.x, las.y, las.z = x, y, z
    las.classification = cls
    las.intensity = np.full(x.size, 100, "uint16")
    las.return_number = np.ones(x.size, "uint8")
    las.number_of_returns = np.ones(x.size, "uint8")
    las.write(str(path))
    return str(path)


@pytest.fixture
def laz(tmp_path):
    return _write(tmp_path / "plot.laz")


def test_a_files_bounds_are_its_area(laz):
    w, s, e, n = lidar.bounds_of_files([laz])
    assert -105.29 < w < e < -105.27 and 40.0 < s < n < 40.01


def test_rasters_from_a_local_laz(laz, tmp_path):
    files = lidar.rasters(files=[laz], resolution=2, out=str(tmp_path / "out"), verbose=False)
    (label,) = files
    assert label == "plot"
    import rasterio
    with rasterio.open(files[label]) as d:
        bands = dict(zip(d.descriptions, d.read()))
    hag = bands["height_above_ground"]
    assert np.nanmax(hag) == pytest.approx(10, abs=0.1)
    assert np.nanmin(bands["ground"]) == pytest.approx(1600, abs=0.1)


def test_two_files_are_two_collections_to_compare(tmp_path):
    a = _write(tmp_path / "plot_2015.laz")
    b = _write(tmp_path / "plot_2023.laz", lift=3)
    files = lidar.rasters(files={"2015": [a], "2023": [b]}, resolution=2, out=str(tmp_path / "out"), verbose=False)
    assert list(files) == ["2015", "2023"]
    import rasterio
    tops = []
    for f in files.values():
        with rasterio.open(f) as d:
            tops.append(np.nanmax(d.read(d.descriptions.index("height_above_ground") + 1)))
    assert tops[1] - tops[0] == pytest.approx(3, abs=0.1)


def test_points_from_a_file_for_the_map(laz):
    pts = lidar.LidarPoints(files=[laz])
    out, head = pts.read(pts.bbox)
    assert head["n"] == out["lon"].size > 1000
    assert out["hag"].max() == pytest.approx(10, abs=0.5)


def test_a_las_file_on_the_map_is_a_points_layer(laz):
    from georest.view import mapper
    m = mapper()
    m.addLayer(laz)
    layer = m._doc["layers"][-1]
    assert layer["type"] == "lidar.points" and layer["name"] == "plot"


def test_lidar_files_are_classified_as_lidar():
    from georest.view._inputs import classify
    for s in ("x.laz", "x.las", "s3://b/t.copc.laz", "https://h/t.copc.laz"):
        assert classify(s)[0] == "lidar", s


# ---- in a store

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
    if not fs.exists("georest-lidar"):
        fs.mkdir("georest-lidar")
    return {"endpoint_url": s3_endpoint}


def test_rasters_from_a_laz_in_a_store_written_to_a_store(laz, s3, tmp_path):
    from georest import storage
    src = storage.upload(laz, "s3://georest-lidar/in/plot.laz", storage_options=s3)
    files = lidar.rasters(files=[src], resolution=2, out="s3://georest-lidar/out", storage_options=s3,
                          verbose=False)
    (path,) = files.values()
    assert path.startswith("s3://georest-lidar/out/")
    assert storage.Store("s3://georest-lidar/out", storage_options=s3).exists(path.split("/out/", 1)[1])


def test_a_copc_asset_from_stac_opens_as_points(laz, monkeypatch):
    import pandas as pd

    from georest.cloud import open as cloud_open
    item = {"type": "Feature", "id": "t1", "collection": "lidar", "assets": {
        "data": {"href": "https://example.test/t1.copc.laz", "type": "application/vnd.laszip+copc"}}}
    monkeypatch.setattr(cloud_open, "ALLOW_LOCAL_FILES", True)
    monkeypatch.setattr(lidar, "bounds_of_files", lambda files, storage_options=None: (-105.29, 40.0, -105.28, 40.01))
    pts = cloud_open.open_asset(item, "data")
    assert isinstance(pts, lidar.LidarPoints) and list(pts.tiles["href"]) == ["https://example.test/t1.copc.laz"]


def test_trees_from_a_raster_in_a_store(laz, s3):
    files = lidar.rasters(files=[laz], resolution=1, out="s3://georest-lidar/trees", storage_options=s3,
                          verbose=False)
    # the store's endpoint stays with its URL: trees reads the raster with it
    t = lidar.trees(files)
    assert len(t.tops) == 1 and t.tops["height_m"].iloc[0] == pytest.approx(10, abs=0.5)


def test_a_files_header_is_read_over_https(laz, monkeypatch):
    """laspy opens only local files and streams: a URL's header is read
    through a range-reading stream."""
    import fsspec
    from georest import storage
    data = open(laz, "rb").read()
    memory = fsspec.filesystem("memory")
    memory.pipe("/web/plot.laz", data)
    monkeypatch.setattr(storage, "filesystem", lambda url, storage_options=None: memory)
    real = lidar._open_stream
    monkeypatch.setattr(lidar, "_open_stream", lambda href: memory.open("/web/plot.laz", "rb")
                        if href.startswith("https://") else real(href))
    w, s, e, n = lidar.bounds_of_files(["https://example.test/plot.laz"])
    assert -105.29 < w < e < -105.27


def test_a_laz_with_no_copc_index_is_streamed_never_read_whole(laz, monkeypatch, tmp_path):
    """A plain LAZ is read in chunks and only the area asked for is kept:
    a flight of large tiles must not sit in memory."""
    def whole(*a, **k):
        raise AssertionError("read the whole file into memory")

    monkeypatch.setattr(laspy, "read", whole)
    monkeypatch.setattr(lidar, "WHOLE_FILE_CHUNK", 100)
    monkeypatch.setattr(lidar, "_READERS", {})
    reader = lidar._open_copc(laz)
    pts = reader.query(laspy.Bounds(mins=np.array([X0, Y0]), maxs=np.array([X0 + 10, Y0 + 10])))
    assert len(pts) == 100 and np.all(pts.x <= X0 + 10) and set(np.unique(pts.classification)) == {2}
    files = lidar.rasters(files=[laz], resolution=2, out=str(tmp_path / "out"), verbose=False)
    import rasterio
    with rasterio.open(files["plot"]) as d:
        assert np.nanmax(d.read(d.descriptions.index("height_above_ground") + 1)) == pytest.approx(10, abs=0.1)
