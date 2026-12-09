"""geoView's files ship with georest (georest.view.STATIC_DIR): every file the
page and its modules refer to is there, and nothing points back at geeViz."""
import pathlib
import re
import subprocess
import sys
import tempfile
import zipfile

import pytest

from georest.view import STATIC_DIR

STATIC = pathlib.Path(STATIC_DIR)


def strip_js_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(line.split("//", 1)[0] if not line.lstrip().startswith("'") else line for line in text.splitlines())


def test_stripper_drops_comments():
    assert "x" not in strip_js_comments("// x\n/* x */\ny")


def test_static_dir_has_the_page():
    assert (STATIC / "geoview.html").is_file()
    assert (STATIC / "js" / "main.js").is_file()


def test_every_page_reference_resolves():
    html = (STATIC / "geoview.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="(\./[^"?#]+)"', html)
    assert refs
    for ref in refs:
        assert (STATIC / ref[2:]).is_file(), ref


def test_every_module_import_resolves():
    for js in STATIC.rglob("*.js"):
        text = strip_js_comments(js.read_text(encoding="utf-8"))
        for ref in re.findall(r'(?:from|import)\s*\(?\s*"(\.{1,2}/[^"]+)"', text):
            assert (js.parent / ref).resolve().is_file(), (js, ref)


def test_nothing_points_back_at_geeviz():
    for f in list(STATIC.rglob("*.js")) + list(STATIC.rglob("*.css")) + [STATIC / "geoview.html"]:
        text = f.read_text(encoding="utf-8")
        code = strip_js_comments(text) if f.suffix == ".js" else re.sub(r"<!--.*?-->", "", text, flags=re.S)
        for bad in ("./src/", "gee-run/", "./delta/"):
            assert bad not in code, (f, bad)


def test_the_logos_and_wind_are_there():
    for name in ("images/georest-logo-light.png", "images/georest-logo-dark.png",
                 "images/geeviz-logo-light.png", "images/geeviz-logo-dark.png", "js/wind-particles.js"):
        assert (STATIC / name).is_file(), name


def test_wind_particles_is_not_filed_as_third_party():
    # geeViz's own particle code, loaded as a classic script; nothing in the viewer is vendored
    assert not (STATIC / "js" / "vendor").exists()


def test_the_wheel_ships_the_viewer():
    pytest.importorskip("build")
    root = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as out:
        subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", out, str(root)], check=True, capture_output=True)
        wheel = next(pathlib.Path(out).glob("georest-*.whl"))
        names = zipfile.ZipFile(wheel).namelist()
    assert "georest/view/static/geoview.html" in names
    assert "georest/view/static/js/main.js" in names
    assert not any(n.startswith("georest/view/static/tests") for n in names)


def test_the_tab_icon_is_georest():
    html = (STATIC / "geoview.html").read_text(encoding="utf-8")
    assert '<link rel="icon" href="./images/georest-logo-dark.png" />' in html


def test_the_map_legend_rule_does_not_hide_plotlys_chart_legends():
    """geoView hides its layer legends (div.legend) until opened. Plotly names
    its SVG legend group "legend" too: a bare .legend { display: none } hid
    every chart legend, so a Query chart of several bands had no names."""
    import pathlib
    import re
    css = (pathlib.Path(__file__).resolve().parents[2] / "src" / "georest" / "view" / "static" / "css"
           / "delta.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)  # comments are not selectors
    hiding = [sel.strip() for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
              if re.search(r"display\s*:\s*none", body)]
    for sel in hiding:
        for part in sel.split(","):
            last = part.strip().split()[-1]
            assert last != ".legend", f"{part.strip()!r} hides Plotly's legend group too"


def test_the_lidar_toggle_looks_like_the_rest_of_the_viewer():
    """Its Relief checkbox is tinted like the viewer's other checkboxes, and
    its active button takes the viewer's teal and fonts, not values of its own."""
    import pathlib
    import re
    static = pathlib.Path(__file__).resolve().parents[2] / "src" / "georest" / "view" / "static"
    css = (static / "css" / "delta.css").read_text(encoding="utf-8")
    assert re.search(r"\.lidar-3d-toggle input\[type=checkbox\][^{]*\{[^}]*accent-color:\s*var\(--dz-teal\)", css)
    assert re.search(r"\.lidar-3d-toggle button\.on\s*\{[^}]*var\(--dz-teal\)", css)
    js = (static / "js" / "plugins" / "lidar.js").read_text(encoding="utf-8")
    assert "#2dd4bf" not in js and "system-ui" not in js  # no colors or fonts of its own


def test_figure_cards_are_taller_than_area_charts():
    """A figure (lidar's side view, profile, canopy heights) has room to read:
    320 px on its card, where an area chart keeps 240."""
    import re
    static = pathlib.Path(__file__).resolve().parents[2] / "src" / "georest" / "view" / "static"
    css = (static / "css" / "delta.css").read_text(encoding="utf-8")
    m = re.search(r"\.achart\.fig \.achart-plot\s*\{[^}]*min-height:\s*(\d+)px", css)
    assert m and int(m.group(1)) >= 320
    js = (static / "js" / "ui" / "output.js").read_text(encoding="utf-8")
    assert 'el("div", "achart fig")' in js


def _modules_of(page):
    import json
    m = re.search(r'<script type="application/json" id="geoview-modules">(.*?)</script>', page, re.S)
    assert m, "no module map"
    return json.loads(m.group(1))


def test_a_self_contained_page_carries_every_module_it_imports():
    """export_html(asset_base="inline"): the viewer's styles, scripts, modules
    and logos are in the page, so it draws with no georest files to fetch
    (from a file, a blob URL, or after a release the CDN does not have)."""
    from georest.view._map import mapper

    page = mapper().export_html(asset_base="inline")
    assert "<base " not in page
    assert not re.search(r'(?:src|href)="\./', page)
    modules = _modules_of(page)
    on_disk = {"georest-view/" + p.relative_to(STATIC).as_posix() for p in (STATIC / "js").rglob("*.js")}
    reached = set(modules)
    assert "georest-view/js/main.js" in reached and reached <= on_disk
    for name, source in modules.items():
        code = strip_js_comments(source)
        assert not re.search(r'(?:from|import)\s*\(?\s*["\']\.{1,2}/', code), (name, "relative import left")
        for ref in re.findall(r'(?:from|import)\s*\(?\s*"(georest-view/[^"]+)"', code):
            assert ref in modules, (name, ref)
        assert "./images/" not in code, name
    # every module the viewer's own imports reach from main.js is carried
    want, todo = set(), ["js/main.js"]
    while todo:
        p = todo.pop()
        if p in want:
            continue
        want.add(p)
        text = strip_js_comments((STATIC / p).read_text(encoding="utf-8"))
        for ref in re.findall(r'(?:from|import)\s*\(?\s*"(\.{1,2}/[^"]+)"', text):
            todo.append((STATIC / p).parent.joinpath(ref).resolve().relative_to(STATIC.resolve()).as_posix())
    assert {"georest-view/" + p for p in want} == reached
    for css in ("tokens.css", "delta.css"):
        assert (STATIC / "css" / css).read_text(encoding="utf-8")[:200] in page
    assert "data:image/png;base64," in page
