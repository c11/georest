"""stac_to_geoview.ipynb is a test: it runs end to end, and its check cells
assert what the scene choice must satisfy. Its cells reach Earth Search and
Sentinel-2's files on S3, so they run only with STAC_LIVE=1 (or COG_LIVE=1)."""
import os
import pathlib

import pytest

pytest.importorskip("rio_tiler")
nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "stac_to_geoview.ipynb"
LIVE = any(os.environ.get(k, "").lower() in ("1", "true", "yes", "on") for k in ("STAC_LIVE", "COG_LIVE"))


def test_the_stac_to_geoview_notebook_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    if not LIVE:
        nb.cells = [c for c in nb.cells if "live" not in c.get("metadata", {}).get("tags", [])]
    client = nbclient.NotebookClient(nb, timeout=900, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        assert "\u2014" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line
