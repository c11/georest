"""cog_examples.ipynb is a test: it runs end to end, and its check cells
assert what its numbers must satisfy. Cells tagged "live" read real remote
COGs and run only with COG_LIVE=1 (or EDW_LIVE=1)."""
import os
import pathlib

import pytest

pytest.importorskip("rio_tiler")
nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "cog_examples.ipynb"
LIVE = any(os.environ.get(k, "").lower() in ("1", "true", "yes", "on") for k in ("COG_LIVE", "EDW_LIVE"))


def test_the_cog_examples_notebook_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))  # the kernel inherits it
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    if not LIVE:
        nb.cells = [c for c in nb.cells if "live" not in c.get("metadata", {}).get("tags", [])]
    client = nbclient.NotebookClient(nb, timeout=600, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
    # the example data, the saved page and its tiles were written where the notebook ran
    assert (tmp_path / "cog_example_data" / "landcover_2019.tif").exists()
    assert (tmp_path / "cog_map.html").exists() and any((tmp_path / "cog_map_tiles").rglob("*.png"))
    # the local plain GeoTIFF was converted, and said so
    text = "".join(o.get("text", "") for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []))
    assert "to a COG at" in text


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        src = c.source
        assert "\u2014" not in src
        if c.cell_type == "markdown":
            for line in src.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line
