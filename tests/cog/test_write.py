import numpy as np
import pytest
import rasterio
from rio_cogeo.cogeo import cog_validate

from georest.cog import read_classes, to_cog, write_cog

from .conftest import CLASSES, TRANSFORM, landcover


def test_write_cog_is_a_valid_cog_with_class_tags(tmp_path):
    p = write_cog(landcover(600)[None], tmp_path / "lc.tif", TRANSFORM, "EPSG:5070", band_names=["landcover"],
                  nodata=0, classes=CLASSES)
    assert p == str(tmp_path / "lc.tif")
    assert cog_validate(p, quiet=True)[0]
    with rasterio.open(p) as ds:
        assert ds.descriptions == ("landcover",)
        assert ds.nodata == 0
        assert ds.overviews(1)  # has overviews
        assert ds.profile["compress"].lower() == "deflate"
        assert read_classes(ds) == CLASSES
        # the tags as Earth Engine images carry them: JSON lists, colors without "#"
        tags = ds.tags()
        assert tags["landcover_class_values"] == "[1, 2]"
        assert tags["landcover_class_palette"] == '["228b22", "1f78b4"]'


def test_write_cog_takes_a_2d_array_and_default_band_names(tmp_path):
    p = write_cog(np.ones((32, 32), "float32"), tmp_path / "x.tif", TRANSFORM, "EPSG:5070")
    with rasterio.open(p) as ds:
        assert ds.count == 1 and ds.descriptions == ("b1",)
        assert read_classes(ds) == {}


def test_write_cog_refuses_band_names_that_do_not_match(tmp_path):
    with pytest.raises(ValueError, match="band_names"):
        write_cog(np.ones((2, 8, 8)), tmp_path / "x.tif", TRANSFORM, "EPSG:5070", band_names=["a"])


def test_to_cog_output_validates_and_keeps_tags(tmp_path, plain_tif):
    with rasterio.open(plain_tif, "r+") as ds:
        ds.update_tags(landcover_class_values="[1, 2]")
        ds.set_band_description(1, "landcover")
    out = to_cog(plain_tif, tmp_path / "out.tif")
    assert cog_validate(out, quiet=True)[0]
    with rasterio.open(out) as ds:
        assert ds.tags()["landcover_class_values"] == "[1, 2]"
        assert ds.descriptions == ("landcover",)


def test_four_byte_bands_are_data_not_red_green_blue_and_alpha(tmp_path):
    # red, green, blue and near infrared (NAIP's layout): the 4th band is a value, not transparency
    a = np.stack([np.full((64, 64), v, "uint8") for v in (10, 20, 30, 40)])
    p = write_cog(a, tmp_path / "rgbn.tif", TRANSFORM, "EPSG:5070", band_names=["red", "green", "blue", "nir"])
    with rasterio.open(p) as ds:
        assert rasterio.enums.ColorInterp.alpha not in ds.colorinterp
        assert ds.read_masks(1).min() == 255  # every pixel has data
