"""A COG's map tiles: read as rio-tiler's Reader.tile reads them, without its
second check that the tile reaches the file. georest checks that already,
from the file's described extent, without opening it; rio-tiler's check
reprojects the tile's bounds into the file's coordinate system on every tile,
which costs about a tenth of a second for an Albers (NAD83) file."""
import math

import numpy as np
import pytest
from rio_tiler.io import Reader

from georest.cog import TRANSPARENT_PNG, COGSource
from georest.cog._source import _finite, tile_png
from georest.sources._viz import plan_for

from .conftest import write_landcover
from .test_source import lonlat_of


def _tile_of(lon, lat, z):
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def _around(src, z):
    """Every tile over the file at zoom z, and a ring of tiles around it."""
    w, s, e, n = src.describe().bounds_4326
    x0, y0 = _tile_of(w, n, z)
    x1, y1 = _tile_of(e, s, z)
    return [(z, x, y) for x in range(x0 - 1, x1 + 2) for y in range(y0 - 1, y1 + 2)]


@pytest.fixture
def lc(tmp_path):
    return COGSource(write_landcover(tmp_path / "lc.tif", n=512, seed=3))


def test_tiles_are_what_rio_tilers_tile_reads(lc):
    plan = plan_for({}, lc.describe())
    tiles = _around(lc, 12) + _around(lc, 14)
    assert len(tiles) > 20
    for z, x, y in tiles:
        with Reader(lc.path) as r:
            try:
                img = r.tile(x, y, z, tilesize=256, indexes=[1], resampling_method="nearest",
                             reproject_method="nearest")
                ref = tile_png(_finite(img.array), plan)
            except Exception as e:  # noqa: BLE001 - outside the file
                assert type(e).__name__ == "TileOutsideBounds"
                ref = TRANSPARENT_PNG
        assert lc.tile(z, x, y, plan) == ref, (z, x, y)


def test_a_tile_does_not_recheck_that_it_reaches_the_file(lc, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("tile_exists reprojects the tile's bounds on every tile")

    monkeypatch.setattr(Reader, "tile_exists", refuse)
    lon, lat = lonlat_of(256, 256)
    x, y = _tile_of(lon, lat, 14)
    data = lc.tile_array(14, x, y)
    assert data is not None and not np.ma.getmaskarray(data).all()
