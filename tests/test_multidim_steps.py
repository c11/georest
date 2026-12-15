"""A time series in Zarr whose chunks hold several time steps: a point or a
statistic over the steps reads each chunk once, not once per step, with the
same answers."""
from __future__ import annotations

import json
import warnings

import pandas as pd
import pytest

xr = pytest.importorskip("xarray")
pytest.importorskip("zarr")

from georest import multidim  # noqa: E402
from georest.view import _cogroutes  # noqa: E402

from .test_multidim import (  # noqa: E402, F401 (s3 and s3_endpoint are fixtures)
    NORTH,
    TIMES,
    VIZ,
    WEST,
    _count_chunk_reads,
    dataset,
    lonlat,
    s3,
    s3_endpoint,
    value,
)

BOX = {"type": "Polygon", "coordinates": [[[WEST, NORTH - 0.1], [WEST + 0.1, NORTH - 0.1], [WEST + 0.1, NORTH],
                                           [WEST, NORTH], [WEST, NORTH - 0.1]]]}


@pytest.fixture
def series(tmp_path):
    """Every time step in one chunk (as NOAA's GFS analysis stores 1440 hours
    per chunk), 25 x 25 cells across."""
    enc = {v: {"chunks": (len(TIMES), 25, 25)} for v in ("temp", "rh")}
    path = tmp_path / "series.zarr"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dataset().to_zarr(str(path), mode="w", zarr_format=3, consolidated=True, encoding=enc)
    return str(path)


@pytest.fixture
def frames(series):
    made = []

    def reg(coll):
        ids = [_cogroutes.register(src, {"bands": ["temp"], **VIZ}, label=lb) for lb, src in coll]
        made.extend(ids)
        return ids

    yield reg
    for sid in made:
        _cogroutes.REGISTRY.pop(sid, None)


def _one_at_a_time(coll, fn):
    return pd.concat([fn(src).assign(label=lb) for lb, src in coll], ignore_index=True)


def test_a_point_over_the_steps_reads_each_chunk_once(series, monkeypatch):
    coll = multidim.open_multidim(series)
    lon, lat = lonlat(3, 4)
    expected = _one_at_a_time(coll, lambda s: s.sample_points([lon], [lat]))
    seen = _count_chunk_reads(monkeypatch)
    got = coll.sample_points([lon], [lat])
    assert len(seen) == 2  # one chunk of temp, one of rh, for all three steps
    assert list(got["temp"]) == [value(t, 3, 4) for t in range(3)]
    pd.testing.assert_frame_equal(got, expected[got.columns], check_dtype=False)


def test_a_statistic_over_the_steps_reads_each_chunk_once(series, monkeypatch):
    coll = multidim.open_multidim(series)
    expected = _one_at_a_time(coll, lambda s: s.reduce(BOX, "mean"))
    seen = _count_chunk_reads(monkeypatch)
    got = coll.reduce(BOX, "mean")
    assert len(seen) == 2
    pd.testing.assert_frame_equal(got, expected[got.columns], check_dtype=False)


def test_the_point_route_reads_a_time_lapse_chunk_once(series, frames, monkeypatch):
    ids = frames(multidim.open_multidim(series))
    lon, lat = lonlat(3, 4)
    seen = _count_chunk_reads(monkeypatch)
    status, body, _ct, _h = _cogroutes.handle("GET", "/cog/point", f"ids={','.join(ids)}&lon={lon}&lat={lat}")
    assert status == 200, body
    rows = json.loads(body)["rows"]
    assert [r["id"] for r in rows] == ids
    assert [r["values"]["temp"] for r in rows] == [value(t, 3, 4) for t in range(3)]
    assert len(seen) == 2


def test_the_stats_route_reads_a_time_lapse_chunk_once(series, frames, monkeypatch):
    coll = multidim.open_multidim(series)
    ids = frames(coll)
    expected = [src.reduce(BOX, "mean") for _lb, src in coll]
    seen = _count_chunk_reads(monkeypatch)
    status, body, _ct, _h = _cogroutes.handle("POST", "/cog/stats", "", json.dumps(
        {"ids": ids, "geometry": BOX, "stat": "mean"}).encode())
    assert status == 200, body
    rows = json.loads(body)["rows"]
    assert [r["id"] for r in rows] == ids
    assert [r["mean"] for r in rows] == pytest.approx([float(e.loc[e["band"] == "temp", "mean"].iloc[0])
                                                       for e in expected], rel=0, abs=0)
    assert len(seen) == 2


def test_steps_of_different_stores_are_read_each_from_its_own(series, tmp_path, frames):
    """Frames from two stores in one request are not mixed up."""
    other = multidim.open_multidim(dataset().assign(temp=lambda d: d["temp"] + 1))
    ids = frames(multidim.open_multidim(series)) + frames(other)
    lon, lat = lonlat(0, 0)
    status, body, _ct, _h = _cogroutes.handle("GET", "/cog/point", f"ids={','.join(ids)}&lon={lon}&lat={lat}")
    rows = json.loads(body)["rows"]
    assert [r["values"]["temp"] for r in rows] == [value(t, 0, 0) for t in range(3)] + [
        value(t, 0, 0) + 1 for t in range(3)]


