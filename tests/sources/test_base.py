import numpy as np
import pytest

from georest.sources import STATS, Collection, check_options

from .fakes import BOX, FakeSource

FC = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"NAME": "North"},
     "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}},
    {"type": "Feature", "properties": {"NAME": "South"},
     "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, -1], [0, 0]]]}}]}


def test_histogram_counts_and_areas():
    classes = {"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}}
    df = FakeSource([[1, 1], [2, 0]], nodata=0, bands=["landcover"], classes=classes).reduce(BOX, "histogram")
    assert df[["value", "pixels", "area_m2"]].values.tolist() == [[1, 2, 1800], [2, 1, 900]]
    assert df["name"].tolist() == ["Forest", "Water"]
    assert df["percent"].tolist() == pytest.approx([66.667, 33.333], abs=1e-3)
    assert df["scale_m"].tolist() == [30.0, 30.0]


def test_histogram_without_classes_has_no_names():
    df = FakeSource([[1, 2]]).reduce(BOX, "histogram")
    assert df["name"].isna().all()


def test_mean_ignores_masked_pixels():
    df = FakeSource([[2, 4], [-1, 6]], nodata=-1).reduce(BOX, "mean")
    assert df.loc[0, "mean"] == pytest.approx(4.0) and df.loc[0, "count"] == 3


@pytest.mark.parametrize("stat,expected", [("min", 2), ("max", 6), ("sum", 12), ("median", 4),
                                           ("count", 3), ("stdDev", float(np.std([2, 4, 6])))])
def test_other_stats(stat, expected):
    df = FakeSource([[2, 4], [-1, 6]], nodata=-1).reduce(BOX, stat)
    assert df.loc[0, stat] == pytest.approx(expected)


def test_every_band_gets_a_row():
    df = FakeSource([[[1, 2]], [[3, 5]]], bands=["red", "nir"]).reduce(BOX, "mean")
    assert df[["band", "mean"]].values.tolist() == [["red", 1.5], ["nir", 4.0]]


def test_unknown_stat_names_the_stats():
    with pytest.raises(ValueError) as e:
        FakeSource([[1]]).reduce(BOX, "mode")
    for s in STATS:
        assert s in str(e.value)


def test_reduce_per_feature_has_a_label_column_in_feature_order():
    df = FakeSource([[2, 4], [6, 8]]).reduce(FC, "mean", label="NAME")
    assert df["label"].tolist() == ["North", "South"]


def test_reduce_whole_geometry_has_no_label_column():
    assert "label" not in FakeSource([[2, 4]]).reduce(FC, "mean").columns


def test_a_label_property_that_is_missing_is_named():
    with pytest.raises(ValueError, match="NOPE"):
        FakeSource([[2]]).reduce(FC, "mean", label="NOPE")


def test_collection_keeps_item_order_with_threads():
    rng = np.random.default_rng(0)
    items = [(str(i), FakeSource([[i]], delay=float(rng.uniform(0, 0.02)))) for i in range(20)]
    df = Collection(items).reduce(BOX, "mean")
    assert df["label"].tolist() == [str(i) for i in range(20)]
    assert df["mean"].tolist() == list(range(20))


def test_collection_sample_points_has_label_column():
    df = Collection({"2019": FakeSource([[1]]), "2020": FakeSource([[2]])}).sample_points([-105], [40])
    assert list(df.columns)[:2] == ["label", "point"]
    assert df["b1"].tolist() == [1, 2]


def test_collection_render_frames_in_order():
    col = Collection([("a", FakeSource([[1]])), ("b", FakeSource([[2]]))])
    frames = col.render_frames(BOX, "EPSG:4326", 8, 4, {})
    assert len(frames) == 2 and frames[0].shape == (4, 4, 8)


def test_collection_labels_and_iteration():
    a, b = FakeSource([[1]]), FakeSource([[2]])
    col = Collection({"2019": a, "2020": b})
    assert col.labels == ["2019", "2020"] and len(col) == 2
    assert list(col) == [("2019", a), ("2020", b)]
    assert col.describe() == a.describe()


def test_transitions_count_pairs_on_the_first_grid():
    a, b = FakeSource([[1, 1], [2, 2]]), FakeSource([[1, 2], [2, 2]])
    df = Collection({"2010": a, "2020": b}).transitions(BOX)
    got = {(r.from_value, r.to_value): (r.pixels, r.area_m2) for r in df.itertuples()}
    assert got == {(1, 1): (1, 900), (1, 2): (1, 900), (2, 2): (2, 1800)}
    # the second is read on the first's grid
    second = b.reads[-1]
    assert second["crs"] == "EPSG:5070" and second["shape"] == (2, 2) and second["bounds"] == (0.0, 0.0, 60.0, 60.0)


def test_transitions_skip_masked_pixels():
    df = Collection({"a": FakeSource([[1, 0]], nodata=0), "b": FakeSource([[1, 1]])}).transitions(BOX)
    assert df["pixels"].sum() == 1


def test_transitions_default_pairs_are_consecutive():
    col = Collection([(k, FakeSource([[1]])) for k in "abc"])
    df = col.transitions(BOX)
    assert sorted(set(zip(df["from_label"], df["to_label"]))) == [("a", "b"), ("b", "c")]


def test_transitions_take_explicit_pairs():
    col = Collection([(k, FakeSource([[1]])) for k in "abc"])
    df = col.transitions(BOX, pairs=[("a", "c")])
    assert set(zip(df["from_label"], df["to_label"])) == {("a", "c")}


def test_transitions_name_an_unknown_label():
    col = Collection([(k, FakeSource([[1]])) for k in "ab"])
    with pytest.raises(KeyError, match="zz"):
        col.transitions(BOX, pairs=[("a", "zz")])


def test_a_collection_needs_sources():
    with pytest.raises(ValueError, match="empty"):
        Collection([])
    with pytest.raises(TypeError, match="Source"):
        Collection({"a": 1})


def test_unknown_option_is_refused():
    with pytest.raises(TypeError, match="tile_scale"):
        check_options({"tile_scale": 4}, set(), "a COG")


def test_reduce_refuses_options_it_does_not_know():
    with pytest.raises(TypeError, match="tile_scale"):
        FakeSource([[1]]).reduce(BOX, "mean", tile_scale=4)
