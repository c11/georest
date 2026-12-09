"""A geoView page for one map: the viewer's page with its map document inline.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import base64
import json
import os
import posixpath
import re

from . import STATIC_DIR
from ._document import to_json

_KEY = re.compile(r"(maps\.googleapis\.com/maps/api/js\?key=)AIza[\w-]+")
_SLOT = '<script type="application/json" id="geoview-document"></script>'
_MAIN = '<script type="module" src="./js/main.js"></script>'


def page_template() -> str:
    with open(os.path.join(STATIC_DIR, "geoview.html"), encoding="utf-8") as f:
        return f.read()


def default_maps_key() -> str:
    """The Google Maps key the viewer ships with."""
    m = re.search(r"maps\.googleapis\.com/maps/api/js\?key=(AIza[\w-]+)", page_template())
    return m.group(1) if m else ""


def with_maps_key(html: str, key: str | None) -> str:
    """``html`` with its Google Maps key replaced (unchanged for no key)."""
    return _KEY.sub(lambda m: m.group(1) + key, html) if key else html


def page_html(doc: dict | None, asset_base: str, maps_key: str | None = None, extra_head_html: str = "") -> str:
    """The page for ``doc``: the viewer's files from ``asset_base`` (a URL or
    path ending at the viewer's static folder), the Google Maps key, the
    document inline, and ``extra_head_html`` before the viewer starts (geeViz
    adds its Earth Engine sign-in settings there)."""
    html = page_template()
    html = html.replace("<head>", '<head>\n    <base href="' + asset_base.rstrip("/") + '/">', 1)
    html = with_maps_key(html, maps_key)
    if doc is not None:
        html = html.replace(_SLOT, '<script type="application/json" id="geoview-document">' + to_json(doc) + "</script>", 1)
    if extra_head_html:
        html = html.replace(_MAIN, extra_head_html + "\n    " + _MAIN, 1)
    return html


#: the bare name each viewer module goes by in a self-contained page
MODULE_PREFIX = "georest-view/"
_BASE = re.compile(r'\s*<base href="[^"]*">')
_IMPORT = re.compile(r"""(\b(?:from|import)\s*\(?\s*)(["'])(\.{1,2}/[^"']+)\2""")
_IMAGE = re.compile(r"""(["'])\./(images/[\w.-]+\.png)\1""")
_STYLESHEET = re.compile(r'<link rel="stylesheet" href="\./(css/[\w.-]+\.css)"\s*/?>')
_CLASSIC = re.compile(r'<script type="text/javascript" src="\./(js/[\w.-]+\.js)"></script>')
_ICON = re.compile(r'<link rel="icon" href="\./(images/[\w.-]+\.png)"\s*/?>')

#: Gives each carried module a blob URL and names them all in an import map,
#: before the page's one module script asks for main.js. A module loaded from
#: a blob URL cannot resolve "./x.js" (a blob URL has no folder), so the
#: modules' imports were renamed to the bare names the map lists.
_MODULE_LOADER = """<script>
(function () {
  var sources = JSON.parse(document.getElementById("geoview-modules").textContent), imports = {};
  for (var name in sources) imports[name] = URL.createObjectURL(new Blob([sources[name]], {type: "text/javascript"}));
  var map = document.createElement("script");
  map.type = "importmap";
  map.textContent = JSON.stringify({imports: imports});
  document.currentScript.after(map);
})();
</script>"""


def _static(path: str) -> str:
    with open(os.path.join(STATIC_DIR, *path.split("/")), encoding="utf-8") as f:
        return f.read()


def _png_uri(path: str) -> str:
    with open(os.path.join(STATIC_DIR, *path.split("/")), "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")


def _viewer_modules() -> dict:
    """Every module main.js reaches, by bare name: its imports renamed to
    bare names, its logo paths made data URIs."""
    out: dict[str, str] = {}
    todo = ["js/main.js"]
    while todo:
        path = todo.pop()
        name = MODULE_PREFIX + path
        if name in out:
            continue
        here = posixpath.dirname(path)

        def bare(m, here=here):
            target = posixpath.normpath(posixpath.join(here, m.group(3)))
            todo.append(target)
            return f"{m.group(1)}{m.group(2)}{MODULE_PREFIX}{target}{m.group(2)}"

        source = _IMPORT.sub(bare, _static(path))
        out[name] = _IMAGE.sub(lambda m: m.group(1) + _png_uri(m.group(2)) + m.group(1), source)
    return out


def _script_text(text: str) -> str:
    """JavaScript safe inside a script element."""
    return text.replace("</script", "<\\/script").replace("<!--", "<\\!--")


def self_contained(html: str) -> str:
    """A viewer page (from :func:`page_html`) that carries the viewer itself:
    its styles, scripts, modules and logos inline instead of loaded from the
    page's base (jsDelivr or the local server). It draws whatever this copy
    of georest can, from a file, a blob URL or a saved report, with no
    georest release to match. The libraries the viewer uses (Google Maps,
    Plotly, d3, Bootstrap's styles) still load from their CDNs."""
    if _MAIN not in html:
        return html  # not this viewer's page
    html = _BASE.sub("", html, count=1)
    html = _ICON.sub(lambda m: f'<link rel="icon" href="{_png_uri(m.group(1))}" />', html)
    html = _STYLESHEET.sub(lambda m: "<style>" + _static(m.group(1)).replace("</style", "<\\/style") + "</style>",
                           html)
    html = _CLASSIC.sub(lambda m: "<script>" + _script_text(_static(m.group(1))) + "</script>", html)
    modules = json.dumps(_viewer_modules()).replace("<", "\\u003c")
    return html.replace(_MAIN, f'<script type="application/json" id="geoview-modules">{modules}</script>\n'
                        f"    {_MODULE_LOADER}\n"
                        f'    <script type="module">import "{MODULE_PREFIX}js/main.js";</script>', 1)
