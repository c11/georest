"""georest.weather.fireweather: the Fosberg Fire Weather Index, per cell."""
import numpy as np
import pytest

from georest.weather.fireweather import fosberg, fosberg_table


def test_calm_humid_air_is_low_and_hot_dry_windy_air_is_high():
    calm = fosberg(10.0, 90.0, 0.0)
    critical = fosberg(35.0, 8.0, 13.4)  # 95 F, 8 %, 30 mph
    assert calm < 10
    assert critical > 50


def test_it_matches_the_published_formula_at_a_known_point():
    # 70 F, 20 % RH, 15 mph: m = 2.22749 + 0.160107*20 - 0.01478*70 = 4.39...; eta = 1 - 2r + 1.5r^2 - 0.5r^3
    t_c, rh, ms = (70 - 32) * 5 / 9, 20.0, 15 / 2.23694
    m = 2.22749 + 0.160107 * 20 - 0.01478 * 70
    r = m / 30
    eta = 1 - 2 * r + 1.5 * r ** 2 - 0.5 * r ** 3
    assert fosberg(t_c, rh, ms) == pytest.approx(eta * np.sqrt(1 + 15 ** 2) / 0.3002, rel=1e-6)


def test_capped_at_100_and_works_on_arrays():
    out = fosberg(np.array([20.0, 45.0]), np.array([50.0, 2.0]), np.array([1.0, 40.0]))
    assert out.shape == (2,)
    assert out[1] == 100


def test_fosberg_table_summarizes_an_hourly_series_cell_by_cell(tmp_path):
    from georest.cog import write_cog
    import rasterio.transform
    files = {}
    for h, (t, rh, u) in enumerate([(10.0, 80.0, 1.0), (35.0, 8.0, 13.4)]):
        data = np.stack([np.full((4, 4), t, "float32"), np.full((4, 4), rh, "float32"),
                         np.full((4, 4), u, "float32"), np.zeros((4, 4), "float32")])
        p = tmp_path / f"h{h}.tif"
        write_cog(data, str(p), rasterio.transform.from_bounds(-105, 39, -104.9, 39.1, 4, 4), "EPSG:4326",
                  band_names=["temperature_2m", "relative_humidity_2m", "u", "v"])
        files[f"2021-12-30T{18 + h}:00:00Z"] = str(p)
    df = fosberg_table(files, [-105, 39, -104.9, 39.1])
    assert list(df.columns) == ["valid_time", "fosberg_mean", "fosberg_max", "temperature_2m", "relative_humidity_2m",
                                "wind_ms", "wind_from_deg"]
    assert len(df) == 2
    assert df["fosberg_max"].iloc[1] > 50 > df["fosberg_max"].iloc[0]
    assert df["wind_from_deg"].iloc[1] == pytest.approx(270)  # u > 0 blows toward east: from the west
