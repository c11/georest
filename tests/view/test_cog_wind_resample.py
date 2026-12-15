"""A COG wind layer's ``resample`` is applied on the server, to the native
cells, in the u/v tiles that both the particles and the speed colors read;
and its tiles go as fine as the file's cells."""
import io
import math

import numpy as np
import pytest

pytest.importorskip("rio_tiler")

from rasterio.transform import from_origin  # noqa: E402

from georest.cog import write_cog  # noqa: E402
from georest.view import _cogroutes  # noqa: E402
from georest.view._document import validate  # noqa: E402
from georest.view._map import mapper  # noqa: E402

from ..cog.conftest import TRANSFORM  # noqa: E402


@pytest.fixture
def coarse_gradient(tmp_path):
    """u rising west to east across 8 cells of 1 km, v zero: a field whose
    cells show as blocks under nearest and blend under bilinear."""
    u = np.tile(np.linspace(0, 35, 8, dtype="float32"), (8, 1))
    a = np.stack([u, np.zeros_like(u)])
    return write_cog(a, tmp_path / "uv_coarse.tif", from_origin(-1_000_000, 1_900_000, 1000, 1000), "EPSG:5070",
                     band_names=["u", "v"])


@pytest.fixture
def uv(tmp_path):
    a = np.stack([np.full((64, 64), 10.0, "float32"), np.zeros((64, 64), "float32")])
    return write_cog(a, tmp_path / "uv.tif", TRANSFORM, "EPSG:5070", band_names=["u", "v"])


def _wind(path, viz=None):
    m = mapper()
    m.addWindLayer(path, viz or {})
    (layer,) = validate(m.document())["layers"]
    return layer


@pytest.mark.parametrize("given, gdal", [(None, "bilinear"), ("nearest", "nearest"), ("near", "nearest"), ("bilinear", "bilinear"),
                                         ("bicubic", "cubic"), ("cubic", "cubic")])
def test_resample_reaches_the_wind_tiles(uv, given, gdal):
    layer = _wind(uv, {} if given is None else {"resample": given})
    assert _cogroutes.REGISTRY[layer["source"]["id"]].plan.resampling == gdal
    assert layer["viz"]["windResample"] == gdal


def test_a_bad_resample_on_wind_is_refused(uv):
    with pytest.raises(ValueError, match="resample"):
        _wind(uv, {"resample": "lanczos"})


def _u_channel(sid, z, x, y):
    import rasterio
    _status, png, _type, _headers = _cogroutes.tile(sid, z, x, y)
    with rasterio.MemoryFile(io.BytesIO(png)) as mem, mem.open() as d:
        img = d.read()
    return img[0][img[3] > 0]


def test_nearest_keeps_the_cells_and_bilinear_blends_them(coarse_gradient):
    import morecantile
    from rasterio.warp import transform as warp
    lon, lat = warp("EPSG:5070", "EPSG:4326", [-996_000], [1_896_000])
    t = morecantile.tms.get("WebMercatorQuad").tile(lon[0], lat[0], 13)
    near = _u_channel(_wind(coarse_gradient, {"resample": "nearest"})["source"]["id"], t.z, t.x, t.y)
    blend = _u_channel(_wind(coarse_gradient)["source"]["id"], t.z, t.x, t.y)  # bilinear, the default for wind
    assert near.size and blend.size
    # nearest: one value per native cell the tile crosses; bilinear: a ramp between them
    assert len(np.unique(near)) <= 8
    assert len(np.unique(blend)) > 3 * len(np.unique(near))


@pytest.mark.parametrize("cell", [30, 100, 1000, 3000])
def test_wind_tiles_go_as_fine_as_the_files_cells(tmp_path, cell):
    a = np.stack([np.full((16, 16), 5.0, "float32"), np.zeros((16, 16), "float32")])
    path = write_cog(a, tmp_path / f"uv_{cell}.tif", from_origin(-1_000_000, 1_900_000, cell, cell), "EPSG:5070",
                     band_names=["u", "v"])
    z = _wind(path)["viz"]["windMaxTileZoom"]
    # the speed colors paint every 4th tile pixel: at the ceiling that is no coarser than a cell
    assert 4 * 156543.03392804097 / 2 ** z <= cell
    assert 10 <= z <= 24  # never coarser than the default ceiling, never past the deepest zoom
    assert z == 10 or 4 * 156543.03392804097 / 2 ** (z - 1) > cell / 2  # and not needlessly fine
