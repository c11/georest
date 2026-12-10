"""usfs_fia.ipynb shows all of georest.usfs.fia (EVALIDator's FIADB-API and
Urban FIADB-API): it opens with a question answered start to finish (Oregon's
forest area by county and owner) and then calls every function the module
exports, as tables, charts, animations, maps and time lapses. It is saved fully
run; with FIA_LIVE=1 it runs end to end against the live API, and every cell
must finish without an error."""
import os
import pathlib
import re

import pytest

nbformat = pytest.importorskip("nbformat")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "usfs_fia.ipynb"
LIVE = os.environ.get("FIA_LIVE", "").lower() in ("1", "true", "yes", "on")


def _cells(kind):
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    return [c for c in nb.cells if c.cell_type == kind]


def _code():
    return "\n".join(c.source for c in _cells("code"))


def test_every_function_fia_exports_is_called():
    from georest.usfs import fia
    code = _code()
    functions = [n for n in fia.__all__ if callable(getattr(fia, n)) and not isinstance(getattr(fia, n), type)]
    missing = [n for n in functions if not re.search(rf"\bfia\.{n}\(", code)]
    assert not missing, f"not shown in the notebook: {missing}"


def test_every_name_fia_exports_appears():
    from georest.usfs import fia
    text = _code() + "\n".join(c.source for c in _cells("markdown"))
    missing = [n for n in fia.__all__ if n.isupper() or isinstance(getattr(fia, n), type)
               if f"fia.{n}" not in text]
    assert not missing, f"not mentioned in the notebook: {missing}"


def test_every_fullreport_option_is_shown():
    code = _code()
    for option in ("rselected=", "cselected=", "pselected=", "sdenom=", "num_filter=", "str_filter=", "circle=",
                   "rtime=", "totals=False", "forest_definition=", "max_se_pct=", "min_plots=", "per=\"condition\"",
                   "evaluation=", "most_recent=False", "growth_only=True", "eval_typ=", "estdenom=", "attrs[\"sql\"]",
                   "attrs[\"warnings\"]"):
        assert option in code, option


def test_it_shows_attributes_beyond_area_and_carbon():
    code = _code()
    # basal area, volume, sawlog board feet, biomass, seedlings, timberland, and the five carbon pools
    for snum in (1004, 574171, 20, 10, 45, 3, 98, 99, 100, 101, 102):
        assert re.search(rf"\b{snum}\b", code), snum
    assert "Diameter class" in code and "Species group (seedling)" in code


def test_it_has_tables_charts_animations_maps_and_time_lapses():
    code = _code()
    assert code.count(".style.format(") >= 5
    assert len(re.findall(r"\bpx\.\w+\(|go\.Figure\(", code)) >= 15
    assert code.count("animation_frame=") >= 3
    assert code.count("Map.view()") >= 6
    assert code.count("Map.addTimeLapse(") >= 3


def test_it_opens_with_the_oregon_story():
    headings = [line for c in _cells("markdown") for line in c.source.splitlines() if line.startswith("## ")]
    story = ["## What can be estimated, and for which inventory?",
             "## Oregon's forest area, statewide and by county",
             "## Who owns Oregon's forest", "## Two states together", "## What counts as forest?"]
    assert all(h in headings for h in story), headings
    assert headings.index(story[-1]) < headings.index("## Find what to estimate")


def test_maps_use_georest_view_and_classes_are_one_layer():
    code = _code()
    assert "from georest.view import Map" in code and "folium" not in code
    assert code.count("classProperty") >= 4


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    for c in _cells("markdown") + _cells("code"):
        assert "—" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line


def test_it_is_saved_fully_run_without_errors_or_warnings():
    for i, cell in enumerate(_cells("code")):
        assert cell.get("execution_count") is not None, f"code cell {i} was never run"
        for out in cell.get("outputs", []):
            assert out.get("output_type") != "error", f"code cell {i} saved an error"
            assert not (out.get("output_type") == "stream" and out.get("name") == "stderr"), \
                f"code cell {i} saved a warning: {out.get('text', '')}"


@pytest.mark.skipif(not LIVE, reason="runs against the live FIADB-API; set FIA_LIVE=1")
def test_the_usfs_fia_notebook_runs(tmp_path):
    nbclient = pytest.importorskip("nbclient")
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    client = nbclient.NotebookClient(nb, timeout=900, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
