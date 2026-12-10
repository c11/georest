"""03_formats.ipynb is a test: it runs end to end, and its check cells
assert what its numbers must satisfy (the scene choice covers every tile over
the fire once, the flood's open water, the data cube read back from NetCDF and
Zarr, every vector format read back). Cells tagged "live" reach real catalogs,
buckets and services and run only with STAC_LIVE=1, COG_LIVE=1 (or
EDW_LIVE=1). It also took over stac_to_geoview.ipynb's checks."""
import os
import pathlib

import pytest

pytest.importorskip("rio_tiler")
nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")

NOTEBOOK = pathlib.Path(__file__).resolve().parents[1] / "examples" / "03_formats.ipynb"
LIVE = any(os.environ.get(k, "").lower() in ("1", "true", "yes", "on") for k in ("STAC_LIVE", "COG_LIVE", "EDW_LIVE"))


def test_the_formats_notebook_runs(tmp_path, monkeypatch):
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
    assert (out / "formats_map.html").exists() and any((out / "formats_map_tiles").rglob("*.png"))
    assert not (tmp_path / "formats_map.html").exists()
    # the local plain GeoTIFF was converted, and said so
    text = "".join(o.get("text", "") for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []))
    assert "to a COG at" in text
    # the offline data cube and vector round trips wrote their files to outputs/
    assert (out / "ndvi_2024.nc").exists() and (out / "ndvi_2024.zarr").is_dir()
    assert (out / "cells.parquet").exists() and (out / "cells.fgb").exists()
    if LIVE:
        # the scene choice and the clear days of the Cameron Peak fire (from stac_to_geoview)
        assert "scene(s), one per tile" in text and "cover the whole fire" in text


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        src = c.source
        assert "\u2014" not in src
        if c.cell_type == "markdown":
            for line in src.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line


def test_every_format_georest_reads_is_in_the_notebook():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    text = "\n".join(c.source for c in nb.cells)
    for name in ("COG", "GeoTIFF", "Zarr", "NetCDF", "HDF5", "Kerchunk", "GeoParquet", "FlatGeobuf", "GeoPackage",
                 "Shapefile", "KML", "GPX", "CSV", "GeoJSON", "OGC API Features", "PMTiles", "MBTiles", "XYZ",
                 "WMS", "WMTS", "OGC API Tiles", "COPC", "s3://", "gs://", "az://"):
        assert name in text, name
