"""The map document geoView reads.

A map is plain data, not a program: its layers (each a plug-in type and that
plug-in's source), where the map looks, and the map commands to run, each a
name from a fixed list with its arguments. It can be saved, embedded in a
page, compared and read without running anything.

    {"geoview": 1, "title": str,
     "brand": {"name": str, "accent": str, "logo": "georest" | "geeviz"} | None,
     "layers": [{"id", "type", "name", "source", "viz", "visible", "opacity"}],
     "view": {"center": [lng, lat], "zoom": z} | {"bounds": [w, s, e, n]} | None,
     "commands": [[name, *args], ...],
     "ee": {"authProxyAPIURL": str | None, "workloadTag": str | None} | None,
     "proxy": "/proxy" | None,
     "cog": {"base": str | None} | None}

A "cog" layer's source is {"id", "bounds", "maxZoom"} and a "cog.timelapse"
one's {"frames": [{"label", "id"}], "bounds", "maxZoom"}; a "lidar.points" one's
{"id", "bounds"} (points read per view from /cog/lidar/<id>); a
"tilearchive" one's (a raster PMTiles or MBTiles archive) {"id", "bounds",
"maxZoom", "minZoom", "format"} (tiles from /pmtiles/<id>/z/x/y): ids the
view server registered, never a path or URL. "cog.base" is where the server
answers (None in an exported page, whose tiles are baked in).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json

VERSION = 1

LAYER_TYPES = (
    "ee.image", "ee.imageCollection", "ee.vectorImage", "ee.vector", "ee.timelapse",
    "ee.select", "ee.areaChart", "geojson", "geojson.timelapse", "xyz", "xyz.timelapse",
    "esri.feature", "esri.map", "esri.tile", "esri.image", "esri.timelapse",
    "cog", "cog.timelapse", "lidar.points", "vector", "tilearchive",
)

#: The map commands a document may ask for: the viewer's Map methods that
#: set the map up (the layer adders are the document's own layers), and the
#: few calls geeViz's map script makes outside Map.
COMMANDS = frozenset({
    "centerObject", "setCenter", "setTitle", "setDefaultWorkloadTag",
    "turnOnInspector", "turnOffInspector",
    "turnOnAutoAreaCharting", "turnOffAutoAreaCharting",
    "turnOnUserDefinedAreaCharting", "turnOffUserDefinedAreaCharting",
    "turnOnSelectionAreaCharting", "turnOffSelectionAreaCharting",
    "turnOnTimeSeriesCharting", "turnOffTimeSeriesCharting",
    "hideSelectLayerAreaCharting", "showSelectLayerAreaCharting",
    "setQueryCRS", "setQueryScale", "setQueryTransform", "setQueryPrecision",
    "setQueryDateFormat", "setQueryBoxColor", "showSpinner", "hideSpinner",
    "turnOffAllLayers", "turnOnAllLayers",
    # outside Map: globals the map script assigns, Map properties, map.setZoom,
    # synchronousCenterObject and areaChart.populateChartLayerSelect
    "setGlobal", "setProperty", "mapSetZoom", "synchronousCenterObject",
    "populateChartLayerSelect",
})

_KEYS = {"geoview", "title", "brand", "layers", "view", "commands", "ee", "proxy", "cog"}


def new_document(title: str = "") -> dict:
    """An empty map document."""
    return {"geoview": VERSION, "title": title, "brand": None, "layers": [],
            "view": None, "commands": [], "ee": None, "proxy": None, "cog": None}


def add_layer(doc: dict, type: str, source: dict, viz: dict | None = None, name: str | None = None,
              visible: bool = True, opacity: float | None = None) -> dict:
    """Append a layer to ``doc`` and return it (its id is ``layer-<n>``)."""
    n = len(doc["layers"]) + 1
    layer = {"id": f"layer-{n}", "type": type, "name": name if name is not None else f"Layer {n}",
             "source": source, "viz": dict(viz or {}), "visible": bool(visible)}
    if opacity is not None:
        layer["opacity"] = float(opacity)
    doc["layers"].append(layer)
    return layer


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(doc: dict) -> dict:
    """Check a document; raise ``ValueError`` naming what is wrong. Returns it."""
    if not isinstance(doc, dict):
        raise ValueError("a map document is a JSON object")
    if doc.get("geoview") != VERSION:
        raise ValueError(f"geoview: this viewer reads version {VERSION} documents, not {doc.get('geoview')!r}")
    extra = set(doc) - _KEYS
    if extra:
        raise ValueError(f"unknown document keys: {sorted(extra)}")
    layers = doc.get("layers") or []
    if not isinstance(layers, list):
        raise ValueError("layers: a list")
    for layer in layers:
        if not isinstance(layer, dict) or layer.get("type") not in LAYER_TYPES:
            t = layer.get("type") if isinstance(layer, dict) else layer
            raise ValueError(f"layer type {t!r} is not one of {', '.join(LAYER_TYPES)}")
        if not isinstance(layer.get("source"), dict):
            raise ValueError(f"layer {layer.get('id')!r}: source is an object")
        src = layer["source"]
        if layer["type"] == "cog" and not (isinstance(src.get("id"), str) or isinstance(src.get("baked"), dict)):
            raise ValueError(f"layer {layer.get('id')!r}: a cog layer's source has an id")
        if layer["type"] == "tilearchive" and not (isinstance(src.get("id"), str)
                                                    or isinstance(src.get("baked"), dict)):
            raise ValueError(f"layer {layer.get('id')!r}: a tile archive layer's source has the id the view "
                             "server registered")
        if layer["type"] == "lidar.points" and not isinstance(src.get("id"), str):
            raise ValueError("a lidar.points layer's source needs the id the view server registered")
        if layer["type"] == "cog.timelapse":
            frames = src.get("frames")
            if not isinstance(frames, list) or not frames or not all(
                    isinstance(f, dict) and (isinstance(f.get("id"), str) or "baked" in f) for f in frames):
                raise ValueError(f"layer {layer.get('id')!r}: a cog time lapse's source has frames, each with an id")
    view = doc.get("view")
    if view is not None:
        ok = isinstance(view, dict) and (
            ("center" in view and isinstance(view["center"], list) and len(view["center"]) == 2
             and all(_number(v) for v in view["center"]))
            or ("bounds" in view and isinstance(view["bounds"], list) and len(view["bounds"]) == 4
                and all(_number(v) for v in view["bounds"])))
        if not ok:
            raise ValueError("view: {'center': [lng, lat], 'zoom': z} or {'bounds': [w, s, e, n]}")
    cog = doc.get("cog")
    if cog is not None and not (isinstance(cog, dict) and set(cog) <= {"base"}
                                and (cog.get("base") is None or isinstance(cog.get("base"), str))):
        raise ValueError("cog: {'base': the view server's URL, or None}")
    commands = doc.get("commands") or []
    if not isinstance(commands, list):
        raise ValueError("commands: a list of [name, *args]")
    for c in commands:
        if not isinstance(c, list) or not c or not isinstance(c[0], str):
            raise ValueError(f"commands: each is [name, *args], not {c!r}")
        if c[0] not in COMMANDS:
            raise ValueError(f"command {c[0]!r} is not one a map document may run")
    return doc


def to_json(doc: dict) -> str:
    """The document as compact JSON that can be inlined in a page's script
    element: ``</`` and ``<!--`` cannot end or confuse the element."""
    try:
        text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError:  # NaN or infinity somewhere (a table's missing values): null, which JSON has
        text = json.dumps(_finite(doc), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text.replace("</", "<\\/").replace("<!--", "<\\u0021--")


def _finite(obj):
    """``obj`` with every NaN and infinity made None: NaN is not JSON, and a
    browser refuses a whole document for one."""
    import math
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj
