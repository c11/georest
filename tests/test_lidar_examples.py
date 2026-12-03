"""lidar_examples.ipynb is a test: it runs end to end and its check cells
assert what each step must give. Its cells read 3DEP lidar and NAIP over the
network, so they run only with LIDAR_LIVE=1."""
import os
import pathlib

import pytest

nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "lidar_examples.ipynb"
LIVE = os.environ.get("LIDAR_LIVE", "").lower() in ("1", "true", "yes", "on")


def test_the_lidar_notebook_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    if not LIVE:
        nb.cells = [c for c in nb.cells if "live" not in c.get("metadata", {}).get("tags", [])]
    client = nbclient.NotebookClient(nb, timeout=1800, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors


def test_the_notebook_shows_every_coloring_and_both_drapes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    code = "\n".join(c.source for c in nb.cells if c.cell_type == "code")
    for color in ('"elevation"', '"intensity"', '"classification"', '"height_above_ground"'):
        assert f'"color": {color}' in code, color
    assert '{"color": naip}' in code and '"show": "surface"' in code


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        assert "—" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line