def test_many_steps_are_read_in_groups_under_a_cell_budget(series, monkeypatch):
    """A large area over many steps is read a few steps at a time, so one
    read never holds more than STEPS_READ_CELLS values; same answers."""
    from georest.multidim import _source
    coll = multidim.open_multidim(series)
    expected = _one_at_a_time(coll, lambda s: s.reduce(BOX, "max"))
    monkeypatch.setattr(_source, "STEPS_READ_CELLS", 2 * 10 * 10)  # two variables of 10 x 10 cells: one step
    seen = _count_chunk_reads(monkeypatch)
    got = coll.reduce(BOX, "max")
    assert len(seen) == 6  # each step on its own
    pd.testing.assert_frame_equal(got, expected[got.columns], check_dtype=False)


# ---- a remote store's chunks, fetched once for every frame and tile ----

def _count_remote_reads(monkeypatch):
    import zarr.storage
    seen = []
    real = zarr.storage.FsspecStore.get

    async def get(self, key, prototype=None, byte_range=None):
        if "/c/" in key:
            seen.append((key, repr(byte_range)))  # a shard is read a range at a time
        return await real(self, key, prototype, byte_range)

    monkeypatch.setattr(zarr.storage.FsspecStore, "get", get)
    return seen


@pytest.fixture
def sharded(tmp_path):
    """The series as NOAA's GFS analysis stores it: chunks inside shards,
    each chunk read by byte range."""
    enc = {v: {"chunks": (len(TIMES), 25, 25), "shards": (len(TIMES), 50, 50)} for v in ("temp", "rh")}
    path = tmp_path / "sharded.zarr"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dataset().to_zarr(str(path), mode="w", zarr_format=3, consolidated=True, encoding=enc)
    return str(path)


@pytest.mark.parametrize("layout", ["series", "sharded"])
def test_a_remote_stores_chunks_are_fetched_once_for_a_time_lapses_tiles(s3, layout, request, monkeypatch):  # noqa: F811 (the s3 fixture)
    """Every frame of a time lapse draws from the same chunks (each holds every
    time step): the frames after the first fetch nothing; the tiles match a
    store read without the cache."""
    from georest.multidim import _open
    series = request.getfixturevalue(layout)
    monkeypatch.setattr(_open, "_CHUNKS", _open._ChunkCache())  # empty
    from georest.sources._viz import plan_for
    opts, fs = s3
    fs.put(series, f"georest-multidim/{layout}.zarr", recursive=True)
    url = f"s3://georest-multidim/{layout}.zarr"
    coll = multidim.open_multidim(url, "temp", storage_options=opts)
    plan = plan_for({"bands": ["temp"], **VIZ}, coll.describe())
    seen = _count_remote_reads(monkeypatch)
    z, x, y = 9, 106, 192  # over the middle of the grid
    first = [src.tile(z, x, y, plan) for _lb, src in list(coll)[:1]]
    fetched = len(seen)
    assert fetched > 0
    rest = [src.tile(z, x, y, plan) for _lb, src in list(coll)[1:]]
    assert len(seen) == fetched  # the other frames: from the cache
    monkeypatch.setattr(multidim, "ZARR_CACHE_BYTES", 0)  # no cache: as read before
    plain = multidim.open_multidim(url, "temp", storage_options=opts)
    assert first + rest == [src.tile(z, x, y, plan) for _lb, src in plain]
    assert len(seen) > fetched


@pytest.mark.parametrize("layout", ["series", "sharded"])
def test_frames_drawn_at_once_fetch_each_chunk_once_and_match(s3, layout, request, monkeypatch):  # noqa: F811 (the s3 fixture)
    """Tiles of every frame asked at the same time (as a browser asks): a
    chunk another tile is already fetching is waited for, not fetched again."""
    from concurrent.futures import ThreadPoolExecutor

    from georest.multidim import _open
    from georest.sources._viz import plan_for
    series = request.getfixturevalue(layout)
    opts, fs = s3
    fs.put(series, f"georest-multidim/{layout}2.zarr", recursive=True)
    url = f"s3://georest-multidim/{layout}2.zarr"
    monkeypatch.setattr(_open, "_CHUNKS", _open._ChunkCache())  # empty
    coll = multidim.open_multidim(url, "temp", storage_options=opts)
    plan = plan_for({"bands": ["temp"], **VIZ}, coll.describe())
    tiles = [(9, 106, 192), (9, 105, 192), (9, 106, 191), (9, 105, 191)]
    jobs = [(src, t) for _lb, src in coll for t in tiles]
    seen = _count_remote_reads(monkeypatch)
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda j: j[0].tile(*j[1], plan), jobs))
    assert len(seen) == len(set(seen))
    monkeypatch.setattr(multidim, "ZARR_CACHE_BYTES", 0)
    plain = multidim.open_multidim(url, "temp", storage_options=opts)
    assert got == [src.tile(*t, plan) for _lb, src in plain for t in tiles]


def test_a_local_store_reads_locally_and_a_remote_one_over_the_network(series, s3):  # noqa: F811 (the s3 fixture)
    opts, fs = s3
    fs.put(series, "georest-multidim/series3.zarr", recursive=True)
    local = multidim.open_multidim(series)
    remote = multidim.open_multidim("s3://georest-multidim/series3.zarr", storage_options=opts)
    assert not any(src.reads_remote for _lb, src in local)
    assert all(src.reads_remote for _lb, src in remote)
    assert not multidim.open_multidim(dataset()).select(0)._source(TIMES[0]).reads_remote
