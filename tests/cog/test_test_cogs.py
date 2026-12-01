"""The example COGs: committed copies match the seeded generator, and they
are what the examples say they are."""
import filecmp
import pathlib

import pytest
import rasterio
from rio_cogeo.cogeo import cog_validate

from georest.cog import COGSource, make_test_cogs, read_classes
from georest.cog._examples import CLASSES

COMMITTED = pathlib.Path(__file__).resolve().parents[2] / "examples" / "data" / "cogs"


def test_the_committed_files_are_what_the_generator_writes(tmp_path):
    paths = make_test_cogs(tmp_path)
    flat = [*paths["landcover"].values(), *paths["ndvi"].values(), paths["rgb"], *paths["wind"].values(),
            paths["plain"]]
    for p in flat:
        name = pathlib.Path(p).name
        assert filecmp.cmp(p, COMMITTED / name, shallow=False), f"{name} differs: rerun scripts/make_test_cogs.py"
    assert sorted(f.name for f in COMMITTED.iterdir()) == sorted(pathlib.Path(p).name for p in flat)


def test_every_cog_validates_and_the_plain_file_does_not():
    for f in COMMITTED.glob("*.tif"):
        assert cog_validate(str(f), quiet=True)[0] == (not f.name.startswith("plain_")), f.name


def test_land_cover_carries_its_classes():
    with rasterio.open(COMMITTED / "landcover_2021.tif") as ds:
        assert read_classes(ds) == {"landcover": CLASSES}


def test_the_fire_burns_in_2021_and_regrows_by_2023():
    def share(year, name):
        src = COGSource(str(COMMITTED / f"landcover_{year}.tif"))
        df = src.reduce(src.describe().bounds_4326, "histogram")
        row = df[df["name"] == name]
        return float(row["percent"].sum())
    assert share(2020, "Burned") == 0 and share(2021, "Burned") > 3 and share(2023, "Burned") == 0
    assert share(2023, "Developed") > share(2019, "Developed")


def test_june_has_a_cloud_of_nodata():
    june = COGSource(str(COMMITTED / "ndvi_2024_06.tif"))
    july = COGSource(str(COMMITTED / "ndvi_2024_07.tif"))
    box = june.describe().bounds_4326
    assert june.reduce(box, "count").loc[0, "count"] < july.reduce(box, "count").loc[0, "count"]


def test_the_examples_are_small():
    assert sum(f.stat().st_size for f in COMMITTED.iterdir()) < 3 * 1024 * 1024


@pytest.mark.parametrize("hour", [0, 5])
def test_the_wind_turns_from_west_to_northwest(hour):
    from georest.sources._viz import speed_direction
    src = COGSource(str(COMMITTED / f"wind_2024-01-01T{hour:02d}.tif"))
    w, s, e, n = src.describe().bounds_4326
    df = src.sample_points([(w + e) / 2], [(s + n) / 2])
    _, frm = speed_direction(df.loc[0, "u"], df.loc[0, "v"])
    assert frm == pytest.approx(270 if hour == 0 else 315, abs=1)
