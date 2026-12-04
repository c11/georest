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


def _code():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    return "\n".join(c.source for c in nb.cells if c.cell_type == "code")


def test_the_notebook_shows_every_coloring_and_both_drapes():
    code = _code()
    for color in ('"elevation"', '"intensity"', '"classification"', '"height_above_ground"'):
        assert f'"color": {color}' in code, color
    assert '{"color": naip_layer}' in code and '"show": "surface"' in code
    assert '"show": "ground"' in code and '"bands": "ground"' in code  # the bare-earth model, in 3D and 2D
    # draped from imagery, land cover, and the lidar's own canopy raster, each sampling
    assert '{"color": cover_layer}' in code and '{"color": chm_layer}' in code
    for how in ('"bilinear"', '"nearest"'):
        assert f'"colorSampling": {how}' in code, how


def test_the_notebook_starts_from_stac_and_covers_three_places_with_trees():
    code = _code()
    assert code.index("stac.find_collections") < code.index("lidar.rasters")  # discovery first
    assert "stac.search" in code and "stac.assets" in code
    for place in ("Hoh Rainforest", "Albright Grove", "Flagstaff Mountain", "Downtown Denver", "Kachina Village"):
        assert place in code, place
    assert "home_ignition_zones(" in code and "USA_Structures" in code  # wildfire: vegetation around homes
    assert "lidar.trees(" in code and "t.crowns" in code and "t.points" in code
    assert ".column(" in code and ".within(" in code
    assert 'collection="CO_DenverDNC_2008"' in code  # choosing a campaign


def test_every_notebook_map_has_layers_that_are_not_lidar():
    """Lidar works with the rest: each map also has imagery or land cover."""
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    maps = [c.source for c in nb.cells if c.cell_type == "code" and "Map.view()" in c.source]
    assert len(maps) >= 5
    for src in maps:
        assert "naip[" in src or "cover[" in src, src[:80]


def test_the_notebook_has_no_numbered_sections_or_em_dashes():
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    for c in nb.cells:
        assert "—" not in c.source
        if c.cell_type == "markdown":
            for line in c.source.splitlines():
                assert not (line.startswith("#") and line.lstrip("# ")[:1].isdigit()), line
