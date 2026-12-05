"""fia_examples.ipynb shows all of georest.usfs.fia (EVALIDator's FIADB-API and
Urban FIADB-API) as tables, charts, animations, maps and time lapses. Every
function the module exports is called in it. With FIA_LIVE=1 it runs end to
end against the live API, and every cell must finish without an error."""
import os
import pathlib
import re

import pytest

nbformat = pytest.importorskip("nbformat")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "fia_examples.ipynb"
LIVE = os.environ.get("FIA_LIVE", "").lower() in ("1", "true", "yes", "on")


def _code():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    return "\n".join(c.source for c in nb.cells if c.cell_type == "code")


def test_every_function_fia_exports_is_called():
    from georest.usfs import fia
    code = _code()
    functions = [n for n in fia.__all__ if callable(getattr(fia, n)) and not isinstance(getattr(fia, n), type)]
    missing = [n for n in functions if not re.search(rf"\bfia\.{n}\(", code)]
    assert not missing, f"not shown in the notebook: {missing}"


def test_every_fullreport_option_is_shown():
    code = _code()
    for option in ("rselected=", "cselected=", "pselected=", "sdenom=", "num_filter=", "str_filter=", "circle=",
                   "rtime=", "totals=False", "forest_definition=", "max_se_pct=", "min_plots=", "per=\"condition\"",
                   "evaluation=", "most_recent=False", "growth_only=True", "estdenom=", "attrs[\"sql\"]",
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


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        assert "—" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line


@pytest.mark.skipif(not LIVE, reason="runs against the live FIADB-API; set FIA_LIVE=1")
def test_the_fia_examples_notebook_runs(tmp_path):
    nbclient = pytest.importorskip("nbclient")
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    client = nbclient.NotebookClient(nb, timeout=900, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
