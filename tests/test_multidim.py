"""Multidimensional rasters (georest.multidim): Zarr (v2 and v3, read in
place), NetCDF and HDF5, Kerchunk references, and xarray objects, as georest
sources and on the map. Small datasets are made here; S3 is a local moto
server."""
from __future__ import annotations

import json
import os
import warnings

import numpy as np
import pandas as pd
import pytest

xr = pytest.importorskip("xarray")
pytest.importorskip("zarr")
pytest.importorskip("h5netcdf")

from georest import multidim  # noqa: E402
from georest.cog import TRANSPARENT_PNG  # noqa: E402
from georest.sources import Collection  # noqa: E402
from georest.sources._viz import plan_for  # noqa: E402
from georest.view import _cogroutes  # noqa: E402
from georest.view._document import validate  # noqa: E402
from georest.view._inputs import classify  # noqa: E402
from georest.view._map import mapper  # noqa: E402

from .sources.contract import SourceContract  # noqa: E402

# a 100 x 100 grid of 0.01 degree cells, west of Fort Collins
WEST, NORTH, STEP, N = -105.5, 41.0, 0.01, 100
TIMES = ["2024-01-01", "2024-01-02", "2024-01-03"]
VIZ = {"min": 0, "max": 30000}


def value(t, r, c):
    """temp at time step t, row r (from the north), column c."""
    return t * 10000 + r * 100 + c


def lonlat(r, c):
    """The center of cell (r, c)."""
    return WEST + (c + 0.5) * STEP, NORTH - (r + 0.5) * STEP


def dataset(lat_ascending=False, names=("y", "x"), crs=True):
    t, r, c = np.meshgrid(np.arange(3), np.arange(N), np.arange(N), indexing="ij")
    temp = value(t, r, c).astype("float32")
    y = NORTH - (np.arange(N) + 0.5) * STEP
    x = WEST + (np.arange(N) + 0.5) * STEP
    if lat_ascending:
        y, temp = y[::-1], temp[:, ::-1, :]
    yd, xd = names
    ds = xr.Dataset({"temp": (("time", yd, xd), temp), "rh": (("time", yd, xd), temp * 2)},
                    coords={"time": pd.to_datetime(TIMES), yd: y, xd: x})
    if crs:
        # as rioxarray writes it: a grid mapping coordinate
        ds = ds.assign_coords(spatial_ref=xr.DataArray(0, attrs={"crs_wkt": _wkt4326()}))
        for v in ("temp", "rh"):
            ds[v].attrs["grid_mapping"] = "spatial_ref"
    return ds


def _wkt4326():
    from pyproj import CRS
    return CRS.from_epsg(4326).to_wkt()


def write_zarr(path, zarr_format=3, chunks=25, ds=None):
    ds = dataset() if ds is None else ds
    enc = {v: {"chunks": (1, chunks, chunks)} for v in ("temp", "rh")}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ds.to_zarr(str(path), mode="w", zarr_format=zarr_format, consolidated=True, encoding=enc)
    return str(path)


@pytest.fixture
def zarr_v3(tmp_path):
    return write_zarr(tmp_path / "weather.zarr", 3)


@pytest.fixture
def zarr_v2(tmp_path):
    return write_zarr(tmp_path / "weather_v2.zarr", 2)


@pytest.fixture
def netcdf(tmp_path):
    path = str(tmp_path / "weather.nc")
    dataset().to_netcdf(path, engine="h5netcdf")
    return path


def kerchunk_refs(store, out):
    """A Kerchunk reference file for a Zarr v2 store: metadata inline, each
    chunk a byte range of its file (what kerchunk writes for any source)."""
    refs = {}
    for dp, _dn, fn in os.walk(store):
        for f in fn:
            p = os.path.join(dp, f)
            key = os.path.relpath(p, store).replace("\\", "/")
            if key == ".zmetadata":
                continue
            if f.startswith(".z"):
                refs[key] = open(p, encoding="utf-8").read()
            else:
                refs[key] = ["file://" + os.path.abspath(p).replace("\\", "/"), 0, os.path.getsize(p)]
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "refs": refs}, fh)
    return str(out)


