"""georest.storage: one place for where outputs go (a local folder, gs://,
s3:// and S3-compatible stores, Azure, https://), and how GDAL reads them
back in place with the same credentials. Offline: local folders, fsspec's
memory store, and a local S3 stand-in (moto)."""
import json
import os
import pathlib

import pytest

from georest import storage


def _file(tmp_path, name="a.tif", body=b"cog bytes"):
    p = tmp_path / name
    p.write_bytes(body)
    return p


# ---- a local folder

def test_a_local_store_puts_whole_files_under_their_names(tmp_path):
    src = _file(tmp_path)
    st = storage.Store(tmp_path / "out")
    assert not st.exists("x/a.tif")
    st.put(src, "x/a.tif")
    assert st.exists("x/a.tif") and (tmp_path / "out" / "x" / "a.tif").read_bytes() == b"cog bytes"
    assert st.path("x/a.tif") == str(tmp_path / "out" / "x" / "a.tif")
    assert st.gdal_path("x/a.tif") == st.path("x/a.tif")
    assert st.list() == ["x/a.tif"]
    assert not list((tmp_path / "out" / "x").glob("*.part"))


def test_fetch_gives_a_local_copy(tmp_path):
    st = storage.Store("memory://bucket/run1")
    st.put(_file(tmp_path), "a.tif")
    local = st.fetch("a.tif", tmp_path / "copy.tif")
    assert pathlib.Path(local).read_bytes() == b"cog bytes"


# ---- URLs

@pytest.mark.parametrize("url,gdal", [
    ("gs://b/p/a.tif", "/vsigs/b/p/a.tif"),
    ("s3://b/p/a.tif", "/vsis3/b/p/a.tif"),
    ("az://c/p/a.tif", "/vsiaz/c/p/a.tif"),
    ("abfs://c/p/a.tif", "/vsiaz/c/p/a.tif"),
    ("https://h/p/a.tif", "/vsicurl/https://h/p/a.tif"),
])
def test_every_store_url_has_the_path_gdal_reads(url, gdal):
    assert storage.gdal_path(url) == gdal


def test_a_store_joins_its_prefix(tmp_path):
    st = storage.Store("gs://bucket/runs/")
    assert st.path("a/b.tif") == "gs://bucket/runs/a/b.tif"
    assert st.url("a/b.tif") == "https://storage.googleapis.com/bucket/runs/a/b.tif"
    assert st.gdal_path("a/b.tif") == "/vsigs/bucket/runs/a/b.tif"
    s3 = storage.Store("s3://bucket/runs", storage_options={"endpoint_url": "http://127.0.0.1:9000"})
    assert s3.url("a.tif") == "http://127.0.0.1:9000/bucket/runs/a.tif"
    assert storage.Store("s3://bucket").url("a.tif") == "https://bucket.s3.amazonaws.com/a.tif"


def test_an_unknown_scheme_says_what_stores_there_are():
    with pytest.raises(ValueError, match="gs://.*s3://.*az://"):
        storage.Store("ftp://host/dir")


# ---- S3 and S3-compatible stores (a local moto server)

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
    if not fs.exists("georest-test"):
        fs.mkdir("georest-test")
    return {"endpoint_url": s3_endpoint}


def test_an_s3_compatible_store_round_trips(tmp_path, s3):
    st = storage.Store("s3://georest-test/out", storage_options=s3)
    st.put(_file(tmp_path), "a.tif")
    assert st.exists("a.tif") and st.list() == ["a.tif"]
    assert pathlib.Path(st.fetch("a.tif", tmp_path / "b.tif")).read_bytes() == b"cog bytes"


def test_gdal_reads_an_s3_compatible_store_in_place(tmp_path, s3):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    tif = tmp_path / "r.tif"
    with rasterio.open(tif, "w", driver="GTiff", width=4, height=4, count=1, dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(0, 4, 1, 1)) as d:
        d.write(np.arange(16, dtype="uint8").reshape(1, 4, 4))
    st = storage.Store("s3://georest-test/rasters", storage_options=s3)
    st.put(tif, "r.tif")
    env = storage.gdal_env(st.path("r.tif"), storage_options=s3)
    with rasterio.Env(**env):
        with rasterio.open(st.gdal_path("r.tif")) as d:
            assert d.read(1)[3, 3] == 15


def test_upload_and_download_one_file(tmp_path, s3):
    dest = storage.upload(_file(tmp_path), "s3://georest-test/one/a.tif", storage_options=s3)
    assert dest == "s3://georest-test/one/a.tif"
    back = storage.download(dest, tmp_path / "back.tif", storage_options=s3)
    assert pathlib.Path(back).read_bytes() == b"cog bytes"


# ---- credentials GDAL is given

