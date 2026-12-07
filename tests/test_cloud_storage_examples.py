"""cloud_storage_examples.ipynb takes local results (lidar rasters, tree
crowns, canopy change, HRRR wind) to cloud stores and reads them back in
place. It reads 3DEP lidar and HRRR over the network, so it runs only with
CLOUD_LIVE=1; its S3-compatible store is a local server, so it needs no
account."""
import os
import pathlib
import re

import pytest

nbformat = pytest.importorskip("nbformat")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "cloud_storage_examples.ipynb"
LIVE = os.environ.get("CLOUD_LIVE", "").lower() in ("1", "true", "yes", "on")


def _code():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    return "\n".join(c.source for c in nb.cells if c.cell_type == "code")


def test_it_writes_to_every_kind_of_store():
    code = _code()
    for var in ("GEOREST_GCS", "GEOREST_S3", "GEOREST_AZURE"):
        assert var in code, var
    assert "endpoint_url" in code and "storage.Store(" in code and ".put(" in code


def test_it_goes_from_lidar_to_cloud_ready_files_and_back():
    code = _code()
    assert code.index("lidar.rasters(") < code.index("lidar.trees(") < code.index("vector.write_vector(")
    assert ".parquet" in code and ".fgb" in code
    assert "vector.read_vector(" in code and "bbox=" in code and "zonal_stats(" in code
    assert "storage.open_raster(" in code
    assert code.count("Map.view()") >= 3


def test_earth_engine_reads_only_cloud_storage():
    code = _code()
    assert "ee.Image.loadGeoTIFF(" in code and '"Google Cloud Storage" not in STORES' in code


def test_hrrr_goes_to_a_store_too():
    assert re.search(r"hrrr\.getHRRR\(.*out=", _code(), re.S)


def test_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        assert "—" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line


@pytest.mark.skipif(not LIVE, reason="reads 3DEP lidar and HRRR over the network; set CLOUD_LIVE=1")
def test_the_cloud_storage_notebook_runs(tmp_path, monkeypatch):
    nbclient = pytest.importorskip("nbclient")
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "cache"))
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    client = nbclient.NotebookClient(nb, timeout=1800, kernel_name="python3",
                                     resources={"metadata": {"path": str(tmp_path)}})
    client.execute()
    errors = [o for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []) if o.get("output_type") == "error"]
    assert not errors
