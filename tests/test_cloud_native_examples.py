"""cloud_native_examples.ipynb is a test: it runs end to end, and its check cells
assert what its numbers must satisfy. Cells tagged "live" read real remote
COGs and catalogs and run only with STAC_LIVE=1, COG_LIVE=1 (or EDW_LIVE=1)."""
import os
import pathlib

import pytest

pytest.importorskip("rio_tiler")
nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "cloud_native_examples.ipynb"
LIVE = any(os.environ.get(k, "").lower() in ("1", "true", "yes", "on") for k in ("STAC_LIVE", "COG_LIVE", "EDW_LIVE"))


def test_the_cloud_native_examples_notebook_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))  # the kernel inherits it
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    if not LIVE:
        nb.cells = [c for c in nb.cells if "live" not in c.get("metadata", {}).get("tags", [])]
    client = nbclient.NotebookClient(nb, timeout=600, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
    # the saved page and its tiles were written to outputs/ (ignored by git), not beside the notebook
    out = tmp_path / "outputs"
    assert (out / "cloud_native_map.html").exists() and any((out / "cloud_native_map_tiles").rglob("*.png"))
    assert not (tmp_path / "cloud_native_map.html").exists()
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
