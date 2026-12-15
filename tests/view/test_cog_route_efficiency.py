"""How the COG routes read: a time lapse's frames at once, at the chart's
pixel size, and each Sankey period once."""
import json
import threading

import numpy as np
import pytest

from georest.sources import Collection
from georest.view import _cogroutes as cr

from ..sources.fakes import FakeSource

BOX = {"type": "Polygon", "coordinates": [[[-105.0, 40.0], [-104.99, 40.0], [-104.99, 40.01], [-105.0, 40.01],
                                           [-105.0, 40.0]]]}
CLASSES = {"b1": {1: ("Water", "#0000ff"), 2: ("Trees", "#00ff00")}}


class Gated(FakeSource):
    """A frame whose reads wait until every frame of the request is reading:
    read one after another, the first waits alone and times out."""

    def __init__(self, values, gate, **kw):
        super().__init__(values, **kw)
        self.gate = gate

    def read(self, geometry, **kw):
        self.gate.wait()
        return super().read(geometry, **kw)

    def sample_points(self, lon, lat):
        self.gate.wait()
        return super().sample_points(lon, lat)


class Broken(FakeSource):
    def read(self, geometry, **kw):
        raise ValueError("frame 2 is broken")

    def sample_points(self, lon, lat):
        raise ValueError("frame 2 is broken")


@pytest.fixture
def ids():
    made = []

    def reg(sources):
        for i, s in enumerate(sources):
            made.append(cr.register(s, {}, label=str(2019 + i)))
        return made[-len(sources):]

    yield reg
    for sid in made:
        cr.REGISTRY.pop(sid, None)


def _frames(n, gate=None):
    vals = [np.full((2, 2), float(i + 1)) for i in range(n)]
    if gate is None:
        return [FakeSource(v, classes=CLASSES) for v in vals]
    return [Gated(v, gate, classes=CLASSES) for v in vals]


def _answer(res):
    status, body, _ct, _h = res
    assert status == 200, body
    return json.loads(body)


def test_point_reads_the_frames_at_once_in_order(ids):
    gate = threading.Barrier(4, timeout=10)
    sids = ids(_frames(4, gate))
    out = _answer(cr.handle("GET", "/cog/point", f"ids={','.join(sids)}&lon=-105&lat=40"))
    assert [r["id"] for r in out["rows"]] == sids
    assert [r["values"]["b1"] for r in out["rows"]] == [1, 2, 3, 4]


def test_stats_reads_the_frames_at_once_in_order(ids):
    gate = threading.Barrier(4, timeout=10)
    sids = ids(_frames(4, gate))
    body = json.dumps({"ids": sids, "geometry": BOX, "stat": "histogram"}).encode()
    out = _answer(cr.handle("POST", "/cog/stats", "", body))
    assert [r["id"] for r in out["rows"]] == sids
    assert [r["value"] for r in out["rows"]] == [1, 2, 3, 4]


class Named(FakeSource):
    """Records the thread each read runs on."""

    def __init__(self, values, seen, **kw):
        super().__init__(values, **kw)
        self.seen = seen

    def sample_points(self, lon, lat):
        self.seen.append(threading.current_thread().name)
        return super().sample_points(lon, lat)


def test_frames_are_read_on_threads_kept_between_requests(ids):
    """A thread's first read sets up its coordinate transforms (tens of ms
    each): threads kept from one request to the next pay that once."""
    seen = []
    sids = ids([Named(np.full((2, 2), float(i)), seen, classes=CLASSES) for i in range(4)])
    for _ in range(2):
        _answer(cr.handle("GET", "/cog/point", f"ids={','.join(sids)}&lon=-105&lat=40"))
    assert len(seen) == 8 and all(n.startswith("georest-frames") for n in seen)


