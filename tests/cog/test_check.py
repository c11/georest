"""The COG checks, for a local file and for every remote kind."""
import os
import shutil
import warnings

import numpy as np
import pytest
import rasterio

import georest.cog as gc
from georest.cog import checked_path
from georest.cog._check import GDAL_DEFAULTS

from .conftest import REMOTE_KINDS, write_landcover, write_plain


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


def test_valid_local_cog_is_read_as_is(cog_tif, recwarn):
    assert checked_path(cog_tif) == cog_tif
    assert not recwarn.list


def test_local_plain_tiff_converts_once_and_reuses_the_copy(plain_tif, cache, capsys):
    first = checked_path(plain_tif)
    out = capsys.readouterr().out
    assert first != plain_tif and first.startswith(str(cache))
    assert f"Converted {plain_tif} to a COG at {first}" in out
    assert checked_path(plain_tif) == first
    assert "Converted" not in capsys.readouterr().out


def test_editing_the_local_file_converts_again(plain_tif):
    first = checked_path(plain_tif)
    st = os.stat(plain_tif)
    write_plain(plain_tif, seed=1)
    os.utime(plain_tif, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    assert checked_path(plain_tif) != first


@pytest.mark.filterwarnings("ignore::rasterio.errors.NotGeoreferencedWarning")
def test_no_crs_is_refused_naming_the_file(tmp_path):
    p = str(tmp_path / "nocrs.tif")
    with rasterio.open(p, "w", driver="GTiff", width=8, height=8, count=1, dtype="uint8") as ds:
        ds.write(np.ones((1, 8, 8), "uint8"))
    with pytest.raises(ValueError, match="nocrs.tif.*no coordinate system"):
        checked_path(p)


def test_a_missing_local_file_is_named(tmp_path):
    with pytest.raises(FileNotFoundError, match="nope.tif"):
        checked_path(str(tmp_path / "nope.tif"))


@pytest.mark.parametrize("kind", REMOTE_KINDS)
def test_remote_cog_is_read_without_warning(http_files, kind, recwarn):
    write_landcover(http_files.path("lc.tif"))
    src, env = getattr(http_files, kind)("lc.tif")
    path = checked_path(src, gdal_env=env)
    assert path.startswith("/vsi")
    assert not [w for w in recwarn.list if issubclass(w.category, UserWarning)]


@pytest.mark.parametrize("kind", REMOTE_KINDS)
def test_small_remote_non_cog_warns_and_is_served(http_files, kind):
    write_plain(http_files.path("plain.tif"))
    src, env = getattr(http_files, kind)("plain.tif")
    with pytest.warns(UserWarning, match=r"plain\.tif.*not a COG.*to_cog"):
        path = checked_path(src, gdal_env=env)
    # read as georest reads remote files (no directory listing first)
    with rasterio.Env(**GDAL_DEFAULTS, **env), rasterio.open(path) as ds:
        assert ds.width == 600


@pytest.mark.parametrize("kind", REMOTE_KINDS)
def test_large_remote_non_cog_is_refused_with_the_fix(http_files, kind, monkeypatch):
    write_plain(http_files.path("plain.tif"))
    monkeypatch.setattr(gc, "REMOTE_NON_COG_MAX_BYTES", 1000)
    src, env = getattr(http_files, kind)("plain.tif")
    with pytest.raises(ValueError) as e:
        checked_path(src, gdal_env=env)
    msg = str(e.value)
    assert "plain.tif" in msg and "to_cog" in msg and "1000" in msg.replace(",", "")
    assert str(os.path.getsize(http_files.path("plain.tif"))) in msg.replace(",", "")


@pytest.mark.parametrize("kind", ["https", "vsicurl"])
def test_remote_size_unknown_is_treated_as_over_the_limit(http_files, kind):
    write_plain(http_files.path("plain.tif"))
    http_files.no_length = True
    src, env = getattr(http_files, kind)("plain.tif")
    with pytest.raises(ValueError, match="unknown size"):
        checked_path(src, gdal_env=env)


def test_remote_non_cogs_are_never_downloaded_whole(http_files, monkeypatch):
    write_plain(http_files.path("plain.tif"))
    monkeypatch.setattr(gc, "REMOTE_NON_COG_MAX_BYTES", 1000)
    src, env = http_files.https("plain.tif")
    with pytest.raises(ValueError):
        checked_path(src, gdal_env=env)
    # nothing landed in the cache, and no request asked for the whole file
    assert not [r for r in http_files.requests if r[0] == "GET" and r[2] is None]


def test_to_cog_fixes_a_refused_remote_file(http_files, tmp_path, monkeypatch):
    write_plain(http_files.path("plain.tif"))
    monkeypatch.setattr(gc, "REMOTE_NON_COG_MAX_BYTES", 1000)
    src, env = http_files.https("plain.tif")
    with rasterio.Env(**GDAL_DEFAULTS, **env):
        out = gc.to_cog(src, tmp_path / "fixed.tif")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert checked_path(out) == out
    shutil.rmtree(tmp_path / "cache", ignore_errors=True)