def test_gdal_reads_gcs_with_the_gcloud_login(tmp_path, monkeypatch):
    adc = tmp_path / "adc.json"
    adc.write_text(json.dumps({"type": "authorized_user", "client_id": "cid", "client_secret": "sec",
                               "refresh_token": "tok"}))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    env = storage.gdal_env("gs://b/a.tif")
    assert env["GS_OAUTH2_REFRESH_TOKEN"] == "tok" and env["GS_OAUTH2_CLIENT_ID"] == "cid"
    assert env["GS_OAUTH2_CLIENT_SECRET"] == "sec"
    sa = tmp_path / "sa.json"
    sa.write_text(json.dumps({"type": "service_account", "client_email": "x@y"}))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(sa))
    assert storage.gdal_env("gs://b/a.tif") == {"GOOGLE_APPLICATION_CREDENTIALS": str(sa)}


def test_s3_options_become_gdal_settings():
    env = storage.gdal_env("s3://b/a.tif", storage_options={"endpoint_url": "http://127.0.0.1:9000", "key": "k",
                                                            "secret": "s"})
    assert env["AWS_S3_ENDPOINT"] == "127.0.0.1:9000" and env["AWS_HTTPS"] == "NO"
    assert env["AWS_VIRTUAL_HOSTING"] == "FALSE"
    assert (env["AWS_ACCESS_KEY_ID"], env["AWS_SECRET_ACCESS_KEY"]) == ("k", "s")
    assert storage.gdal_env("s3://b/a.tif", storage_options={"anon": True}) == {"AWS_NO_SIGN_REQUEST": "YES"}


def test_azure_options_become_gdal_settings():
    env = storage.gdal_env("az://c/a.tif", storage_options={"account_name": "acct", "account_key": "key"})
    assert env == {"AZURE_STORAGE_ACCOUNT": "acct", "AZURE_STORAGE_ACCESS_KEY": "key"}


def test_a_failed_write_names_the_store_and_how_to_sign_in(tmp_path, monkeypatch):
    st = storage.Store("memory://bucket/x")

    def refuse(*a, **k):
        raise PermissionError("403 Forbidden")

    monkeypatch.setattr(st.fs, "put_file", refuse)
    with pytest.raises(PermissionError, match=r"memory://bucket/x/a\.tif"):
        st.put(_file(tmp_path), "a.tif")


# ---- the producers take any store

def test_hrrr_and_lidar_use_the_shared_store():
    from georest import lidar
    from georest.weather import hrrr
    assert hrrr.Store is storage.Store
    assert lidar.Store is storage.Store if hasattr(lidar, "Store") else True
    st = hrrr.Store("s3://bucket/hrrr")  # no longer refused
    assert st.path("a.tif") == "s3://bucket/hrrr/a.tif"


# ---- reading back: COGs in a store draw with the store's sign-in

def test_a_cog_in_a_store_reads_with_its_credentials(tmp_path, monkeypatch):
    from georest.cog import _source
    adc = tmp_path / "adc.json"
    adc.write_text(json.dumps({"type": "authorized_user", "client_id": "cid", "client_secret": "sec",
                               "refresh_token": "tok"}))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    seen = {}
    monkeypatch.setattr(_source, "checked_path", lambda src, gdal_env=None: seen.update(gdal_env) or src)
    src = _source.COGSource("gs://bucket/chm.tif")
    assert src.gdal_env["GS_OAUTH2_REFRESH_TOKEN"] == "tok" and seen["GS_OAUTH2_REFRESH_TOKEN"] == "tok"
    # settings given for the file win
    src = _source.COGSource("gs://bucket/chm.tif", gdal_env={"GS_NO_SIGN_REQUEST": "YES"})
    assert src.gdal_env == {"GS_NO_SIGN_REQUEST": "YES"}


def test_azure_paths_are_read_in_place_by_cogs():
    from georest.cog._check import gdal_path as cog_gdal_path
    assert cog_gdal_path("az://c/a.tif") == "/vsiaz/c/a.tif"


def test_a_stores_options_stay_with_its_urls():
    storage.Store("s3://kept-bucket/runs", storage_options={"endpoint_url": "http://127.0.0.1:9999"})
    env = storage.gdal_env("s3://kept-bucket/runs/a/chm.tif")
    assert env["AWS_S3_ENDPOINT"] == "127.0.0.1:9999"
    assert "AWS_S3_ENDPOINT" not in storage.gdal_env("s3://other-bucket/a.tif")


def test_gdal_reads_an_s3_compatible_store_with_keys_given(tmp_path, s3_endpoint):
    """Keys given as storage options reach GDAL through rasterio's AWS
    session (rasterio refuses them as plain GDAL settings)."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    import s3fs
    opts = {"endpoint_url": s3_endpoint, "key": "given", "secret": "given"}
    s3fs.S3FileSystem(key="given", secret="given", client_kwargs={"endpoint_url": s3_endpoint}).mkdir("keyed")
    tif = tmp_path / "k.tif"
    with rasterio.open(tif, "w", driver="GTiff", width=2, height=2, count=1, dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(0, 2, 1, 1)) as d:
        d.write(np.array([[[1, 2], [3, 4]]], dtype="uint8"))
    st = storage.Store("s3://keyed/r", storage_options=opts)
    st.put(tif, "k.tif")
    with storage.open_raster(st.path("k.tif")) as d:
        assert d.read(1)[1, 1] == 4
    from georest.cog import COGSource
    assert COGSource(st.path("k.tif")).describe().bands
