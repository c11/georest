import numpy as np
import pytest

from georest.sources import SourceInfo
from georest.sources._viz import WIND_TILE_MAX_MS, WIND_TILE_MIN_MS, colorize, legend_viz, plan_for

INFO1 = SourceInfo(bands=("ndvi",), dtype="float32", nodata=-9999, classes={}, bounds_4326=(0, 0, 1, 1),
                   crs="EPSG:5070", resolution=30.0)
LC = SourceInfo(bands=("landcover",), dtype="uint8", nodata=0,
                classes={"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}},
                bounds_4326=(0, 0, 1, 1), crs="EPSG:5070", resolution=30.0)
RGB = SourceInfo(bands=("red", "green", "blue"), dtype="uint8", nodata=None, classes={},
                 bounds_4326=(0, 0, 1, 1), crs="EPSG:5070", resolution=30.0)
UV = SourceInfo(bands=("u", "v"), dtype="float32", nodata=None, classes={}, bounds_4326=(0, 0, 1, 1),
                crs="EPSG:4326", resolution=0.01)


def ma(rows, mask=None, bands=1):
    a = np.asarray(rows, dtype=float)
    a = a[None] if a.ndim == 2 else a
    return np.ma.MaskedArray(a, mask=np.zeros(a.shape, bool) if mask is None else mask)


def pixels(rgba):
    """[(r, g, b, a)] along the first row."""
    return [tuple(int(v) for v in rgba[:, 0, i]) for i in range(rgba.shape[2])]


def test_palette_ramp_endpoints_and_middle():
    rgba = colorize(ma([[0.0, 0.5, 1.0]]), plan_for({"min": 0, "max": 1, "palette": "000000,ff0000"}, INFO1))
    assert rgba.dtype == np.uint8 and rgba.shape == (4, 1, 3)
    assert pixels(rgba) == [(0, 0, 0, 255), (128, 0, 0, 255), (255, 0, 0, 255)]


def test_values_beyond_min_and_max_clamp_to_the_ends():
    rgba = colorize(ma([[-5.0, 9.0]]), plan_for({"min": 0, "max": 1, "palette": ["000000", "ffffff"]}, INFO1))
    assert pixels(rgba) == [(0, 0, 0, 255), (255, 255, 255, 255)]


def test_three_stop_palette():
    plan = plan_for({"min": 0, "max": 2, "palette": ["ff0000", "00ff00", "0000ff"]}, INFO1)
    assert pixels(colorize(ma([[0.0, 1.0, 2.0]]), plan)) == [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]


def test_masked_pixels_are_transparent():
    rgba = colorize(ma([[0.2, 0.4]], mask=np.array([[[True, False]]])), plan_for({"min": 0, "max": 1}, INFO1))
    assert rgba[3, 0, 0] == 0 and rgba[3, 0, 1] == 255


def test_classes_from_file_metadata_with_autoviz():
    plan = plan_for({"autoViz": True}, LC)
    assert plan.mode == "classes"
    assert pixels(colorize(ma([[1, 2]]), plan)) == [(0x22, 0x8B, 0x22, 255), (0x1F, 0x78, 0xB4, 255)]


def test_classes_are_the_default_for_a_classed_band():
    assert plan_for({}, LC).mode == "classes"
    assert plan_for(None, LC).mode == "classes"


def test_value_outside_the_classes_is_transparent():
    rgba = colorize(ma([[1, 7]]), plan_for({}, LC))
    assert rgba[3, 0, 0] == 255 and rgba[3, 0, 1] == 0


def test_class_legend_dict_with_values():
    plan = plan_for({"classLegendDict": {"Old": "#ff0000"}, "cogClassValues": {"Old": 2}}, LC)
    assert pixels(colorize(ma([[2, 1]]), plan)) == [(255, 0, 0, 255), (0, 0, 0, 0)]


def test_class_legend_dict_names_from_the_file():
    plan = plan_for({"classLegendDict": {"Water": "000000"}}, LC)
    assert pixels(colorize(ma([[2]]), plan)) == [(0, 0, 0, 255)]


def test_class_legend_dict_with_unknown_names_says_what_is_missing():
    with pytest.raises(ValueError, match="cogClassValues"):
        plan_for({"classLegendDict": {"Snow": "ffffff"}}, LC)


def test_palette_viz_overrides_the_file_classes():
    assert plan_for({"min": 0, "max": 5, "palette": "000000,ffffff"}, LC).mode == "palette"


def test_rgb_min_max_per_band_and_gamma():
    plan = plan_for({"bands": ["red", "green", "blue"], "min": [0, 0, 0], "max": [100, 200, 255],
                     "gamma": 1}, RGB)
    assert plan.mode == "rgb"
    data = ma(np.array([[[50]], [[50]], [[255]]]))
    assert pixels(colorize(data, plan)) == [(128, 64, 255, 255)]
    bright = plan_for({"bands": "red,green,blue", "min": 0, "max": 255, "gamma": 2}, RGB)
    # gamma brightens the middle, as Earth Engine's: (x ** (1 / gamma))
    assert pixels(colorize(ma(np.array([[[64]], [[64]], [[64]]])), bright))[0][0] == round(255 * (64 / 255) ** 0.5)


def test_rgb_pixel_masked_in_any_band_is_transparent():
    mask = np.array([[[False]], [[True]], [[False]]])
    plan = plan_for({"bands": ["red", "green", "blue"], "min": 0, "max": 255}, RGB)
    assert colorize(ma(np.array([[[1]], [[1]], [[1]]]), mask=mask), plan)[3, 0, 0] == 0


def test_wind_encoding_matches_geeviz():
    assert (WIND_TILE_MIN_MS, WIND_TILE_MAX_MS) == (-40.0, 40.0)
    plan = plan_for({"windParticles": True}, UV)
    assert plan.mode == "wind" and plan.bands == ["u", "v"]
    data = ma(np.array([[[-40, 0, 40, 99]], [[40, 0, -40, -99]]]))
    assert pixels(colorize(data, plan)) == [(0, 255, 0, 255), (128, 128, 0, 255), (255, 0, 0, 255),
                                            (255, 0, 0, 255)]


def test_missing_min_max_for_a_continuous_band_says_what_to_add():
    with pytest.raises(ValueError, match="min.*max"):
        plan_for({"palette": "000000,ffffff"}, INFO1)


def test_two_bands_without_wind_is_refused():
    with pytest.raises(ValueError, match="one or three"):
        plan_for({"bands": ["u", "v"], "min": 0, "max": 1}, UV)


def test_unknown_band_is_named():
    with pytest.raises(ValueError, match="nir"):
        plan_for({"bands": "nir", "min": 0, "max": 1}, INFO1)


def test_palette_accepts_hash_and_comma_string_and_short_hex():
    a = plan_for({"min": 0, "max": 1, "palette": "#000000, #f00"}, INFO1)
    b = plan_for({"min": 0, "max": 1, "palette": ["000000", "ff0000"]}, INFO1)
    assert a.palette == b.palette == [(0, 0, 0), (255, 0, 0)]


def test_bad_color_is_named():
    with pytest.raises(ValueError, match="blurple"):
        plan_for({"min": 0, "max": 1, "palette": ["blurple"]}, INFO1)


def test_legend_viz_for_classes_and_palette():
    assert legend_viz(plan_for({}, LC), LC) == {
        "classLegendDict": {"Forest": "228b22", "Water": "1f78b4"},
        "cogClassValues": {"Forest": 1, "Water": 2}}
    assert legend_viz(plan_for({"min": 0, "max": 1, "palette": "#000000,#ffffff"}, INFO1), INFO1) == {
        "palette": ["000000", "ffffff"], "min": 0, "max": 1}
    assert legend_viz(plan_for({"windParticles": True}, UV), UV) == {}


# ---- decibels (SAR backscatter) ----

SAR = SourceInfo(bands=("vv", "vh"), dtype="float32", nodata=-32768, classes={}, bounds_4326=(0, 0, 1, 1),
                 crs="EPSG:32613", resolution=10.0)


def test_db_stretches_linear_power_in_decibels():
    # 0.01, 0.1 and 1 are -20, -10 and 0 dB
    rgba = colorize(ma([[0.01, 0.1, 1.0]]), plan_for({"bands": ["vv"], "db": True, "min": -20, "max": 0,
                                                     "palette": "000000,ffffff"}, SAR))
    assert pixels(rgba) == [(0, 0, 0, 255), (128, 128, 128, 255), (255, 255, 255, 255)]


def test_db_of_zero_or_negative_power_is_transparent():
    rgba = colorize(ma([[0.0, -1.0, 0.1]]), plan_for({"bands": ["vv"], "db": True, "min": -20, "max": 0}, SAR))
    assert [p[3] for p in pixels(rgba)] == [0, 0, 255]


def test_db_applies_to_each_band_of_a_color_composite():
    rgba = colorize(ma([[[0.1]], [[0.01]], [[1.0]]]),
                    plan_for({"bands": ["vv", "vh", "vv"], "db": True, "min": -20, "max": 0}, SAR))
    assert pixels(rgba) == [(128, 0, 255, 255)]


def test_db_is_refused_for_classes_and_wind():
    with pytest.raises(ValueError, match="db"):
        plan_for({"db": True}, LC)
    with pytest.raises(ValueError, match="db"):
        plan_for({"windParticles": True, "db": True}, UV)


def test_db_legend_keeps_the_decibel_range():
    plan = plan_for({"bands": ["vv"], "db": True, "min": -25, "max": 0}, SAR)
    assert legend_viz(plan, SAR) == {"palette": ["000000", "ffffff"], "min": -25, "max": 0, "db": True}


# ---- resample (display only) ----

@pytest.mark.parametrize("given,used", [(None, "nearest"), ("nearest", "nearest"), ("bilinear", "bilinear"),
                                        ("bicubic", "cubic"), ("cubic", "cubic"), ("Bilinear", "bilinear"),
                                        ("near", "nearest"), ("Near", "nearest")])
def test_resample_names_earth_engines_methods(given, used):
    viz = {"min": 0, "max": 1} if given is None else {"min": 0, "max": 1, "resample": given}
    assert plan_for(viz, INFO1).resampling == used


def test_an_unknown_resample_names_the_choices():
    with pytest.raises(ValueError, match="nearest.*bilinear.*bicubic"):
        plan_for({"min": 0, "max": 1, "resample": "lanczos"}, INFO1)


def test_classes_refuse_smoothing_but_take_nearest():
    with pytest.raises(ValueError, match="class"):
        plan_for({"resample": "bilinear"}, LC)
    assert plan_for({"resample": "nearest"}, LC).resampling == "nearest"
    assert plan_for({"resample": "near"}, LC).resampling == "nearest"


def test_rgb_and_wind_can_be_smoothed():
    assert plan_for({"bands": ["red", "green", "blue"], "min": 0, "max": 255, "resample": "bicubic"},
                    RGB).resampling == "cubic"
    assert plan_for({"windParticles": True, "resample": "bilinear"}, UV).resampling == "bilinear"


# ---- maskBelow (display only) ----

def test_mask_below_draws_small_values_transparent():
    # hourly rain: 0 and drizzle under 0.5 mm/hr are not drawn, as Earth Engine's updateMask(rain.gte(0.5))
    plan = plan_for({"min": 0, "max": 25, "palette": "ffffff,0000ff", "maskBelow": 0.5}, INFO1)
    alpha = [p[3] for p in pixels(colorize(ma([[0.0, 0.3, 0.5, 10.0]]), plan))]
    assert alpha == [0, 0, 255, 255]


def test_mask_below_is_a_number_and_not_for_classes():
    with pytest.raises(ValueError, match="maskBelow"):
        plan_for({"min": 0, "max": 1, "maskBelow": "some"}, INFO1)
    with pytest.raises(ValueError, match="maskBelow"):
        plan_for({"maskBelow": 1}, LC)



# ---- NaN in the data: transparent, and no cast of NaN to a byte ----

@pytest.mark.parametrize("viz, info", [
    ({"min": 0, "max": 1}, "INFO1"),
    ({"windParticles": True}, "UV"),
    ({"bands": ["r", "g", "b"], "min": 0, "max": 255}, "RGB3"),
])
def test_nan_cells_are_transparent_and_cast_nothing(viz, info):
    import warnings
    infos = {"INFO1": INFO1, "UV": UV, "RGB3": SourceInfo(bands=("r", "g", "b"), dtype="float32", nodata=None,
                                                         classes={}, bounds_4326=(0, 0, 1, 1), crs="EPSG:4326",
                                                         resolution=1.0, kind="raster")}
    plan = plan_for(viz, infos[info])
    n = len(plan.bands)
    data = np.full((n, 2, 2), 0.5, "float32")
    data[:, 0, 0] = np.nan  # a NaN that no mask says is missing
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        rgba = colorize(np.ma.asarray(data), plan)
    assert rgba[3, 0, 0] == 0 and rgba[3, 1, 1] == 255


# ---- transparency: 8-digit (rrggbbaa) and 4-digit (rgba) hex ----

def test_palette_with_alpha_blends_transparency_along_the_ramp():
    rgba = colorize(ma([[0.0, 0.5, 1.0]]), plan_for({"min": 0, "max": 1, "palette": "ff000000,ff0000ff"}, INFO1))
    assert pixels(rgba) == [(0, 0, 0, 0), (255, 0, 0, 128), (255, 0, 0, 255)]


def test_short_hex_with_alpha():
    rgba = colorize(ma([[0.0]]), plan_for({"min": 0, "max": 1, "palette": ["#f008"]}, INFO1))
    assert pixels(rgba) == [(255, 0, 0, 0x88)]


def test_class_color_with_alpha():
    plan = plan_for({"classLegendDict": {"Forest": "#22880080", "Water": "1f78b4"}}, LC)
    assert pixels(colorize(ma([[1, 2]]), plan)) == [(0x22, 0x88, 0x00, 0x80), (0x1F, 0x78, 0xB4, 255)]


def test_alpha_does_not_show_through_masked_pixels():
    plan = plan_for({"min": 0, "max": 1, "palette": "00000080,ffffff80"}, INFO1)
    rgba = colorize(ma([[0.2, 0.4]], mask=np.array([[[True, False]]])), plan)
    assert rgba[3, 0, 0] == 0 and rgba[3, 0, 1] == 128


def test_legend_viz_keeps_alpha_only_where_it_is_not_opaque():
    assert legend_viz(plan_for({"min": 0, "max": 1, "palette": "ff000000,ff0000"}, INFO1), INFO1)["palette"] == [
        "ff000000", "ff0000"]
    assert legend_viz(plan_for({"classLegendDict": {"Water": "1f78b480"}}, LC), LC)["classLegendDict"] == {
        "Water": "1f78b480"}


def test_five_digit_hex_is_not_a_color():
    with pytest.raises(ValueError, match="12345"):
        plan_for({"min": 0, "max": 1, "palette": ["12345"]}, INFO1)