@pytest.fixture
def kerchunk(tmp_path, zarr_v2):
    return kerchunk_refs(zarr_v2, tmp_path / "weather.json")


# ---- opening: describe, a Collection from the time dimension ----

@pytest.mark.parametrize("which", ["zarr_v3", "zarr_v2", "netcdf", "kerchunk"])
def test_every_format_describes_its_variables_as_bands_and_times_as_items(which, request):
    col = multidim.open_multidim(request.getfixturevalue(which))
    assert isinstance(col, Collection)
    assert col.labels == TIMES
    info = col.describe()
    assert sorted(info.bands) == ["rh", "temp"]  # a store keeps no order of its variables
    assert info.crs == "EPSG:4326"
    w, s, e, n = info.bounds_4326
    assert (w, s, e, n) == pytest.approx((WEST, NORTH - 1, WEST + 1, NORTH), abs=1e-6)
    assert info.resolution == pytest.approx(STEP)


@pytest.mark.parametrize("which", ["zarr_v3", "zarr_v2", "netcdf", "kerchunk"])
def test_a_point_is_the_array_value(which, request):
    col = multidim.open_multidim(request.getfixturevalue(which))
    lon, lat = lonlat(10, 20)
    df = col.sample_points([lon], [lat])
    assert list(df["label"]) == TIMES
    assert list(df["temp"]) == [value(t, 10, 20) for t in range(3)]
    assert list(df["rh"]) == [2 * value(t, 10, 20) for t in range(3)]
    outside = col._source(TIMES[0]).sample_points([-90.0], [30.0])
    assert np.isnan(outside.loc[0, "temp"])


def test_one_variable_and_one_step(zarr_v3):
    src = multidim.open_multidim(zarr_v3, variable="rh", select={"time": "2024-01-02"})
    assert isinstance(src, multidim.ArraySource)
    assert src.describe().bands == ("rh",)
    lon, lat = lonlat(3, 4)
    assert src.sample_points([lon], [lat]).loc[0, "rh"] == 2 * value(1, 3, 4)


def test_an_unknown_variable_names_the_ones_there(zarr_v3):
    with pytest.raises(KeyError, match="wind") as e:
        multidim.open_multidim(zarr_v3, variable="wind")
    assert "rh" in str(e.value) and "temp" in str(e.value)


def test_ascending_latitude_and_lat_lon_names_without_a_crs(tmp_path):
    path = str(tmp_path / "asc.nc")
    dataset(lat_ascending=True, names=("lat", "lon"), crs=False).to_netcdf(path, engine="h5netcdf")
    col = multidim.open_multidim(path)
    assert col.describe().crs == "EPSG:4326"
    lon, lat = lonlat(10, 20)
    assert col._source(TIMES[2]).sample_points([lon], [lat]).loc[0, "temp"] == value(2, 10, 20)


def test_longitudes_from_0_to_360_are_placed_west_of_greenwich(tmp_path):
    ds = dataset(names=("lat", "lon"), crs=False)
    ds = ds.assign_coords(lon=ds["lon"] + 360)
    path = str(tmp_path / "east.nc")
    ds.to_netcdf(path, engine="h5netcdf")
    col = multidim.open_multidim(path)
    w, _s, e, _n = col.describe().bounds_4326
    assert w == pytest.approx(WEST) and e == pytest.approx(WEST + 1)
    lon, lat = lonlat(5, 6)
    assert col._source(TIMES[0]).sample_points([lon], [lat]).loc[0, "temp"] == value(0, 5, 6)


def test_an_xarray_dataset_and_dataarray_open_in_memory():
    ds = dataset()
    col = multidim.open_multidim(ds)
    assert col.labels == TIMES
    one = multidim.open_multidim(ds["temp"].isel(time=1))
    assert isinstance(one, multidim.ArraySource) and one.describe().bands == ("temp",)
    lon, lat = lonlat(1, 2)
    assert one.sample_points([lon], [lat]).loc[0, "temp"] == value(1, 1, 2)


