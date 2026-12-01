"""StackSource and MosaicSource pass the source contract on local COGs."""
import numpy as np
import pytest

pytest.importorskip("rio_tiler")

from georest.cog import COGSource, write_cog  # noqa: E402
from georest.sources import MosaicSource, StackSource  # noqa: E402

from ..cog.conftest import TRANSFORM  # noqa: E402
from ..cog.test_source import inner_box, lonlat_of  # noqa: E402
from .contract import SourceContract  # noqa: E402


def _cog(tmp_path, name, a, nodata=0):
    return COGSource(write_cog(a, tmp_path / name, TRANSFORM, "EPSG:5070", nodata=nodata))


@pytest.fixture
def halves(tmp_path):
    left = np.zeros((64, 64), "uint8")
    left[:, :32] = 2
    right = np.zeros((64, 64), "uint8")
    right[:, 32:] = 7
    return _cog(tmp_path, "l.tif", left), _cog(tmp_path, "r.tif", right)


class TestStackContract(SourceContract):
    RENDER_VIZ = {"bands": ["a"], "min": 0, "max": 10}

    @pytest.fixture
    def make_source(self, tmp_path):
        a = _cog(tmp_path, "a.tif", np.full((64, 64), 3, "uint8"))
        b = _cog(tmp_path, "b.tif", np.full((64, 64), 5, "uint8"))
        return StackSource({"a": a, "b": b}), inner_box()


class TestMosaicContract(SourceContract):
    RENDER_VIZ = {"min": 0, "max": 10}

    @pytest.fixture
    def make_source(self, halves):
        return MosaicSource(list(halves)), inner_box()


def test_mosaic_fills_from_the_next_source(halves):
    m = MosaicSource(list(halves))
    win = m.read(inner_box())
    vals = set(np.unique(win.data.compressed()).tolist())
    assert vals == {2, 7}
    lon_l, lat_l = lonlat_of(30, 10)
    lon_r, lat_r = lonlat_of(30, 50)
    assert m.sample_points([lon_l, lon_r], [lat_l, lat_r]).iloc[:, 1].tolist() == [2, 7]


def test_mosaic_tiles_fill_too(halves):
    import io

    from PIL import Image

    from georest.sources._viz import plan_for
    m = MosaicSource(list(halves))
    lon, lat = lonlat_of(32, 32)
    import math
    z = 15
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    png = m.tile(z, x, y, plan_for({"min": 0, "max": 10}, m.describe()))
    img = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))
    assert img[..., 3].max() == 255


def test_stack_render_draws_three_assets_as_rgb(tmp_path):
    s = StackSource({k: _cog(tmp_path, f"{k}.tif", np.full((64, 64), v, "uint8"))
                     for k, v in (("red", 200), ("green", 100), ("blue", 50))})
    img = s.render(inner_box(), "EPSG:4326", 8, 8, {"bands": ["red", "green", "blue"], "min": 0, "max": 200})
    assert tuple(img[:3, 4, 4]) == (255, 128, 64)
