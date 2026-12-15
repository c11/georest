"""georest.directory: the services georest's own modules read, found by search."""
import importlib
import pathlib
import re

import pytest

from georest import directory

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "georest"


def test_earthquakes_are_found_by_search():
    from georest.usgs import earthquakes

    top = directory.search("earthquakes").iloc[0]
    assert top["url"] == earthquakes.BASE_URL
    assert top["module"] == "georest.usgs.earthquakes"


def test_flood_hazard_finds_the_nfhl_first():
    from georest.fema import nfhl

    top = directory.search("national flood hazard layer").iloc[0]
    assert top["url"] == nfhl.NFHL_URL


def test_every_word_must_match():
    found = directory.search("hrrr wind")
    assert list(found["id"]) == ["noaa-hrrr"]
    assert directory.search("hrrr earthquakes").empty


def test_no_match_still_has_the_columns():
    found = directory.search("no such service anywhere")
    assert found.empty
    assert list(found.columns) == list(directory.COLUMNS)


def test_each_url_is_the_modules_own_constant():
    for row in directory.search("").itertuples():
        module, attr = row.source.rsplit(".", 1)
        assert getattr(importlib.import_module(module), attr) == row.url, row.id


def test_every_public_service_constant_is_listed():
    """A module that gains a service URL constant must be findable here too."""
    listed = set(directory.search("")["source"])
    constant = re.compile(r'^([A-Z][A-Z0-9_]*) *= *\(?f?"https://', re.M)
    missing = []
    for path in SRC.rglob("*.py"):
        if "view" in path.parts or "cloud" in path.parts or path.name in ("sample_data.py", "report.py"):
            continue  # the viewer's assets, the catalogs stac and sourcecoop search, georest's own files
        rel = path.relative_to(SRC.parent).with_suffix("")
        module = ".".join(rel.parts).removesuffix(".__init__")
        for name in constant.findall(path.read_text(encoding="utf-8")):
            if f"{module}.{name}" not in listed:
                missing.append(f"{module}.{name}")
    assert not missing, missing


@pytest.mark.parametrize("column", ["id", "title", "kind", "url", "module", "reader", "description"])
def test_no_blank_cells(column):
    assert directory.search("")[column].astype(bool).all()


def test_a_title_holding_the_whole_query_comes_first():
    # both match every word; only the stations entry has the phrase in its title
    found = directory.search("tides and currents stations")
    assert list(found["id"]) == ["noaa-coops-stations", "noaa-coops-data"]


def test_water_temperature_finds_the_tide_stations_data():
    assert "noaa-coops-data" in list(directory.search("water temperature")["id"])


def test_each_reader_is_a_function_of_its_module():
    for row in directory.search("").itertuples():
        module, name = row.reader.rsplit(".", 1)
        assert module == row.module, row.id
        assert callable(getattr(importlib.import_module(module), name)), row.id