# ---- tiles, statistics ----

def test_a_tile_draws_inside_and_is_transparent_outside(zarr_v3):
    src = multidim.open_multidim(zarr_v3)._source(TIMES[0])
    plan = plan_for({"bands": ["temp"], **VIZ}, src.describe())
    png = src.tile(10, 212, 387, plan)  # over the grid
    assert png[:4] == b"\x89PNG" and png != TRANSPARENT_PNG
    assert src.tile(10, 0, 0, plan) == TRANSPARENT_PNG
    arr = src.tile_array(10, 212, 387, ["temp"])
    assert arr.count() > 0 and float(arr.max()) <= value(0, N - 1, N - 1)


def test_reduce_over_a_polygon_reads_the_cells_inside(zarr_v3):
    col = multidim.open_multidim(zarr_v3)
    # the 10 x 10 cells in the northwest corner
    box = {"type": "Polygon", "coordinates": [[[WEST, NORTH - 0.1], [WEST + 0.1, NORTH - 0.1], [WEST + 0.1, NORTH],
                                               [WEST, NORTH], [WEST, NORTH - 0.1]]]}
    df = col.reduce(box, "min")
    assert list(df.loc[df["band"] == "temp", "min"]) == [value(t, 0, 0) for t in range(3)]
    mx = col.reduce(box, "max")
    assert list(mx.loc[mx["band"] == "temp", "max"]) == [value(t, 9, 9) for t in range(3)]
    count = col.reduce(box, "count")
    assert set(count["count"]) == {100}
    mean = col.reduce(box, "mean")
    expected = np.mean([value(0, r, c) for r in range(10) for c in range(10)])
    got = mean.loc[(mean["band"] == "temp") & (mean["label"] == TIMES[0]), "mean"].iloc[0]
    assert got == pytest.approx(expected, rel=1e-3)
    assert "note" not in mean.columns  # read at the native cells


# ---- zoomed-out reads: the chunk budget, GeoZarr multiscales ----

def _count_chunk_reads(monkeypatch):
    import zarr.storage
    seen = []
    real = zarr.storage.LocalStore.get

    async def get(self, key, *a, **k):
        if "/c/" in key or key.split("/")[-1][:1].isdigit():
            seen.append(key)
        return await real(self, key, *a, **k)

    monkeypatch.setattr(zarr.storage.LocalStore, "get", get)
    return seen


def test_a_zoomed_out_read_is_capped_by_a_chunk_budget_and_says_so(tmp_path, monkeypatch):
    path = write_zarr(tmp_path / "fine.zarr", 3, chunks=10)  # 10 x 10 chunks per step
    monkeypatch.setattr(multidim, "MAX_READ_CHUNKS", 16)
    src = multidim.open_multidim(path, variable="temp")._source(TIMES[0])
    seen = _count_chunk_reads(monkeypatch)
    df = src.reduce([WEST, NORTH - 1, WEST + 1, NORTH], "mean")
    assert len(set(seen)) <= 16
    assert "note" in df.columns and "coarsely" in df.loc[0, "note"]
    win = src.read([WEST, NORTH - 1, WEST + 1, NORTH])
    assert win.data.shape[1] * win.data.shape[2] <= 16 and win.scale_m > 1000
    # a tile over the whole grid: under the budget too, and the server says so
    seen.clear()
    plan = plan_for({"bands": ["temp"], **VIZ}, src.describe())
    assert src.tile(7, 26, 48, plan)[:4] == b"\x89PNG"
    assert 0 < len(set(seen)) <= 16
    assert "coarsely" in src.tile_note(7, 26, 48)
    assert src.tile_note(14, 3390, 6200) is None  # zoomed in: native cells
    sid = _cogroutes.register(src, {"bands": ["temp"], **VIZ})
    status, body, ctype, headers = _cogroutes.tile(sid, 7, 26, 48)
    assert status == 200 and "coarsely" in headers["X-Georest-Note"]


