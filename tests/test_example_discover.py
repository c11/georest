"""examples/01_discover.ipynb is the first notebook a new user opens: every way
georest finds data, each found thing charted and mapped.

Offline checks on the saved notebook: it covers every discovery entry point,
shows each search's result on a chart and a map, was saved fully run and
clean, and finds its URLs by search rather than typing them in.
"""
import json
import pathlib
import re

import pytest

NB = pathlib.Path(__file__).resolve().parents[1] / "examples" / "01_discover.ipynb"

#: every discovery entry point the notebook must call
FINDERS = [
    "discover.search(", "directory.search(",
    "portal.searchPortal(", "portal.getServiceMetadata(",
    "edw.search_edw_services(", "edw.get_detail_layers(",
    "stac.catalogs(", "stac.collections(", "stac.find_collections(", "stac.search(", "stac.assets(",
    "sourcecoop.search(", "sourcecoop.files(", "sourcecoop.stac_catalog(",
    "tiles.gibs_layers(", "tiles.gibs(", "tiles.wms_layers(", "tiles.wmts_layers(",
    "sciencebase.count(", "sciencebase.search(", "sciencebase.item_files(",
    "waterdata.list_collections(", "waterdata.get_queryables(", "waterdata.search_monitoring_locations(",
    "waterdata.get_time_series_metadata(", "vector.ogc_collections(",
    "nldi.list_sources(", "wqp.find_sites(", "nationalmap.list_datasets(", "nationalmap.find_products(",
    "lidar.find(",
    "fia.find_evaluations(", "fia.find_attributes(", "fia.find_groupings(", "fia.find_urban_areas(",
    "lcms.lcms_releases(", "lcms.release_products(", "lcms.latest_release(", "lcms.lcms_classes(",
    "lcms.lcms_summary_areas(",
    "perimeters.find_fires(", "openfema.declarations(", "nws.stations(", "coops.stations(",
    "nhc.active_storms(", "earthquakes.search(",
]


@pytest.fixture(scope="module")
def cells():
    return json.loads(NB.read_text(encoding="utf-8"))["cells"]


def _code(cells):
    return [c for c in cells if c["cell_type"] == "code"]


def test_every_finder_is_called(cells):
    code = "\n".join("".join(c["source"]) for c in _code(cells))
    assert [f for f in FINDERS if f not in code] == []


def test_found_data_is_charted_and_mapped(cells):
    code = "\n".join("".join(c["source"]) for c in _code(cells))
    assert code.count("fig.show()") >= 12
    assert code.count("Map.view()") >= 12
    assert "folium" not in code


def test_saved_fully_run_without_errors_or_warnings(cells):
    for i, cell in enumerate(_code(cells)):
        assert cell.get("execution_count") is not None, f"cell {i} was never run"
        for out in cell.get("outputs", []):
            assert out.get("output_type") != "error", f"cell {i}"
            assert not (out.get("output_type") == "stream" and out.get("name") == "stderr"), \
                f"cell {i}: " + "".join(out.get("text", ""))


def test_public_modules_and_no_typed_urls(cells):
    from .test_docs_find_data import _typed

    code = "\n".join("".join(c["source"]) for c in _code(cells))
    assert re.search(r"from georest\.\w+ import ", code)
    assert not re.search(r"import[^\n]*\b_\w+|\._\w+\b", code)
    assert [u for u in _typed(code) if not u.endswith("://")] == []


def test_no_numbered_headings_or_em_dashes(cells):
    md = "\n".join("".join(c["source"]) for c in cells if c["cell_type"] == "markdown")
    assert not re.search(r"^#+\s*\d+\.", md, re.M)
    assert "—" not in md