@pytest.mark.parametrize("route", ["point", "stats"])
def test_a_frame_that_fails_still_fails_the_request(ids, route):
    sids = ids([FakeSource(np.ones((2, 2)), classes=CLASSES), Broken(np.ones((2, 2)), classes=CLASSES),
                FakeSource(np.ones((2, 2)), classes=CLASSES)])
    if route == "point":
        res = cr.handle("GET", "/cog/point", f"ids={','.join(sids)}&lon=-105&lat=40")
    else:
        res = cr.handle("POST", "/cog/stats", "", json.dumps({"ids": sids, "geometry": BOX}).encode())
    assert res[0] == 400 and b"frame 2 is broken" in res[1]


def test_stats_and_transitions_read_at_the_charts_pixel_size(ids):
    frames = _frames(3)
    sids = ids(frames)
    _answer(cr.handle("POST", "/cog/stats", "", json.dumps(
        {"ids": sids, "geometry": BOX, "stat": "histogram", "scale": 120.5}).encode()))
    assert [f.reads[-1]["scale"] for f in frames] == [120.5] * 3
    _answer(cr.handle("POST", "/cog/transitions", "", json.dumps(
        {"ids": sids, "geometry": BOX, "scale": 240}).encode()))
    # the first period is read at that scale, the others on its grid
    assert frames[0].reads[-1]["scale"] == 240


def test_no_scale_reads_native_pixels(ids):
    frames = _frames(2)
    sids = ids(frames)
    _answer(cr.handle("POST", "/cog/stats", "", json.dumps({"ids": sids, "geometry": BOX}).encode()))
    assert [f.reads[-1]["scale"] for f in frames] == [None, None]


@pytest.mark.parametrize("scale", ["coarse", -5, 0])
def test_a_bad_scale_is_refused(ids, scale):
    sids = ids(_frames(2))
    res = cr.handle("POST", "/cog/stats", "", json.dumps({"ids": sids, "geometry": BOX, "scale": scale}).encode())
    assert res[0] == 400 and b"scale" in res[1]


class Exact(FakeSource):
    grid_reads_match = True  # one grid, whatever is asked


def test_transitions_read_each_period_once():
    frames = [Exact(np.array([[1.0, 2.0], [2.0, 1.0]]) if i % 2 else np.ones((2, 2)), classes=CLASSES)
              for i in range(5)]
    df = Collection([(str(2019 + i), f) for i, f in enumerate(frames)]).transitions(BOX)
    assert [len(f.reads) for f in frames] == [1, 1, 1, 1, 1]
    assert list(dict.fromkeys(zip(df["from_label"], df["to_label"]))) == [
        ("2019", "2020"), ("2020", "2021"), ("2021", "2022"), ("2022", "2023")]


def _pairwise(coll, box, scale=None):
    """Transitions as read before: each pair's first on its grid, the
    second on that grid, every period of the middle read twice."""
    import pandas as pd

    from georest.sources import geometry_of
    from georest.sources._base import TRANSITION_COLUMNS
    geom = geometry_of(box)
    out = []
    for (la, sa), (lb, sb) in zip(list(coll), list(coll)[1:]):
        w1 = sa.read(geom, scale=scale)
        w2 = sb.read(geom, crs=w1.crs, bounds=w1.bounds, shape=tuple(w1.data.shape[1:]))
        keep = ~np.ma.getmaskarray(w1.data[0]) & ~np.ma.getmaskarray(w2.data[0])
        pairs = np.stack([np.asarray(w1.data[0].data)[keep], np.asarray(w2.data[0].data)[keep]], axis=1)
        areas = np.broadcast_to(w1.pixel_area_m2, w1.data.shape[1:])[keep]
        uniq, inv = np.unique(pairs.astype(float), axis=0, return_inverse=True)
        inv = np.asarray(inv).ravel()
        for (f, t), n, a in zip(uniq, np.bincount(inv), np.bincount(inv, weights=areas)):
            out.append({"from_label": la, "to_label": lb, "from_value": int(f), "to_value": int(t),
                        "pixels": int(n), "area_m2": float(a), "scale_m": float(w1.scale_m)})
    return pd.DataFrame(out, columns=TRANSITION_COLUMNS)