def test_geozarr_multiscales_draw_zoomed_out_tiles_from_the_coarse_level(tmp_path):
    root = tmp_path / "pyramid.zarr"
    fine = dataset().isel(time=[0])
    coarse = fine.coarsen(y=2, x=2).mean()
    coarse["temp"][:] = -1.0  # marks the coarse level
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        xr.Dataset(attrs={"multiscales": [{"datasets": [{"path": "0"}, {"path": "1"}]}]}).to_zarr(
            str(root), mode="w", zarr_format=3, consolidated=False)
        fine.to_zarr(str(root), group="0", mode="w", zarr_format=3, consolidated=False)
        coarse.to_zarr(str(root), group="1", mode="w", zarr_format=3, consolidated=False)
    src = multidim.open_multidim(str(root), variable="temp")
    assert isinstance(src, multidim.ArraySource)  # one time step: one source
    assert src.describe().resolution == pytest.approx(STEP)
    zoomed_out = src.tile_array(6, 13, 24, ["temp"])  # tile pixels ~0.022 degrees
    assert set(np.unique(zoomed_out.compressed())) == {-1.0}
    zoomed_in = src.tile_array(12, 848, 1549, ["temp"])
    assert float(zoomed_in.min()) >= 0
    lon, lat = lonlat(10, 20)
    assert src.sample_points([lon], [lat]).loc[0, "temp"] == value(0, 10, 20)  # values from the finest


# ---- remote stores (moto S3) ----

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
    if not fs.exists("georest-multidim"):
        fs.mkdir("georest-multidim")
    return {"endpoint_url": s3_endpoint}, fs


def test_a_zarr_store_on_s3_is_read_in_place(s3, zarr_v3):
    opts, fs = s3
    fs.put(zarr_v3, "georest-multidim/weather.zarr", recursive=True)
    col = multidim.open_multidim("s3://georest-multidim/weather.zarr", storage_options=opts)
    assert col.labels == TIMES
    lon, lat = lonlat(40, 50)
    assert list(col.sample_points([lon], [lat])["temp"]) == [value(t, 40, 50) for t in range(3)]


def test_a_small_remote_netcdf_is_read_with_a_warning_and_a_large_one_refused(s3, netcdf, monkeypatch):
    opts, fs = s3
    fs.put(netcdf, "georest-multidim/weather.nc")
    with pytest.warns(UserWarning, match="not laid out"):
        col = multidim.open_multidim("s3://georest-multidim/weather.nc", storage_options=opts)
    lon, lat = lonlat(1, 1)
    assert col._source(TIMES[1]).sample_points([lon], [lat]).loc[0, "temp"] == value(1, 1, 1)
    import georest.cog
    monkeypatch.setattr(georest.cog, "REMOTE_NON_COG_MAX_BYTES", 1000)
    with pytest.raises(ValueError, match="Zarr") as e:
        multidim.open_multidim("s3://georest-multidim/weather.nc", storage_options=opts)
    assert "REMOTE_NON_COG_MAX_BYTES" in str(e.value) and "download" in str(e.value)


# ---- the contract every source keeps ----

class TestArraySourceContract(SourceContract):
    RENDER_VIZ = {"bands": ["temp"], **VIZ}

    @pytest.fixture
    def make_source(self, tmp_path):
        src = multidim.open_multidim(write_zarr(tmp_path / "c.zarr"))._source(TIMES[1])
        return src, [WEST + 0.1, NORTH - 0.3, WEST + 0.3, NORTH - 0.1]


# ---- what addLayer was given ----

