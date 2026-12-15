"""Vector files and services on the map (georest.vector): a small layer goes
to the map whole as GeoJSON; a large one is served one view at a time by
the view server as an ArcGIS feature layer, with the viz's classes or color
ramp as its renderer.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

#: viz keys that are options of a served layer, not styling
SERVE_OPTIONS = ("where", "maxFeatures", "outFields", "simplify", "maxLayerMB")
#: viz keys that open the source
OPEN_OPTIONS = ("layer", "storage_options", "gdal")
#: class breaks of a colorProperty ramp on a served layer
RAMP_STEPS = 8


def _rgba(hex_color, alpha=1.0):
    h = str(hex_color).lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(round(255 * float(alpha)))]


def _symbol(geometry_type, color, viz):
    g = str(geometry_type or "").lower()
    stroke = viz.get("strokeColor")
    width = float(viz.get("strokeWeight", 1)) * 0.75
    if "point" in g:
        return {"type": "esriSMS", "style": "esriSMSCircle", "color": _rgba(color, viz.get("fillOpacity", 0.9)),
                "size": float(viz.get("pointSize", 6)),
                "outline": {"type": "esriSLS", "color": _rgba(stroke or "333333"), "width": width}}
    if "line" in g:
        return {"type": "esriSLS", "style": "esriSLSSolid", "color": _rgba(color), "width": max(width, 1.5)}
    return {"type": "esriSFS", "style": "esriSFSSolid", "color": _rgba(color, viz.get("fillOpacity", 0.7)),
            "outline": {"type": "esriSLS", "color": _rgba(stroke or color), "width": width}}


def drawing_info(viz, src):
    """An ArcGIS drawingInfo from a georest viz: ``classProperty`` (with
    ``class_values``, ``class_palette``, ``class_names``) as a unique value
    renderer, ``colorProperty`` (with ``palette``, ``min``, ``max``) as class
    breaks. Returns (drawingInfo or None, the viz keys left for the viewer)."""
    info = src.info()
    gtype = info["geometry_type"]
    rest = dict(viz)
    if rest.get("classProperty") is not None:
        prop = rest.pop("classProperty")
        if prop not in info["fields"]:
            raise ValueError(f"classProperty {prop!r} is not a field of {info['name']}; its fields are "
                             f"{', '.join(info['fields'])}")
        values = list(rest.pop("class_values", None) or [])
        palette = [str(c).lstrip("#") for c in rest.pop("class_palette", None) or []]
        names = [str(n) for n in rest.pop("class_names", None) or values]
        if not values or len(palette) != len(values) or len(names) != len(values):
            raise ValueError("classProperty needs class_values, and a class_palette color and class_names name "
                             "for each")
        style = {k: rest.pop(k) for k in ("strokeColor", "strokeWeight", "fillOpacity", "pointSize") if k in rest}
        renderer = {"type": "uniqueValue", "field1": prop,
                    "defaultSymbol": _symbol(gtype, style.get("strokeColor", "9e9e9e"), style),
                    "defaultLabel": "Other",
                    "uniqueValueInfos": [{"value": v, "label": n, "symbol": _symbol(gtype, c, style)}
                                         for v, n, c in zip(values, names, palette)]}
        return {"renderer": renderer}, rest
    if rest.get("colorProperty") is not None:
        from ._map import NUMBER_PALETTE
        prop = rest.pop("colorProperty")
        if prop not in info["fields"]:
            raise ValueError(f"colorProperty {prop!r} is not a field of {info['name']}; its fields are "
                             f"{', '.join(info['fields'])}")
        palette = rest.pop("palette", None) or NUMBER_PALETTE
        if isinstance(palette, str):
            palette = palette.split(",")
        palette = [str(c).strip().lstrip("#") for c in palette]
        lo, hi = rest.pop("min", None), rest.pop("max", None)
        if lo is None or hi is None:
            col = src.read(columns=[prop], geometry=False)[prop]
            lo = float(col.min()) if lo is None else lo
            hi = float(col.max()) if hi is None else hi
        style = {k: rest.pop(k) for k in ("strokeColor", "strokeWeight", "fillOpacity", "pointSize") if k in rest}
        steps = RAMP_STEPS
        breaks = []
        for i in range(steps):
            top = lo + (hi - lo) * (i + 1) / steps
            t = i / (steps - 1) if steps > 1 else 0
            color = _ramp(palette, t)
            low = lo + (hi - lo) * i / steps
            breaks.append({"classMaxValue": top, "label": f"{low:g} to {top:g}", "symbol": _symbol(gtype, color, style)})
        renderer = {"type": "classBreaks", "field": prop, "minValue": lo, "classBreakInfos": breaks}
        return {"renderer": renderer}, rest
    return None, rest


def _ramp(palette, t):
    if len(palette) == 1:
        return palette[0]
    x = t * (len(palette) - 1)
    i = min(int(x), len(palette) - 2)
    f = x - i
    a, b = _rgba(palette[i]), _rgba(palette[i + 1])
    return "".join(f"{int(round(a[k] + (b[k] - a[k]) * f)):02x}" for k in range(3))


def vector_layer(doc, obj, viz, name, visible, add_geojson):
    """Add a vector source to ``doc``: whole as GeoJSON when small (through
    ``add_geojson(gj, viz, name, visible)``), else served."""
    from .. import vector
    from ._cogroutes import BadRequest  # noqa: F401  (routes share errors)
    from ._document import add_layer
    from ._vectorroutes import register
    viz = dict(viz or {})
    opts = {k: viz.pop(k) for k in OPEN_OPTIONS if k in viz}
    src = vector.open_vector(obj, layer=opts.get("layer"), gdal_env=opts.get("gdal"),
                             storage_options=opts.get("storage_options"))
    info = src.info()
    name = name or info["name"]
    serve = viz.pop("serve", False)
    where = viz.get("where")
    if not serve and 0 <= info["count"] <= vector.SMALL_FEATURES:
        df = src.read(where=where) if where else src.read()
        for k in SERVE_OPTIONS:
            viz.pop(k, None)
        return add_geojson(vector._geojson(df), viz, name, visible)
    drawing, viz = drawing_info(viz, src)
    esri = dict(viz.pop("esri", None) or {})
    for k in SERVE_OPTIONS:
        if k in viz:
            esri[k] = viz.pop(k)
    hover = [f for f in viz.get("hoverFields") or [] if f in info["fields"]]
    if hover:
        # the fields hover shows are fetched with each view's features
        given = esri.get("outFields")
        fields = ([given] if isinstance(given, str) else list(given or []))
        esri["outFields"] = list(dict.fromkeys(fields + hover))
    viz["esri"] = esri
    opacity = viz.pop("opacity", None)
    sid = register(src, drawing, name)
    add_layer(doc, "vector", {"id": sid, "bounds": info["bounds"]}, viz=viz, name=name, visible=visible,
              opacity=opacity)
    return None