@pytest.mark.parametrize("scale", [None, 75.0])
def test_cog_transitions_match_reading_each_pair_on_its_own(tmp_path, scale):
    pytest.importorskip("rio_tiler")
    import pandas as pd

    from georest.cog import COGSource

    from ..cog.conftest import write_landcover
    from ..cog.test_source import inner_box
    coll = Collection([(str(2019 + i), COGSource(write_landcover(tmp_path / f"lc{i}.tif", seed=i)))
                       for i in range(4)])
    box = inner_box()
    got = coll.transitions(box, scale=scale)
    pd.testing.assert_frame_equal(got, _pairwise(coll, box, scale), check_dtype=False)


class OwnGrid(Exact):
    """A frame on its own grid (shifted by ``shift``); asked for another grid,
    it gives values 10 higher, so which read a pair used shows."""

    def __init__(self, values, shift, **kw):
        super().__init__(values, **kw)
        self.shift = shift

    def read(self, geometry, *, crs=None, bounds=None, shape=None, scale=None):
        w = super().read(geometry, crs=crs, bounds=bounds, shape=shape, scale=scale)
        if bounds is None:
            w.bounds = tuple(v + self.shift for v in w.bounds)
            return w
        w.bounds = tuple(bounds)
        w.data = w.data + 10
        return w


def test_transitions_read_a_period_on_the_pairs_grid_when_its_own_differs():
    frames = [OwnGrid(np.full((2, 2), 1.0), 0.0), OwnGrid(np.full((2, 2), 2.0), 30.0),
              OwnGrid(np.full((2, 2), 3.0), 30.0)]
    df = Collection([(str(2019 + i), f) for i, f in enumerate(frames)]).transitions(BOX)
    # 2020 is on its own grid, not 2019's: read again on 2019's; 2021, the last, is read once, on 2020's
    assert [len(f.reads) for f in frames] == [1, 2, 1]
    assert list(zip(df["from_value"], df["to_value"])) == [(1, 12), (2, 13)]


def test_registering_a_layer_starts_the_frame_threads_ahead_of_the_first_click(ids, monkeypatch):
    """A thread's first GDAL open costs 30 to 50 ms; the frame threads make
    theirs while the map loads, not on the first Query or chart."""
    monkeypatch.setattr(cr, "_POOL", None)  # as in a new process
    monkeypatch.setattr(cr, "_warmed", threading.Event())
    ids(_frames(1))
    assert cr._POOL is not None
    assert cr._warmed.wait(10)  # every thread started and warmed, no request made
    cr._POOL.shutdown(wait=False)


class Local(Named):
    reads_remote = False


def test_local_frames_are_read_on_the_requests_own_thread(ids):
    """Local files read in microseconds: handing them to other threads costs
    more than it saves (the threads contend for Python's lock)."""
    seen = []
    sids = ids([Local(np.full((2, 2), float(i)), seen, classes=CLASSES) for i in range(4)])
    _answer(cr.handle("GET", "/cog/point", f"ids={','.join(sids)}&lon=-105&lat=40"))
    assert seen == [threading.current_thread().name] * 4


def test_which_sources_read_over_the_network(tmp_path):
    pytest.importorskip("rio_tiler")
    from georest.cog import COGSource
    from georest.sources import MosaicSource, StackSource

    from ..cog.conftest import write_landcover
    local = COGSource(write_landcover(tmp_path / "a.tif"))
    remote = COGSource.__new__(COGSource)
    remote.src = remote.path = "/vsicurl/https://example.com/a.tif"
    assert not local.reads_remote and remote.reads_remote
    assert not MosaicSource([local, local]).reads_remote and MosaicSource([local, remote]).reads_remote
    assert not StackSource({"a": local}).reads_remote and StackSource({"a": local, "b": remote}).reads_remote
    assert FakeSource(np.ones((2, 2))).reads_remote  # a service: remote unless it says otherwise
