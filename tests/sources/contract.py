"""SourceContract: what every Source must do, asked the same way of each.

A test module subclasses it and provides a `make_source` fixture returning
(source, inside), where `inside` is a [w, s, e, n] box in degrees that holds
data. Phase 1 runs it for the fake source and for COGs reached each way;
ArcGIS and vector sources join it in phase 4.
"""
import numpy as np
import pandas as pd

from georest.sources import STATS, Collection, SourceInfo, Window


class SourceContract:
    #: the viz the render test draws with: a subclass for continuous data
    #: (no classes in the file) sets min and max
    RENDER_VIZ = {}

    def test_describe_is_source_info_with_sane_bounds(self, make_source):
        src, _ = make_source
        info = src.describe()
        assert isinstance(info, SourceInfo)
        w, s, e, n = info.bounds_4326
        assert -180 <= w < e <= 180 and -90 <= s < n <= 90
        assert info.bands and info.kind in ("raster", "vector")

    def test_render_is_rgba_uint8_of_the_asked_size(self, make_source):
        src, inside = make_source
        img = src.render(inside, "EPSG:4326", 64, 32, self.RENDER_VIZ)
        assert img.dtype == np.uint8 and img.shape == (4, 32, 64)

    def test_read_inside_has_data_and_areas(self, make_source):
        src, inside = make_source
        win = src.read(inside)
        assert isinstance(win, Window)
        assert win.data.count() > 0
        assert np.all(np.asarray(win.pixel_area_m2) > 0) and win.scale_m > 0

    def test_sample_points_has_a_row_per_point_and_a_column_per_band(self, make_source):
        src, inside = make_source
        lon, lat = (inside[0] + inside[2]) / 2, (inside[1] + inside[3]) / 2
        df = src.sample_points([lon, lon], [lat, lat])
        assert isinstance(df, pd.DataFrame) and len(df) == 2
        assert list(df.columns)[0] == "point"
        assert set(src.describe().bands) <= set(df.columns)

    def test_reduce_every_stat_has_its_columns(self, make_source):
        src, inside = make_source
        for stat in STATS:
            df = src.reduce(inside, stat)
            assert "band" in df.columns and "scale_m" in df.columns, stat
            if stat == "histogram":
                assert {"value", "name", "pixels", "area_m2", "percent"} <= set(df.columns)
                assert (df.groupby("band")["percent"].sum() - 100).abs().max() < 1e-6
            else:
                assert stat in df.columns and "count" in df.columns, stat

    def test_a_collection_of_it_reduces_with_a_label_per_item(self, make_source):
        src, inside = make_source
        col = Collection({"a": src, "b": src})
        df = col.reduce(inside, "mean")
        assert list(df["label"].unique()) == ["a", "b"]
        tr = col.transitions(inside)
        assert list(tr.columns) == ["from_label", "to_label", "from_value", "to_value", "pixels", "area_m2",
                                    "scale_m"]
        assert tr["pixels"].sum() == src.read(inside).data[0].count()