def test_classify_knows_multidimensional_data_before_the_cog_prefix_rule(tmp_path, zarr_v3, netcdf, kerchunk):
    assert classify("gs://bucket/era5.zarr") == ("multidim", "gs://bucket/era5.zarr")
    assert classify("s3://bucket/era5.zarr/")[0] == "multidim"
    assert classify("az://container/x.zarr")[0] == "multidim"
    assert classify("https://h.example/data/x.zarr")[0] == "multidim"
    assert classify(zarr_v3)[0] == "multidim"
    assert classify(netcdf)[0] == "multidim"
    assert classify("gs://bucket/air.nc4")[0] == "multidim"
    assert classify("https://h.example/a.h5")[0] == "multidim"
    assert classify(kerchunk)[0] == "multidim"
    assert classify("s3://bucket/refs.kerchunk.json")[0] == "multidim"
    ds = dataset()
    assert classify(ds) == ("multidim", ds)
    assert classify(ds["temp"])[0] == "multidim"
    # the rest is unchanged
    assert classify("gs://bucket/x.tif")[0] == "cog"
    gj = tmp_path / "plots.json"
    gj.write_text(json.dumps({"type": "FeatureCollection", "features": []}), encoding="utf-8")
    assert classify(str(gj))[0] == "vector"


def test_grib2_is_read_through_the_cog_path(tmp_path, monkeypatch):
    import rasterio
    import rasterio.shutil
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    from georest.cog import COGSource
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    path = str(tmp_path / "t.grib2")
    a = np.arange(N * N, dtype="float32").reshape(1, N, N)
    with MemoryFile() as mf:
        with mf.open(driver="GTiff", width=N, height=N, count=1, dtype="float32", crs="EPSG:4326",
                     transform=from_origin(WEST, NORTH, STEP, STEP)) as d:
            d.write(a)
        with mf.open() as d:
            rasterio.shutil.copy(d, path, driver="GRIB")
    assert classify(path) == ("cog", path)
    assert classify("gs://bucket/hrrr.t00z.wrfsfcf00.grib2")[0] == "cog"
    assert classify("https://h.example/gfs.t00z.pgrb2.0p25.f000.grib2")[0] == "cog"
    src = COGSource(path)
    lon, lat = lonlat(10, 20)
    assert src.sample_points([lon], [lat]).iloc[0, 1] == 10 * N + 20


# ---- the map ----

def test_add_layer_of_a_zarr_store_picks_the_variable_and_step(zarr_v3):
    m = mapper()
    m.addLayer(zarr_v3, {"variable": "rh", "time": "2024-01-02", **VIZ}, "Humidity")
    (layer,) = validate(m.document())["layers"]
    assert layer["type"] == "cog" and layer["name"] == "Humidity"
    assert "variable" not in layer["viz"] and "time" not in layer["viz"]
    src = _cogroutes.REGISTRY[layer["source"]["id"]].source
    lon, lat = lonlat(2, 3)
    assert src.sample_points([lon], [lat]).loc[0, "rh"] == 2 * value(1, 2, 3)
    assert layer["source"]["bounds"] == pytest.approx([WEST, NORTH - 1, WEST + 1, NORTH], abs=1e-6)


def test_add_layer_without_a_time_draws_the_first_step(netcdf):
    m = mapper()
    m.addLayer(netcdf, {"bands": ["temp"], **VIZ})
    (layer,) = validate(m.document())["layers"]
    src = _cogroutes.REGISTRY[layer["source"]["id"]].source
    assert set(src.describe().bands) == {"temp", "rh"}  # Query shows every variable
    lon, lat = lonlat(0, 0)
    assert src.sample_points([lon], [lat]).loc[0, "temp"] == value(0, 0, 0)


def test_add_time_lapse_of_a_zarr_store_has_a_frame_per_step(zarr_v3, kerchunk):
    m = mapper()
    m.addTimeLapse(zarr_v3, {"variable": "temp", **VIZ}, "Temperature")
    m.addTimeLapse(kerchunk, {"variable": "temp", "time": slice("2024-01-02", None), **VIZ})
    m.addTimeLapse(dataset(), {"variable": "rh", "time": ["2024-01-01", "2024-01-03"], **VIZ})
    a, b, c = validate(m.document())["layers"]
    assert a["type"] == "cog.timelapse" and a["name"] == "Temperature"
    assert [f["label"] for f in a["source"]["frames"]] == TIMES
    assert [f["label"] for f in b["source"]["frames"]] == TIMES[1:]
    assert [f["label"] for f in c["source"]["frames"]] == [TIMES[0], TIMES[2]]
    frames = a["source"]["frames"]
    status, body, _ct, _h = _cogroutes.point({"ids": [",".join(f["id"] for f in frames)],
                                              "lon": [str(lonlat(5, 5)[0])], "lat": [str(lonlat(5, 5)[1])]})
    got = json.loads(body)
    assert [r["values"]["temp"] for r in got["rows"]] == [value(t, 5, 5) for t in range(3)]


