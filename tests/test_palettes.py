"""georest.palettes: Gena's ee-palettes and the weather ramps, for any viz."""
import re

import pytest

from georest import palettes

HEX = re.compile(r"^#?[0-9a-fA-F]{6}$")


@pytest.mark.parametrize("group", ["cmocean", "colorbrewer", "misc", "niccoli", "matplotlib", "kovesi", "crameri"])
def test_every_group_maps_names_to_sizes_of_hex_colors(group):
    g = getattr(palettes, group)
    assert len(g) > 0
    for name, sizes in g.items():
        for n, colors in sizes.items():
            assert all(HEX.match(c) for c in colors), (group, name, n)


def test_palettes_by_key_or_attribute():
    assert palettes.cmocean["Thermal"][7] == palettes.cmocean.Thermal[7]
    assert palettes.cmocean.Thermal[7] == ["042333", "2c3395", "744992", "b15f82", "eb7958", "fbb43d", "e8fa5b"]
    with pytest.raises(AttributeError, match="no palette named"):
        palettes.cmocean.NotAPalette  # noqa: B018


def test_the_weather_ramps_are_windys_and_a_viz_takes_them():
    from georest.sources._viz import parse_color
    from georest.view._wind import WIND_PALETTE
    assert palettes.WIND_PALETTE is WIND_PALETTE
    assert palettes.PRECIP_PALETTE[0] == "#3f7bea" and palettes.TEMPERATURE_PALETTE[-1] == "#8a2a0a"
    for ramp in (palettes.PRECIP_PALETTE, palettes.TEMPERATURE_PALETTE, palettes.WIND_PALETTE):
        assert all(parse_color(c) for c in ramp)


def test_georest_palettes_is_a_top_level_name():
    import georest
    assert georest.palettes is palettes
