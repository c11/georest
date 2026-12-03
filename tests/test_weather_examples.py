"""weather_examples.ipynb is a test: it runs end to end, and its check cells
assert what its numbers must satisfy. Cells tagged "live" fetch from NOAA (and
run WindNinja when it is installed) and run only with HRRR_LIVE=1."""
import os
import pathlib

import pytest

pytest.importorskip("rio_tiler")
nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "weather_examples.ipynb"
LIVE = os.environ.get("HRRR_LIVE", "").lower() in ("1", "true", "yes", "on")


def test_the_weather_examples_notebook_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))  # the kernel inherits it
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    if not LIVE:
        nb.cells = [c for c in nb.cells if "live" not in c.get("metadata", {}).get("tags", [])]
    client = nbclient.NotebookClient(nb, timeout=900, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
    text = "".join(o.get("text", "") for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []))
    assert "max_hours is 72" in text  # the guard said why it refused
    if LIVE:
        assert "does not reach" in text
        # the storm totals go to outputs/ (ignored by git), not beside the notebook
        assert (tmp_path / "outputs" / "helene_rain_mm.tif").exists()
        assert (tmp_path / "outputs" / "helene_gust_max_mph.tif").exists()
    assert not list(tmp_path.glob("*.tif"))


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        src = c.source
        assert "—" not in src
        if c.cell_type == "markdown":
            for line in src.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line