def test_add_layer_of_an_xarray_dataset_and_center_object(zarr_v3):
    m = mapper()
    m.addLayer(dataset(), {"variable": "temp", "time": 2, **VIZ})
    (layer,) = validate(m.document())["layers"]
    src = _cogroutes.REGISTRY[layer["source"]["id"]].source
    lon, lat = lonlat(7, 8)
    assert src.sample_points([lon], [lat]).loc[0, "temp"] == value(2, 7, 8)
    m.centerObject(zarr_v3)
    from georest.view._map import bounds_of
    assert bounds_of(zarr_v3) == pytest.approx([WEST, NORTH - 1, WEST + 1, NORTH], abs=1e-6)


def test_a_time_lapse_of_data_without_a_time_dimension_says_to_use_add_layer():
    with pytest.raises(ValueError, match="addLayer"):
        mapper().addTimeLapse(dataset().isel(time=0), {"variable": "temp", **VIZ})


# ---- catalogs ----

def test_open_asset_opens_zarr_and_netcdf_assets(monkeypatch, zarr_v3, netcdf):
    from georest.cloud import open as cloud_open
    monkeypatch.setattr(cloud_open, "ALLOW_LOCAL_FILES", True)
    assert "zarr" not in cloud_open.LATER
    item = {"type": "Feature", "stac_version": "1.0.0", "id": "w", "collection": "weather",
            "bbox": [-106, 40, -104, 41], "properties": {"datetime": "2024-01-01T00:00:00Z"}, "links": [],
            "assets": {"cube": {"href": zarr_v3, "type": "application/vnd+zarr", "roles": ["data"]},
                       "nc": {"href": netcdf, "type": "application/x-netcdf", "roles": ["data"]}}}
    col = cloud_open.open_asset(item, "cube")
    assert isinstance(col, Collection) and col.labels == TIMES
    nc = cloud_open.open_asset(item, "nc")
    assert isinstance(nc, Collection) and set(nc.describe().bands) == {"temp", "rh"}
    assert isinstance(cloud_open.open_asset(item), Collection)  # the first file georest opens


def test_a_date_slice_keeps_every_step_of_those_days(tmp_path):
    import numpy as np
    import pandas as pd
    import xarray as xr

    from georest.multidim import open_multidim
    times = pd.date_range("2024-06-29T09:00", periods=6, freq="D")
    ds = xr.Dataset({"sst": (("time", "lat", "lon"), np.arange(6 * 4 * 4, dtype="float32").reshape(6, 4, 4))},
                    coords={"time": times, "lat": [40.75, 40.25, 39.75, 39.25], "lon": [-105.75, -105.25, -104.75, -104.25]})
    col = open_multidim(ds, "sst", select={"time": slice("2024-07-01", "2024-07-03")})
    assert col.labels == ["2024-07-01T09:00", "2024-07-02T09:00", "2024-07-03T09:00"]
    two = open_multidim(ds, "sst", select={"time": [0, -1]})
    assert len(two.labels) == 2
    with pytest.raises(KeyError, match="no steps"):
        open_multidim(ds, "sst", select={"time": slice("2030-01-01", "2030-01-02")})


def test_telling_what_a_layer_is_loads_no_raster_readers():
    """classify runs on every addLayer: asking whether something is a data
    cube must not import the COG and xarray readers (an environment without
    them still maps GeoJSON)."""
    import subprocess
    import sys
    code = ("import sys; from georest.view._inputs import classify; "
            "classify({'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Point', 'coordinates': [0, 0]}}); "
            "classify('x.zarr'); "
            "print(sorted(m for m in ('georest.cog', 'xarray', 'rio_tiler', 'georest.multidim._open') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]"
