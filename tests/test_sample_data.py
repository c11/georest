"""georest.sample_data: the real example clips, from the repository in a
development copy, downloaded once (release tag, then main) elsewhere."""
import http.server
import json
import pathlib
import threading

import pytest

from georest import sample_data

REPO = pathlib.Path(__file__).resolve().parents[1] / "examples" / "data"


def test_the_committed_clips_are_listed_and_sourced():
    manifest = json.loads((REPO / "raster" / "manifest.json").read_text(encoding="utf-8"))
    names = [*manifest["landcover"].values(), *manifest["ndvi"].values(), manifest["true_color"],
             manifest["elevation"], *manifest["wind"].values()]
    on_disk = sorted(p.name for p in (REPO / "raster").glob("*.tif"))
    assert sorted(names) == on_disk
    sources = (REPO / "SOURCES.md").read_text(encoding="utf-8")
    assert all(n in sources for n in names)
    assert sum((REPO / "raster" / n).stat().st_size for n in names) < 10 * 1024 * 1024
    assert list(manifest["landcover"]) == [str(y) for y in range(2017, 2024)]
    assert len(manifest["ndvi"]) == 12 and len(manifest["wind"]) == 6


def test_every_clip_is_a_valid_cog():
    pytest.importorskip("rio_cogeo")
    from rio_cogeo.cogeo import cog_validate
    for p in (REPO / "raster").glob("*.tif"):
        assert cog_validate(str(p), quiet=True)[0], p.name


def test_land_cover_reads_back_with_its_legend():
    pytest.importorskip("rio_tiler")
    from georest.cog import COGSource
    p = sample_data.paths()
    classes = COGSource(p["landcover"]["2023"]).describe().classes["landcover"]
    assert classes[7] == ("Built area", "#c4281b") and classes[2] == ("Trees", "#397d49")


def test_a_development_copy_uses_the_repository():
    p = sample_data.paths()
    assert pathlib.Path(p["elevation"]).parent == REPO / "raster"
    assert pathlib.Path(p["ndvi"]["2024-07"]).name == "ndvi_2024_07.tif"


@pytest.fixture
def github(tmp_path):
    """A stand-in for raw.githubusercontent.com: main has the files, the tag does not."""
    root = tmp_path / "web"
    (root / "main" / "examples" / "data").mkdir(parents=True)
    import shutil
    shutil.copytree(REPO / "raster", root / "main" / "examples" / "data" / "raster")

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/{{ref}}/examples/data/raster/{{name}}"
    srv.shutdown()


def test_an_installed_copy_downloads_once_falling_back_to_main(github, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sample_data, "_local_dir", lambda: None)
    monkeypatch.setattr(sample_data, "RAW", github)
    dest = tmp_path / "data"
    p = sample_data.paths(dest)
    assert pathlib.Path(p["elevation"]) == dest / "elevation.tif" and (dest / "elevation.tif").stat().st_size > 0
    assert "main" in capsys.readouterr().out
    # a second call downloads nothing
    monkeypatch.setattr(sample_data, "RAW", "http://127.0.0.1:9/{ref}/{name}")
    assert sample_data.paths(dest) == p
