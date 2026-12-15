"""COGSource with a signer: the path comes from it, and a read after the
signature's expiry (within five minutes) asks for a fresh one."""
import georest.cog._source as cs
from georest.cog import COGSource

from .conftest import write_landcover
from .test_source import inner_box, lonlat_of


class Signer:
    def __init__(self, path, now, lifetime=3600):
        self.path, self.now, self.lifetime, self.calls = path, now, lifetime, 0

    def __call__(self):
        self.calls += 1
        return self.path, self.now[0] + self.lifetime


def test_reads_before_expiry_keep_the_signature(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cs, "_now", lambda: now[0])
    signer = Signer(write_landcover(tmp_path / "lc.tif"), now)
    src = COGSource("https://example.blob.core.windows.net/lc.tif", signer=signer)
    lon, lat = lonlat_of(30, 30)
    src.sample_points([lon], [lat])
    src.reduce(inner_box(), "mean")
    assert signer.calls == 1


def test_a_read_near_expiry_renews_the_signature(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cs, "_now", lambda: now[0])
    signer = Signer(write_landcover(tmp_path / "lc.tif"), now)
    src = COGSource("https://example.blob.core.windows.net/lc.tif", signer=signer)
    now[0] += 3600 - 299
    lon, lat = lonlat_of(30, 30)
    plan = cs.plan_for({}, src.describe())
    src.tile(14, 0, 0, plan)
    assert signer.calls == 2


def test_a_signer_without_an_expiry_is_asked_once(tmp_path):
    path = write_landcover(tmp_path / "lc.tif")
    calls = []
    src = COGSource("https://example.com/lc.tif", signer=lambda: calls.append(1) or (path, None))
    src.reduce(inner_box(), "mean")
    src.reduce(inner_box(), "mean")
    assert len(calls) == 1
