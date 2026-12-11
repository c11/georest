"""georest's Map: geeViz's Map methods, for maps without Earth Engine.

Methods keep geeViz's names and arguments, so code and habits carry over.
A Map builds a map document (georest.view._document); ``view()`` shows it
from the local server, ``export_html()`` writes a page that carries it.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import atexit
import calendar
import copy
import datetime
import html as _html
import math
import os
import re
import secrets
import sys
import time as _time
import webbrowser

from ._document import add_layer, new_document, validate
from ._inputs import ACCEPTED, classify, is_tile_template, mosaic_rule, xyz_template
from ._page import page_html, with_maps_key

EE_ONLY = "{} needs Earth Engine: use geeViz's Map (geeViz.geeView.Map)."
_STYLE_KEYS = ("strokeColor", "fillColor", "fillOpacity", "strokeWeight", "strokeOpacity", "opacity",
               "canAreaChart", "chartField", "chartStatistic", "chartValueField", "legendTitle",
               "pointRadius", "areaChartParams")
_ESRI_OPT_KEYS = ("layers", "renderingRule", "mosaicRule", "bandIds", "outFields")
_XYZ_TOKENS = ("{x}", "{y}", "{z}")


def _is_template(s) -> bool:
    return is_tile_template(s)


def _is_url(s) -> bool:
    return isinstance(s, str) and bool(re.match(r"^https?://[^/]+", s.strip()))



def _search_result(obj) -> bool:
    """A portal search result: a dict with a service url and a title."""
    return (isinstance(obj, dict) and isinstance(obj.get("url"), str) and bool(obj.get("url"))
            and isinstance(obj.get("title"), str) and bool(obj.get("title")))


_DATE_IN_TITLE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{4}-\d{2}|\d{4})\b")


def _with_tile_template(result):
    """A search result for a WMTS or web tiled layer item that lists only its
    service's address, with the tile template its item names as ``url``;
    any other result as it is."""
    if (_search_result(result) and result.get("type") in ("WMTS", "Web Tiled Layer")
            and not is_tile_template(result["url"])):
        from ..esri.portal import getTileTemplate
        template = getTileTemplate(result)
        if template:
            return {**result, "url": template}
    return result


def _tile_series(obj):
    """``({label: template}, name, {label: service})`` for a list of portal
    search results that are tile services, else None. Each frame is labeled
    by the date in its title, in date order, when every title has one, else
    by its title, in the list's order; the name is the titles' shared text.
    The other results in the list (a series' metadata services) are not
    frames: one whose title has a frame's date is that frame's service,
    which Query asks about the frame on the map."""
    if not isinstance(obj, (list, tuple)) or not obj or not all(_search_result(x) for x in obj):
        return None
    resolved = [_with_tile_template(x) for x in obj]
    tiles = [x for x in resolved if is_tile_template(x["url"])]
    others = [x for x in resolved if not is_tile_template(x["url"])]
    if not tiles:
        raise ValueError("None of these search results is a tile service, so they cannot play as a time lapse; "
                         "give tile services, or a time-enabled ArcGIS service URL.")
    dates = [_DATE_IN_TITLE.search(x["title"]) for x in tiles]
    services = {}
    if all(dates) and len({d.group(1) for d in dates}) == len(tiles):
        pairs = sorted(((d.group(1), x) for d, x in zip(dates, tiles)), key=lambda p: p[0])
        name = re.sub(r"\s+([)\]])", r"\1", re.sub(r"\s{2,}", " ", _DATE_IN_TITLE.sub("", tiles[0]["title"]))).strip()
        labels = {label for label, _x in pairs}
        for x in others:
            d = _DATE_IN_TITLE.search(x["title"])
            if d and d.group(1) in labels and d.group(1) not in services:
                services[d.group(1)] = x["url"]
    else:
        pairs = [(x["title"], x) for x in tiles]
        name = None
    return {label: x["url"] for label, x in pairs}, name, services


def tile_viz(viz=None, legend=None) -> dict:
    """A tile layer's viz for the document: ``classLegendDict`` and
    ``palette`` colors without "#", the palette as a list."""
    viz = dict(viz or {})
    given = viz.pop("classLegendDict", None)
    legend = legend if legend is not None else given
    if legend:
        viz["classLegendDict"] = {k: str(v).lstrip("#") for k, v in legend.items()}
    pal = viz.get("palette")
    if isinstance(pal, str):
        pal = [p for p in pal.split(",") if p.strip()]
    if pal is not None:
        viz["palette"] = [str(p).strip().lstrip("#") for p in pal]
    # a ramp of your own over a service that publishes each color's value
    # (GIBS): the viewer reads each pixel's value and draws it on your ramp
    published = {str(c[0]).lstrip("#").lower() for c in viz.get("colorValues") or []
                 if isinstance(c, (list, tuple)) and len(c) > 1 and c[1] is not None}
    if (published and viz.get("palette") and viz.get("min") is not None and viz.get("max") is not None
            and {p.lower() for p in viz["palette"]} != published):
        viz["recolor"] = True
    return viz


#: georest's package folder: inside a git checkout (src/georest) it is a
#: development copy, whose viewer files are not on the CDN until released
_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def view_assets() -> str:
    """Where notebook maps get the viewer's files: "cdn" (jsDelivr, at this
    release's tag) or "local" (the local view server, from this copy's own
    files). A development copy (georest inside a git checkout) is "local":
    its version is not on the CDN until it is released. The environment
    variable GEOREST_VIEW_ASSETS ("cdn" or "local") overrides either way."""
    forced = (os.environ.get("GEOREST_VIEW_ASSETS") or "").strip().lower()
    if forced:
        if forced not in ("cdn", "local"):
            raise ValueError(f"GEOREST_VIEW_ASSETS is 'cdn' or 'local', not {forced!r}.")
        return forced
    d = os.path.realpath(_PACKAGE_DIR)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return "local"
        parent = os.path.dirname(d)
        if parent == d or os.path.basename(d).lower() == "site-packages":
            return "cdn"
        d = parent


def cdn_base(version: str | None = None) -> str:
    """Where the viewer's files are on jsDelivr for a georest release."""
    if version is None:
        from .. import __version__ as version
    return f"https://cdn.jsdelivr.net/gh/redcastle-resources/georest@v{version}/src/georest/view/static"


# ---- ArcGIS layers (shared with geeViz's Map.addEsri*) ----
def esri_time_span(t):
    """[start, end] in milliseconds (UTC) for ``time=``: a year, an ISO date
    or month, a date or datetime, or a (start, end) pair (end inclusive)."""
    def ms(d):
        if isinstance(d, datetime.datetime) and d.tzinfo is not None:
            return calendar.timegm(d.utctimetuple()) * 1000
        return calendar.timegm(d.timetuple()) * 1000

    def span(v):
        if isinstance(v, datetime.datetime):
            return ms(v), ms(v)
        if isinstance(v, datetime.date):
            d = datetime.datetime(v.year, v.month, v.day)
            return ms(d), ms(d + datetime.timedelta(days=1)) - 1
        s = str(v).strip()
        if re.fullmatch(r"\d{4}", s):
            y = int(s)
            return ms(datetime.datetime(y, 1, 1)), ms(datetime.datetime(y + 1, 1, 1)) - 1
        if re.fullmatch(r"\d{4}-\d{2}", s):
            y, mo = map(int, s.split("-"))
            nxt = datetime.datetime(y + (mo == 12), mo % 12 + 1, 1)
            return ms(datetime.datetime(y, mo, 1)), ms(nxt) - 1
        try:
            d = datetime.datetime.fromisoformat(s)
        except ValueError:
            raise ValueError(f"time must be a year, an ISO date, a (start, end) pair or 'all'; got {v!r}") from None
        return span(d.date()) if len(s) <= 10 else (ms(d), ms(d))

    if t is None:
        return None
    if isinstance(t, (list, tuple)):
        if len(t) != 2:
            raise ValueError(f"time as a range is (start, end); got {t!r}")
        return [span(t[0])[0], span(t[1])[1]]
    return list(span(t))


def esri_default_name(url: str) -> str:
    """A layer name from a service URL: the service, and its sublayer."""
    parts = url.split("/rest/services/", 1)[-1].strip("/").split("/")
    for i, p in enumerate(parts):
        if p in ("MapServer", "FeatureServer", "ImageServer"):
            svc = parts[i - 1] if i else p
            sub = parts[i + 1] if i + 1 < len(parts) else None
            return f"{svc} {sub}" if sub is not None else svc
    return parts[-1] if parts else url


def esri_kind(url: str) -> str:
    """The layer type a service URL is drawn as (the viewer confirms it)."""
    u = url.rstrip("/")
    if u.lower().endswith("imageserver"):
        return "esri.image"
    if re.search(r"/(FeatureServer|MapServer)/\d+$", u, re.I) or u.lower().endswith("featureserver"):
        return "esri.feature"
    return "esri.map"


def resolve_url(url_or_result) -> str:
    """A service URL from a URL or a georest.esri.portal search result."""
    if isinstance(url_or_result, dict):
        url = url_or_result.get("url")
        if not url:
            raise ValueError("this search result has no service url")
        return str(url).rstrip("/")
    if isinstance(url_or_result, str) and url_or_result.strip():
        return url_or_result.strip().rstrip("/")
    raise TypeError("give an ArcGIS service URL or a portal search result")


def esri_layer(url: str, kind: str, viz_params=None, time=None, opts=None, secured=None):
    """(type, source, viz) for an ArcGIS layer in a map document."""
    viz_params = dict(viz_params or {})
    viz = {k: viz_params[k] for k in _STYLE_KEYS if k in viz_params}
    options = {k: viz_params[k] for k in _ESRI_OPT_KEYS if k in viz_params}
    if viz_params.get("reducer") is not None and "mosaicRule" not in options:
        options["mosaicRule"] = mosaic_rule(viz_params["reducer"])
    options.update({k: v for k, v in (opts or {}).items() if v is not None})
    layer_type = kind
    if isinstance(time, str) and time.strip().lower() == "all":
        if re.search(r"/FeatureServer(/\d+)?$", url, re.I):
            raise ValueError(f"{esri_default_name(url)} is a feature layer: a timelapse of its features is not "
                             "supported yet. Add it with time= for one period.")
        layer_type = "esri.timelapse"
        viz["esriKind"] = kind
    elif time is not None:
        options["time"] = esri_time_span(time)
    if secured:
        viz["esri"] = {"secured": secured}
    return layer_type, {"url": url, "options": options}, viz


def _chart_fields(viz, gj):
    """A GeoJSON layer charted by area (``chartField``: the property to
    chart; ``chartValueField`` to sum with ``chartStatistic`` "sum";
    ``thematic`` True or False, else text is thematic and numbers
    continuous): its fields checked against the features, and Chart area
    turned on unless the viz turns it off."""
    feats = gj.get("features") or [gj] if isinstance(gj, dict) else []
    have = {k for f in feats for k in (f.get("properties") or {})}
    for key in ("chartField", "chartValueField"):
        field = viz.get(key)
        if field is not None and feats and field not in have:
            raise ValueError(f"{key} {field!r} is not a property of these features; they have {', '.join(sorted(have))}")
    viz.setdefault("canAreaChart", True)


def _class_legend(viz, gj, name):
    """A GeoJSON layer colored by a property (``classProperty``, with
    ``class_values`` and ``class_palette``, and ``class_names`` to label
    them): checked, and given its legend, with "Other" when some features
    are none of the classes. Those are drawn in ``strokeColor`` (gray unless
    given)."""
    prop = viz["classProperty"]
    values = list(viz.get("class_values") or [])
    palette = [str(c).lstrip("#") for c in (viz.get("class_palette") or [])]
    names = [str(n) for n in viz.get("class_names") or values]
    if not values:
        raise ValueError(f"classProperty {prop!r} needs class_values: the values to color")
    if len(palette) != len(values):
        raise ValueError(f"class_palette has {len(palette)} colors for {len(values)} class_values")
    if len(names) != len(values):
        raise ValueError(f"class_names has {len(names)} names for {len(values)} class_values")
    feats = gj.get("features") or [gj] if isinstance(gj, dict) else []
    present = [(f.get("properties") or {}).get(prop) for f in feats]
    if feats and all(prop not in (f.get("properties") or {}) for f in feats):
        have = sorted({k for f in feats for k in (f.get("properties") or {})})
        raise ValueError(f"classProperty {prop!r} is not a property of these features; they have {', '.join(have)}")
    viz["class_palette"] = palette
    viz.setdefault("strokeColor", "9e9e9e")
    items = [{"label": n, "color": "#" + c} for n, c in zip(names, palette)]
    listed = {str(v) for v in values}
    if any(v is None or str(v) not in listed for v in present):
        items.append({"label": "Other", "color": "#" + str(viz["strokeColor"]).lstrip("#")})
    viz.setdefault("legend", {"type": "classes", "title": name, "items": items})


#: a GeoJSON layer's ramp when colorProperty is given without a palette (viridis)
NUMBER_PALETTE = ["440154", "3b528b", "21918c", "5ec962", "fde725"]


def _ramp_legend(viz, gj, name):
    """A GeoJSON layer colored by a number (``colorProperty``, stretched from
    ``min`` to ``max`` over ``palette``, as for a raster; the min and max
    default to the values' range, the palette to viridis): checked, and
    given a ramp legend. Features with no number keep ``strokeColor``."""
    prop = viz["colorProperty"]
    feats = gj.get("features") or [gj] if isinstance(gj, dict) else []
    if feats and all(prop not in (f.get("properties") or {}) for f in feats):
        have = sorted({k for f in feats for k in (f.get("properties") or {})})
        raise ValueError(f"colorProperty {prop!r} is not a property of these features; they have {', '.join(have)}")
    values = [(f.get("properties") or {}).get(prop) for f in feats]
    numbers = []
    for v in values:
        if _missing(v):
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"colorProperty {prop!r} colors by numbers; {v!r} is not one. "
                             "Color by classes with classProperty, class_values and class_palette.")
        numbers.append(float(v))
    palette = viz.get("palette") or NUMBER_PALETTE
    if isinstance(palette, str):
        palette = palette.split(",")
    viz["palette"] = [str(c).strip().lstrip("#") for c in palette]
    if viz.get("min") is None:
        viz["min"] = min(numbers) if numbers else 0
    if viz.get("max") is None:
        viz["max"] = max(numbers) if numbers else 1
    label = lambda x: f"{x:g}" if isinstance(x, (int, float)) else str(x)  # noqa: E731
    viz.setdefault("legend", {"type": "ramp", "title": name, "min": viz["min"], "max": viz["max"],
                              "palette": ["#" + c for c in viz["palette"]],
                              "labels": [label(viz["min"]), label(viz["max"])]})


#: what a ``styles`` value's look may set
STYLE_KEYS = ("strokeColor", "strokeWeight", "strokeOpacity", "fillColor", "fillOpacity")


def _style_key(v) -> str:
    """A value as the viewer names it (JavaScript's String(v))."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _geom_kind(feats) -> str:
    """The kind of geometry a legend symbol draws: polygon, line or point."""
    kinds = {str(((f or {}).get("geometry") or {}).get("type") or "") for f in feats}
    if any("Polygon" in k for k in kinds):
        return "polygon"
    if any("LineString" in k for k in kinds):
        return "line"
    return "point" if any("Point" in k for k in kinds) else "polygon"


def _styles_legend(viz, gj, name, legend_given):
    """A GeoJSON layer whose features take a look of their own by the value of
    one field (``styleProperty``, else the ``classProperty``; ``styles``
    {value: {strokeColor, strokeWeight, strokeOpacity, fillColor,
    fillOpacity}}), drawn over the class or ramp color: one layer of
    counties can outline the ones too uncertain to report, instead of a layer
    for each. Checked, its keys put as the viewer reads them, and given a
    legend that draws each class and styled value as the map does."""
    styles = viz.get("styles")
    prop = viz.get("styleProperty")
    if prop is None:
        prop = viz.get("classProperty")
    if prop is None:
        raise ValueError("styles needs styleProperty: the field whose values they style (or a classProperty)")
    if not isinstance(styles, dict) or not styles:
        raise ValueError("styles is {value: {strokeColor, strokeWeight, ...}}: a look for some values of styleProperty")
    feats = gj.get("features") or [gj] if isinstance(gj, dict) else []
    if feats and all(prop not in (f.get("properties") or {}) for f in feats):
        have = sorted({k for f in feats for k in (f.get("properties") or {})})
        raise ValueError(f"styleProperty {prop!r} is not a property of these features; they have {', '.join(have)}")
    clean = {}
    for value, look in styles.items():
        bad = sorted(set(look or {}) - set(STYLE_KEYS))
        if bad:
            raise ValueError(f"styles[{value!r}] has {', '.join(bad)}; a style sets {', '.join(STYLE_KEYS)}")
        clean[_style_key(value)] = {k: str(v).lstrip("#") if k.endswith("Color") else v for k, v in (look or {}).items()}
    viz["styleProperty"] = prop
    viz["styles"] = clean
    if legend_given:
        return
    geom = _geom_kind(feats)
    base = {"strokeColor": str(viz.get("strokeColor") or "000000").lstrip("#"),
            "fillColor": str(viz["fillColor"]).lstrip("#") if viz.get("fillColor") else None,
            "strokeWeight": viz.get("strokeWeight", 3), "strokeOpacity": viz.get("strokeOpacity", 1),
            "fillOpacity": viz.get("fillOpacity", 0)}

    def glyph(look):
        s = {**base, **look}
        so = float(s["strokeOpacity"])
        if geom == "point":  # the map draws a dot in the stroke color, ringed in white
            return {"geom": geom, "fill": "#" + s["strokeColor"], "fillOpacity": so, "stroke": "#ffffff",
                    "strokeOpacity": so, "width": 1}
        weight = float(s["strokeWeight"])
        width = min(max(weight, 1), 2.5) if weight > 0 else 0
        stroke = "#" + s["strokeColor"] if width > 0 and so > 0 else None
        if geom == "line":
            return {"geom": geom, "fill": None, "fillOpacity": 0, "stroke": stroke, "strokeOpacity": so,
                    "width": max(width, 1.5)}
        fo = float(s["fillOpacity"])
        fill = "#" + s["fillColor"] if s["fillColor"] and fo > 0 else None
        return {"geom": geom, "fill": fill, "fillOpacity": fo, "stroke": stroke, "strokeOpacity": so, "width": width}

    items, ramps = [], []
    styled_here = prop
    if viz.get("classProperty") is not None:
        values = list(viz.get("class_values") or [])
        names = [str(n) for n in viz.get("class_names") or values]
        for v, n, c in zip(values, names, viz["class_palette"]):
            own = clean.get(_style_key(v), {}) if prop == viz["classProperty"] else {}
            items.append({"label": n, "glyph": glyph({"strokeColor": c, "fillColor": c, **own})})
        listed = {_style_key(v) for v in values}
        if any(_style_key((f.get("properties") or {}).get(viz["classProperty"])) not in listed for f in feats):
            items.append({"label": "Other", "glyph": glyph({})})
        if prop == viz["classProperty"]:
            styled_here = None
    elif viz.get("colorProperty") is not None:
        ramp = viz["legend"]
        ramps.append({"label": viz["colorProperty"], "palette": list(ramp["palette"]), "labels": list(ramp["labels"])})
    if styled_here is not None:
        colored = viz.get("classProperty") is not None or viz.get("colorProperty") is not None
        for value, look in clean.items():
            # over a class or ramp color, the fill is that color unless the look gives one
            shown = {"fillColor": None, **look} if colored else look
            items.append({"label": f"{prop}: {value}", "glyph": glyph(shown)})
        if not colored and any(_style_key((f.get("properties") or {}).get(prop)) not in clean for f in feats):
            items.append({"label": "Other", "glyph": glyph({})})
    viz["legend"] = {"type": "symbols", "title": name, "items": items, "ramps": ramps}


def _missing(v) -> bool:
    """A table's missing value: None, NaN, or pandas' NA and NaT."""
    if v is None:
        return True
    try:
        return bool(v != v)  # NaN and NaT are not equal to themselves; pandas.NA refuses
    except TypeError:
        return True


def _features(obj):
    """GeoJSON for what addLayer takes, or None."""
    if hasattr(obj, "__geo_interface__"):
        return copy.deepcopy(obj.__geo_interface__)
    if isinstance(obj, dict) and obj.get("type"):
        return copy.deepcopy(obj)
    if isinstance(obj, list) and all(isinstance(f, dict) and f.get("type") == "Feature" for f in obj):
        return {"type": "FeatureCollection", "features": copy.deepcopy(obj)}
    cols = getattr(obj, "columns", None)
    if cols is not None and "geometry" in list(cols):
        feats = []
        for rec in obj.to_dict(orient="records"):
            geom = rec.pop("geometry")
            props = {k: (None if _missing(v) else v if isinstance(v, (str, int, float, bool)) else str(v))
                     for k, v in rec.items()}
            feats.append({"type": "Feature", "properties": props, "geometry": geom})
        return {"type": "FeatureCollection", "features": feats}
    return None


_COG_VIZ_DROP = ("gdal", "layerType", "opacity")


def _open_cog(obj, gdal_env):
    """A COGSource for a path, URL or source (kept separate so tests can
    stand in for remote files)."""
    from ..cog import open_cog
    return open_cog(obj, gdal_env=gdal_env)


def _stem(obj) -> str:
    s = str(getattr(obj, "src", obj)).split("?")[0].rstrip("/")
    return os.path.splitext(os.path.basename(s))[0] or s


def cog_items(obj):
    """[(label, cog)] when ``obj`` is a series of COGs (a Collection, a list,
    or a {label: cog} dict), else None."""
    from ..sources import Collection
    if isinstance(obj, Collection):
        return list(obj)
    if isinstance(obj, dict) and obj and "url" not in obj:
        items = list(obj.items())
    elif isinstance(obj, (list, tuple)) and obj:
        items = [(_stem(o), o) for o in obj]
    else:
        return None
    for _label, o in items:
        try:
            kind, _ = classify(o)
        except ValueError:
            if isinstance(o, str) and o.lower().endswith((".tif", ".tiff")):
                raise
            return None
        if kind != "cog":
            return None
    return [(str(lb), o) for lb, o in items]


def _stack_bands(asset, viz):
    """Three assets stacked (["red", "green", "blue"]) draw as red, green and
    blue in that order unless viz names its bands."""
    if isinstance(asset, (list, tuple)) and len(asset) == 3 and not viz.get("bands"):
        viz["bands"] = list(asset)


def stac_source(obj, viz):
    """The source for a STAC result on the map (viz's "asset" and "by" are
    taken out): a scene or collection row, or a STAC dict, opened with
    georest.cloud.open_asset; a DataFrame of scenes, one mosaic of them all
    (least cloudy first). Shared with geeViz."""
    from ..cloud.open import open_asset
    asset = viz.pop("asset", None)
    viz.pop("by", None)
    _stack_bands(asset, viz)
    if hasattr(obj, "iterrows"):
        from ..sources import MosaicSource
        rows = [r for _, r in obj.iterrows()]
        rows.sort(key=lambda r: (r.get("cloud_cover") is None or r.get("cloud_cover") != r.get("cloud_cover"),
                                 r.get("cloud_cover") or 0.0))
        sources = [open_asset(r, asset) for r in rows]
        if not sources:
            raise ValueError("The scenes DataFrame is empty: nothing to map.")
        return sources[0] if len(sources) == 1 else MosaicSource(sources)
    return open_asset(obj, asset)


def stac_series(obj, viz):
    """A Collection (a time lapse) from scenes (viz's "asset" and "by" are
    taken out): one frame per date, scenes of a date mosaicked."""
    from ..cloud.open import to_collection
    asset = viz.pop("asset", None)
    by = viz.pop("by", "day")
    _stack_bands(asset, viz)
    return to_collection(obj, asset, by=by)


def _max_zoom(info) -> int:
    """The zoom whose 256 px tile pixels are finer than the file's, plus one."""
    meters = getattr(info, "resolution_m", None)
    if not meters:
        res = float(info.resolution)
        crs = str(info.crs).upper()
        meters = res * 111320.0 if ("4326" in crs or "4269" in crs) else res
    z = math.ceil(math.log2(156543.03392804097 / max(meters, 1e-6)))
    return int(min(24, max(0, z + 1)))


#: How a wind layer draws between cells unless its viz gives ``resample``.
WIND_RESAMPLE = "bilinear"

#: The particles' default ceiling on u/v tile zoom (wind-particles.js MAX_TILE_ZOOM).
WIND_TILE_ZOOM = 10


def _wind_tile_zoom(info) -> int:
    """How deep a COG wind layer's u/v tiles go: until the speed colors,
    which paint every 4th tile pixel, are no coarser than the file's cells
    (two zooms past the one whose tile pixels match them), and never
    shallower than the particles' default."""
    return int(max(WIND_TILE_ZOOM, min(24, _max_zoom(info) + 1)))


def cog_layer(doc, obj, viz=None, name=None, visible=True, opacity=None, *, timelapse=False, wind=False):
    """Add a COG layer (or a COG time lapse, or wind) to a map document and
    return it. Each COG is checked and opened, registered with the view
    server under an unguessable id, and the document carries only the ids.
    georest's Map and geeViz's both add COG layers through this."""
    from ..sources._viz import legend_viz, plan_for
    from ._cogroutes import register
    from ._wind import merged_wind_viz, wind_vizzes
    viz = dict(viz or {})
    gdal_env = viz.pop("gdal", None)
    if opacity is None and not wind:
        opacity = viz.get("opacity")
    if timelapse:
        items = cog_items(obj)
        if items is None:
            raise ValueError("A COG time lapse takes a list of COGs, a {label: cog} dict or a georest Collection.")
    else:
        items = [(None, obj)]
    sources = [(lb, _open_cog(o, gdal_env)) for lb, o in items]
    info = sources[0][1].describe()
    if wind:
        speed_viz, particle_viz = wind_vizzes(viz)
        layer_viz = merged_wind_viz(viz, speed_viz, particle_viz)
        reg_viz = {"windParticles": True, **({"bands": viz["bands"]} if viz.get("bands") else {}),
                   # wind is a continuous field: bilinear unless the viz says otherwise
                   "resample": viz["resample"] if viz.get("resample") is not None else WIND_RESAMPLE}
        units = particle_viz["windUnits"]
        # resample is applied on the server to the native cells, in the u/v
        # tiles both the particles and the speed colors read; the client
        # adds no smoothing of its own under nearest
        layer_viz["windResample"] = plan_for(reg_viz, info).resampling
        layer_viz["windMaxTileZoom"] = _wind_tile_zoom(info)
    else:
        reg_viz = {k: v for k, v in viz.items() if k not in _COG_VIZ_DROP}
        layer_viz = {**reg_viz, **legend_viz(plan_for(reg_viz, info), info)}
        units = None
    ids = [(lb, register(src, reg_viz, label=lb, wind_units=units)) for lb, src in sources]
    bounds = [src.describe().bounds_4326 for _lb, src in sources]
    box = [min(b[0] for b in bounds), min(b[1] for b in bounds), max(b[2] for b in bounds),
           max(b[3] for b in bounds)]
    # wind: the particles fetch one URL per tile, which a layer drawn scaled up
    # past its maxZoom does not give, and the view server renders any zoom
    source = {"bounds": box, "maxZoom": 24 if wind else _max_zoom(info)}
    if timelapse:
        source["frames"] = [{"label": lb, "id": sid} for lb, sid in ids]
    else:
        source["id"] = ids[0][1]
    return add_layer(doc, "cog.timelapse" if timelapse else "cog", source, viz=layer_viz,
                     name=name or ("Wind" if wind else None), visible=visible,
                     opacity=None if opacity is None else float(opacity))


def _geojson_bounds(gj):
    xs, ys = [], []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)

    def geoms(o):
        if not o:
            return
        if isinstance(o, list):
            for f in o:
                geoms(f)
        elif o.get("type") == "FeatureCollection":
            for f in o.get("features") or []:
                geoms(f)
        elif o.get("type") == "Feature":
            geoms(o.get("geometry"))
        elif o.get("type") == "GeometryCollection":
            for g in o.get("geometries") or []:
                geoms(g)
        else:
            walk(o.get("coordinates"))

    geoms(gj)
    if not xs:
        return None
    return [min(xs), min(ys), max(xs), max(ys)]


def _union(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def bounds_of(obj, layers=None):
    """[w, s, e, n] in degrees for anything with bounds: a box, GeoJSON or
    ``__geo_interface__``, a georest source or Collection, a COG path or URL
    (or a list or dict of them), a rasterio dataset, or the name of a layer in
    ``layers`` (a map document's). ValueError when it has none. Shared by
    georest's and geeViz's Map.centerObject."""
    from ..sources import Collection, Source
    from ._inputs import is_stac
    if is_stac(obj):
        if hasattr(obj, "iterrows"):
            boxes = [list(b) for b in obj["bbox"] if b is not None] if "bbox" in obj else []
            box = _union(boxes)
        elif isinstance(obj, dict) and obj.get("type") == "Collection":
            box = list(((obj.get("extent") or {}).get("spatial") or {}).get("bbox", [[None]])[0])
        else:
            b = obj.get("bbox")
            box = list(b)[:4] if b is not None else None
        if not box or None in box:
            raise ValueError("This STAC result has no bbox to center on; center on its data instead.")
        return [float(v) for v in box]
    if isinstance(obj, (list, tuple)) and len(obj) == 4 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in obj):
        return [float(v) for v in obj]
    if isinstance(obj, Source):
        return list(obj.describe().bounds_4326)
    if isinstance(obj, Collection):
        return _union([list(src.describe().bounds_4326) for _lb, src in obj])
    if hasattr(obj, "crs") and hasattr(obj, "bounds") and not hasattr(obj, "__geo_interface__"):
        # a rasterio dataset: its bounds in its own CRS
        from ..cog._source import transform_bounds
        return list(transform_bounds(obj.crs, "EPSG:4326", *obj.bounds, densify_pts=21))
    if isinstance(obj, str) and layers is not None:
        named = [lay for lay in layers if lay.get("name") == obj]
        if named:
            src = named[-1]["source"]
            if "bounds" in src:
                return list(src["bounds"])
            if "geojson" in src:
                box = _geojson_bounds(src["geojson"])
                if box:
                    return box
            raise ValueError(f"The layer {obj!r} has no bounds this map knows; center on its data instead.")
    items = cog_items(obj) if isinstance(obj, (list, tuple, dict)) else None
    if items is not None:
        return _union([bounds_of(o) for _lb, o in items])
    from ..tilearchive import TileArchive, open_tiles
    if isinstance(obj, TileArchive):
        return list(obj.info()["bounds"])
    from ..multidim import is_multidim
    if is_multidim(obj):
        from ..multidim import open_multidim
        return list(open_multidim(obj).describe().bounds_4326)
    if isinstance(obj, str):
        kind, value = classify(obj)
        if kind == "cog":
            return list(_open_cog(value, None).describe().bounds_4326)
        if kind == "tilearchive":
            return list(open_tiles(value).info()["bounds"])
    try:
        gj = _features(obj)
    except Exception:
        gj = None
    box = _geojson_bounds(gj) if gj is not None else None
    if box is None:
        raise ValueError(f"Cannot find bounds for {obj!r}: centerObject takes a [w, s, e, n] box, GeoJSON, a COG "
                         "(a path, URL or source, or a list of them), a rasterio dataset, or a layer's name.")
    return box



class _PrintedURL(str):
    """The map's URL, already printed by view(): still the URL string, but a
    notebook does not show it again when view() is a cell's last line."""

    def _ipython_display_(self):
        pass

class mapper:
    """A map: layers, view and settings, shown with view() or written with
    export_html(). Method names and arguments are geeViz's."""

    def __init__(self):
        self.clearMap()
        self._maps_key = None

    # ---- the document ----
    def document(self) -> dict:
        """This map's document (a copy, validated)."""
        return validate(copy.deepcopy(self._doc))

    def clearMap(self):
        """Remove every layer and command."""
        self._doc = new_document()

    def clearMapLayers(self):
        self._doc["layers"] = []

    def clearMapCommands(self):
        self._doc["commands"] = []
        self._doc["view"] = None

    def _cmd(self, *command):
        c = list(command)
        if c not in self._doc["commands"]:
            self._doc["commands"].append(c)

    # ---- layers ----
    def addLayer(self, obj, viz=None, name=None, visible=True, opacity=None, token=None):
        """Add a layer, worked out from what ``obj`` is:

        - an ArcGIS service URL (``.../FeatureServer/0``, ``.../MapServer``,
          ``.../ImageServer``) or a georest portal search result;
        - a tile URL with ``{z}``, ``{x}`` and ``{y}``;
        - a GeoJSON URL (``.geojson``, ``.json`` or ``f=geojson``), loaded by
          the viewer;
        - GeoJSON: text, a dict, a list of Features, anything with
          ``__geo_interface__``, or a table with a ``geometry`` column.

        GeoJSON whose features fall into classes or ranges is one layer,
        styled by the field it would be filtered on, never a layer per
        class: ``classProperty`` with ``class_values`` and ``class_palette``
        (``class_names`` to label them) colors by a class, ``colorProperty``
        with ``min``, ``max`` and ``palette`` by a number. Hover names the
        styled value and Chart area charts that field. ``styles``
        ({value: {strokeColor, strokeWeight, strokeOpacity, fillColor,
        fillOpacity}}) gives some values of ``styleProperty`` (default the
        ``classProperty``) a look of their own over their color, so the same
        layer can outline the counties too uncertain to report or draw the
        ones with no estimate as an outline only; the legend draws each
        class and styled value as the map does.

        ``viz`` styles it, and for ArcGIS also carries the service options:
        ``layers``, ``where``, ``maxFeatures``, ``time`` (one period); for a
        feature layer ``bbox`` ([west, south, east, north]: only features
        inside it, whatever the view), ``simplify`` (by default to the zoom's
        detail; a tolerance in meters, or False for every vertex) and
        ``maxLayerMB`` (what the layer may hold in the browser, 64 by default);
        ``renderingRule``, ``mosaicRule``, ``bandIds``, and ``reducer`` (how
        an image service combines overlapping rasters: "first", "last",
        "min", "max", "mean", "sum" or "blend"). ``classLegendDict``
        ({name: hex}) is the legend; for a tile layer, Query names the
        class whose color is under the click. A tile layer's ``viz`` also
        takes ``palette``, ``min`` and ``max`` (a continuous layer's color
        ramp), ``maxZoom``, ``canAreaChart`` and ``areaChartParams``: see
        ``addTileLayer`` for what Chart area does with each.

        Vector files and services anywhere (a local path, ``https://``,
        ``gs://``, ``s3://``, ``az://``): GeoParquet, FlatGeobuf,
        GeoPackage, Shapefile (or a ``.zip`` of one), GeoJSON sequences,
        KML/KMZ, GPX, CSV with coordinate or WKT columns, GeoArrow, an OGC
        API Features collection URL, or a ``georest.vector.VectorSource``.
        Up to ``georest.vector.SMALL_FEATURES`` features go to the map whole
        and are styled as GeoJSON is; more (or ``viz={"serve": True}``) are
        served one view at a time by the local view server as a feature
        layer, colored by ``classProperty`` or ``colorProperty`` and
        filtered by ``where``. Hovering a feature with **Query** on shows its
        name (a name, title or label field, or one whose name holds one, as
        ``STATE_NAME``) and the value the layer is styled by, else its first
        fields with their values; ``viz["hoverFields"]`` (a list) names the
        fields it shows. ``viz["layer"]`` picks a GeoPackage's table,
        ``viz["storage_options"]`` opens a store (``endpoint_url``, ...).

        Tile archives: a PMTiles archive anywhere (read by range requests)
        or a local MBTiles file. One of pictures (PNG, JPEG, WebP) is served
        by the local view server as a tile layer, whose Query and Chart area
        read the tile colors (``classLegendDict``, or ``palette`` with
        ``min`` and ``max``, as for any tile layer; ``autoViz`` takes the
        legend the archive's metadata carries); one of vector tiles goes
        on the map as the vector files above do (``viz["layer"]`` picks its
        layer). See ``georest.tilearchive``.

        Map services: a WMS service or GetCapabilities URL with
        ``viz["layers"]`` (one name, a comma-separated string or a list),
        drawn as one GetMap image per map tile; a WMTS service or
        capabilities URL with ``viz["layers"]`` (its legend read from the
        colormap the capabilities link, as for NASA GIBS); an OGC API Tiles
        tileset (``.../tiles/WebMercatorQuad``), its list of tilesets, or its
        tile template. The service's title and deepest level fill
        ``name`` and ``maxZoom``; a WMS legend graphic is a picture, so no
        classes are read from it: give ``classLegendDict`` for Query and
        Chart area by class. See ``georest.tiles``.

        A COG (Cloud Optimized GeoTIFF): a local ``.tif`` path, a ``.tif``
        URL, ``s3://``, ``gs://`` or a ``/vsi`` path, or a georest source
        (``viz={"layerType": "cog"}`` forces any URL). It is drawn by the
        local view server: ``min``, ``max``, ``palette``, ``gamma`` and
        ``bands`` as for Earth Engine images (``bands`` a list or a
        comma-separated string: ``["red", "green", "blue"]`` or
        ``"red,green,blue"``; one band, or three for red, green and blue).
        Query charts every band of the file unless ``bands`` names some;
        then it charts those. Classes (with a legend) come
        from the file's class metadata or ``classLegendDict``. ``db=True``
        draws radar backscatter stored as linear power in decibels (``min``
        and ``max`` in dB; Query and Chart area answer in dB). ``resample``
        (``"nearest"`` or ``"near"``, the default, ``"bilinear"``, or ``"bicubic"`` /
        ``"cubic"``) is how the map draws between cells, as Earth Engine's
        ``image.resample``; class layers stay nearest, and Query and Chart
        area always read the cells' own values. ``maskBelow`` (a number)
        leaves smaller values undrawn (display only). Query and
        Chart area read the file's real values. ``viz["gdal"]`` passes GDAL
        settings for this file (credentials, endpoints). Files that are not
        COGs: a local one is converted once into a cache; a remote one is
        served with a warning up to 50 MB and refused above (see
        ``georest.cog.checked_path``). Anyone who can reach the view
        server's port and holds a map's ids can read those layers' tiles and
        values; the server binds 127.0.0.1.

        GRIB2 (a local ``.grib2`` path or URL, as HRRR and GFS publish) is
        read by GDAL as a COG that is not one is.

        Multidimensional data: a Zarr store (``.zarr``, v2 or v3), a NetCDF
        or HDF5 file (``.nc``, ``.nc4``, ``.h5``, ``.hdf5``) or a Kerchunk
        reference (``.json``), local or at ``https://``, ``gs://``,
        ``s3://`` or ``az://``, or an xarray Dataset or DataArray
        (``georest.multidim``). Each variable is a band (Query shows every
        one); ``viz["variable"]`` picks one or a list, ``viz["time"]`` picks
        the step drawn (a label such as ``"2024-07-01"``, a coordinate
        value or a position; default the first), ``viz["select"]`` a step
        of other dimensions (``{"level": 500}``), ``viz["crs"]`` the
        coordinate system when the data does not say it, and
        ``viz["storage_options"]`` opens the store. Zarr is read in place,
        a chunk at a time; zoomed out, a GeoZarr store's coarser levels are
        drawn, or the read is held to ``georest.multidim.MAX_READ_CHUNKS``
        chunks and the tile says it was read coarsely. It is drawn, queried
        and charted as a COG is.

        For a time-enabled image or map service shown as a time lapse (one
        frame per time step), use ``addTimeLapse`` instead.
        ``token`` signs in to a secured ArcGIS service (kept by the local
        server, never put in the map)."""
        viz = dict(viz or {})
        if opacity is not None:
            viz["opacity"] = opacity
        from ..lidar import LidarPoints
        if isinstance(obj, LidarPoints):
            return self._lidar(obj, viz, name or "Lidar points", visible)
        if viz.get("layerType") == "cog":
            return cog_layer(self._doc, obj, viz, name=name, visible=visible)
        if name is None and _search_result(obj):
            name = obj["title"]   # a portal search result is named as its portal names it
        obj = _with_tile_template(obj)
        kind, value = classify(obj)
        if kind == "lidar":
            from ..lidar import LidarPoints, _label_of
            pts = LidarPoints(files=[value], storage_options=viz.pop("storage_options", None))
            return self._lidar(pts, viz, name or _label_of(value), visible)
        if kind == "vector":
            from ._vectorlayer import vector_layer
            return vector_layer(self._doc, value, viz, name, visible,
                                lambda gj, v, n, vis: self.addLayer(gj, v, n, vis))
        if kind == "cog":
            return cog_layer(self._doc, value, viz, name=name, visible=visible)
        if kind == "tilearchive":
            return self._archive(value, viz, name, visible)
        if kind in ("wms", "wmts", "ogctiles"):
            return self._service(kind, value, viz, name, visible)
        if kind == "multidim":
            from ..multidim import open_for_map
            return cog_layer(self._doc, open_for_map(value, viz), viz, name=name, visible=visible)
        if kind == "stac":
            source = stac_source(value, viz)
            from ..lidar import LidarPoints
            from ..tilearchive import TileArchive
            from ..vector import VectorSource
            if isinstance(source, LidarPoints):
                return self._lidar(source, viz, name or source.collection, visible)
            if isinstance(source, TileArchive):
                return self._archive(source, viz, name, visible)
            if isinstance(source, VectorSource):
                from ._vectorlayer import vector_layer
                return vector_layer(self._doc, source, viz, name, visible,
                                    lambda gj, v, n, vis: self.addLayer(gj, v, n, vis))
            return cog_layer(self._doc, source, viz, name=name, visible=visible)
        if kind == "esri":
            time = viz.pop("time", None)
            where = viz.pop("where", "1=1")
            max_features = viz.pop("maxFeatures", None)
            viz["visible"] = visible
            if esri_kind(value) == "esri.feature":
                return self.addEsriFeatureService(value, viz_params=viz, name=name, max_features=max_features,
                                                  where=where, token=token, time=time, bbox=viz.pop("bbox", None),
                                                  simplify=viz.pop("simplify", "auto"),
                                                  max_layer_mb=viz.pop("maxLayerMB", None))
            return self._esri(value, esri_kind(value), name, visible, viz, time, token)
        if kind == "xyz":
            if viz.get("autoViz"):
                from ..tiles import autoviz
                viz = autoviz(value, viz)
            opacity = viz.pop("opacity", 1.0)
            max_zoom = viz.pop("maxZoom", 20)
            name = name or viz.pop("name", None) or "Tile Layer"
            viz.pop("times", None)
            return self.addTileLayer(value, name=name, visible=visible, opacity=opacity, max_zoom=max_zoom, viz=viz)
        if kind == "geojson_url":
            add_layer(self._doc, "geojson", {"url": value}, viz=viz, name=name, visible=visible,
                      opacity=viz.pop("opacity", None))
            return None
        if kind == "asset":
            raise ValueError("{!r} looks like an Earth Engine asset id: Earth Engine layers need geeViz "
                             "(geeViz.geeView's Map.addLayer).".format(value))
        obj = value
        opacity = viz.pop("opacity", None)
        gj = _features(obj)
        if gj is None:
            raise TypeError("addLayer takes " + ACCEPTED)
        legend_given = "legend" in viz
        if viz.get("classProperty") is not None:
            _class_legend(viz, gj, name)
        elif viz.get("colorProperty") is not None:
            _ramp_legend(viz, gj, name)
        if viz.get("styles") is not None or viz.get("styleProperty") is not None:
            _styles_legend(viz, gj, name, legend_given)
        if viz.get("chartField") is not None:
            _chart_fields(viz, gj)
        add_layer(self._doc, "geojson", {"geojson": gj}, viz=viz, name=name, visible=visible, opacity=opacity)

    def _archive(self, obj, viz, name, visible):
        """A tile archive: raster served as tiles, vector through the vector path."""
        from ._archives import archive_layer
        from ._vectorlayer import vector_layer

        def add_vector(src, v, n, vis):
            return vector_layer(self._doc, src, v, n, vis, lambda gj, v2, n2, vis2: self.addLayer(gj, v2, n2, vis2))

        archive_layer(self._doc, obj, viz, name, visible, add_vector)

    def _service(self, kind, url, viz, name, visible):
        """A WMS, WMTS or OGC API Tiles service, as the tile template it
        describes (georest.tiles); what it says about itself fills the viz,
        keys given in ``viz`` win."""
        from .. import tiles
        viz = dict(viz or {})
        layers = viz.pop("layers", None)
        if kind == "ogctiles":
            template, found = tiles.ogc_tiles(url)
        else:
            read = tiles.wms if kind == "wms" else tiles.wmts
            if not layers:
                names = tiles.wms_layers(url) if kind == "wms" else [lay["id"] for lay in tiles.wmts_layers(url)]
                raise ValueError(f"Name the {kind.upper()} layer to draw in viz['layers']; {url} has "
                                 f"{', '.join(names)}.")
            opts = {k: viz.pop(k) for k in ("styles", "format", "transparent", "style", "tile_matrix_set")
                    if k in viz}
            if kind == "wmts" and "styles" in opts:
                opts["style"] = opts.pop("styles")
            template, found = read(url, layers, **opts)
        viz.pop("autoViz", None)
        if "classLegendDict" in viz or "palette" in viz:
            # your legend or ramp replaces everything the service says of its colors
            for k in ("classLegendDict", "palette", "colorValues", "legend"):
                found.pop(k, None)
        for k, v in found.items():
            viz.setdefault(k, v)
        times = viz.pop("times", None)
        if "{time}" in template:
            when = viz.pop("time", None) or (times[-1] if times else None)
            if when is None:
                raise ValueError(f"{url} draws by date: give viz['time'], or play it with Map.addTimeLapse.")
            template = template.replace("{time}", str(when))
        opacity = viz.pop("opacity", 1.0)
        max_zoom = viz.pop("maxZoom", 20)
        name = name or viz.pop("name", None) or "Tile Layer"
        return self.addTileLayer(template, name=name, visible=visible, opacity=opacity, max_zoom=max_zoom, viz=viz)

    def addTileLayer(self, url_template, name=None, visible=True, opacity=1.0, max_zoom=None, legend=None,
                     viz=None):
        """An XYZ tile service: ``url_template`` has ``{z}``, ``{x}`` and
        ``{y}``, or ``{bbox-epsg-3857}`` (``{bbox}`` is the same), which the
        viewer fills with each map tile's box in Web Mercator meters, so a
        WMS GetMap URL draws one image per tile. ``legend`` ({name: hex}, or
        ``viz["classLegendDict"]``) names its classes.

        With ``viz={"canAreaChart": True}`` Chart area reads the layer's own
        tiles over the area (the tile server must allow it: CORS) at the map
        zoom, capped at ``max_zoom`` and stepped down until at most 64 tiles
        cover the area. Every pixel with any opacity counts by its ground
        area. What it charts depends on what the layer says about its colors:

        - a legend (``classLegendDict``): area by class, each pixel the class
          of the nearest legend color; pixels near no class are left out and
          the chart says how many.
        - ``palette``, ``min`` and ``max`` (a color ramp, as Earth Engine's):
          each color is read back to a value along the ramp, and the chart is
          the area's mean.
        - neither: area by color, nearly equal colors grouped, the largest
          twelve kept and the rest as "Other", each in its own color.

        ``viz["areaChartParams"]`` holds the chart settings, as for any layer
        (``chartType``, ``yAxisLabel``, ...).

        ``viz={"autoViz": True}`` reads what the service publishes about its
        colors (NASA GIBS colormaps, ArcGIS tile cache legends, any WMTS
        linking a GIBS-style colormap from ``viz["capabilities"]``): the
        legend or color ramp, each color's value for Query, the deepest tile
        level and the layer's title. Keys given in ``viz`` win. See
        ``georest.tiles``."""
        if not _is_template(str(url_template)):
            raise ValueError(f"url_template must contain {{x}}, {{y}} and {{z}}, or a tile's box "
                             f"({{bbox-epsg-3857}}); got {url_template!r}")
        url_template = xyz_template(str(url_template))
        viz = dict(viz or {})
        if viz.get("autoViz"):
            from ..tiles import autoviz
            viz = autoviz(url_template, viz)
        given_zoom = viz.pop("maxZoom", None)
        max_zoom = max_zoom if max_zoom is not None else (given_zoom if given_zoom is not None else 20)
        name = name or viz.pop("name", None) or "Tile Layer"
        viz.pop("name", None)
        viz.pop("times", None)
        viz = tile_viz(viz, legend)
        viz.pop("opacity", None)
        add_layer(self._doc, "xyz", {"url": url_template, "maxZoom": int(max_zoom)}, viz=viz, name=name,
                  visible=visible, opacity=opacity)

    def addDynamicMapService(self, service_url, name="Dynamic MapService", visible=True, layers="",
                             transparent=True, dpi=96, min_zoom=0, token=None):
        viz_params = {"layers": layers} if layers else {}
        return self.addEsriMapService(service_url, name=name, token=token, viz_params=viz_params, visible=visible)

    def _esri(self, url_or_result, kind, name, visible, viz_params, time, token, opts=None):
        url = resolve_url(url_or_result)
        secured = None
        if token:
            from ._server import server
            secured = "s" + secrets.token_hex(6)
            server().secure(secured, token, url)
        viz_params = dict(viz_params or {})
        if visible is None:
            visible = viz_params.get("visible", True)
        opacity = viz_params.get("opacity")
        t, source, viz = esri_layer(url, kind or esri_kind(url), viz_params, time, opts, secured)
        viz.pop("opacity", None)
        add_layer(self._doc, t, source, viz=viz, name=name or esri_default_name(url), visible=visible, opacity=opacity)

    def addEsriImageService(self, url_or_result, viz_params=None, name=None, token=None, time=None):
        """An ArcGIS image service, drawn by export (cached: by tiles)."""
        self._esri(url_or_result, "esri.image", name, None, viz_params, time, token)

    def addEsriMapService(self, url_or_result, name=None, token=None, viz_params=None, visible=None, time=None):
        """An ArcGIS map service; ``viz_params["layers"]`` picks sublayers ("show:28")."""
        self._esri(url_or_result, "esri.map", name, visible, viz_params, time, token)

    def addEsriFeatureService(self, url_or_result, viz_params=None, name=None, max_features=None, where="1=1",
                              token=None, bbox=None, simplify="auto", max_layer_mb=None, time=None):
        """An ArcGIS feature layer, fetched by the viewer for the view as it moves."""
        if isinstance(bbox, str):
            bbox = [float(v) for v in bbox.split(",")]
        opts = {"where": None if where in (None, "", "1=1") else where, "bbox": list(bbox) if bbox is not None else None,
                "maxFeatures": max_features, "simplify": None if simplify == "auto" else simplify,
                "maxLayerMB": max_layer_mb}
        self._esri(url_or_result, "esri.feature", name, None, viz_params, time, token, opts)

    def addEsriService(self, url_or_result, viz_params=None, name=None, token=None, max_features=None,
                       where="1=1", bbox=None, simplify="auto", time=None, visible=None):
        """Any ArcGIS service, by its type."""
        url = resolve_url(url_or_result)
        kind = esri_kind(url)
        if kind == "esri.feature":
            return self.addEsriFeatureService(url, viz_params=viz_params, name=name, max_features=max_features,
                                              where=where, token=token, bbox=bbox, simplify=simplify, time=time)
        self._esri(url, kind, name, visible, viz_params, time, token)

    def addTimeLapse(self, url_or_layers, viz=None, name=None, visible=True):
        """A layer played frame by frame, from one of:

        - vectors, one per frame: ``{label: GeoJSON}`` (or a table with a
          geometry column, or a list of features), such as FIA plots by
          evaluation. Colored, queried and charted as a GeoJSON layer is
          (``classProperty``, ``colorProperty``, ``chartField``), with one
          legend over every frame; Chart area charts each frame, over time.
        - COGs, one per frame: a list (labeled by file name), a
          ``{label: cog}`` dict, or a georest Collection. Query shows the
          value series over the frames and Chart area reads real values.
        - multidimensional data with a time (or other) dimension: a Zarr
          store, a NetCDF or HDF5 file, a Kerchunk reference (anywhere), or
          an xarray Dataset or DataArray; one frame per step, labeled by its
          values. ``viz["variable"]`` picks the variable and ``viz["time"]``
          the steps (a list, or a slice such as ``slice("2024-07-01",
          "2024-07-31")``); see ``addLayer`` for the rest.
        - a time-enabled ArcGIS image or map service (its URL or a portal
          search result), one frame per time step. ``viz["reducer"]``
          ("max", "mean", ...) combines the rasters within each step.
        - tile templates, one per frame: a dict ``{label: template}`` in
          frame order, or one template with ``{time}`` in it and
          ``viz["times"]`` the values to put there (``viz["labels"]``, the
          frames' names, default to the times). Each template has ``{z}``,
          ``{x}`` and ``{y}``.

        A tile time lapse takes a tile layer's viz (``classLegendDict``, or
        ``palette``, ``min`` and ``max``, and ``maxZoom``; see
        ``addTileLayer``). With ``canAreaChart``, Chart area charts each
        frame: class areas (or the mean) over time as a line chart. With
        ``areaChartParams={"sankey": True}`` a layer with a legend also
        charts class transitions between periods as a Sankey, pairing the
        pixels at the same place in each period's frames; periods are years,
        read from the frame labels."""
        from ..multidim import is_multidim
        from ._inputs import is_stac
        if is_multidim(url_or_layers):
            from ..multidim import open_for_map
            viz = dict(viz or {})
            series = open_for_map(url_or_layers, viz, timelapse=True)
            return cog_layer(self._doc, series, viz, name=name or "Time Lapse", visible=visible, timelapse=True)
        vectors = self._vector_frames(url_or_layers)
        if vectors is not None:
            return self._vector_timelapse(vectors, viz, name, visible)
        if is_stac(url_or_layers) or (isinstance(url_or_layers, list) and url_or_layers
                                      and all(is_stac(x) for x in url_or_layers)):
            viz = dict(viz or {})
            series = stac_series(url_or_layers, viz)
            return cog_layer(self._doc, series, viz, name=name or "Time Lapse", visible=visible, timelapse=True)
        if cog_items(url_or_layers) is not None:
            return cog_layer(self._doc, url_or_layers, viz, name=name or "Time Lapse", visible=visible,
                             timelapse=True)
        if viz and viz.get("autoViz") and isinstance(url_or_layers, (str, dict)) and (
                _is_url(url_or_layers) or (isinstance(url_or_layers, dict) and url_or_layers
                                           and all(_is_url(v) for v in url_or_layers.values()))):
            from ..tiles import autoviz
            first = url_or_layers if isinstance(url_or_layers, str) else next(iter(url_or_layers.values()))
            viz = autoviz(first, viz)
            name = name or viz.get("name")
        frames = self._tile_frames(url_or_layers, viz)
        if frames is not None:
            viz = tile_viz(viz)
            viz.pop("name", None)
            opacity = viz.pop("opacity", None)
            for k in ("times", "labels"):
                viz.pop(k, None)
            max_zoom = int(viz.pop("maxZoom", 20))
            add_layer(self._doc, "xyz.timelapse", {"frames": frames, "maxZoom": max_zoom}, viz=viz,
                      name=name or "Tile Time Lapse", visible=visible, opacity=opacity)
            return None
        series = _tile_series(url_or_layers)
        if series is not None:
            frames, series_name, services = series
            self.addTimeLapse(frames, viz, name or series_name, visible)
            for f in self._doc["layers"][-1]["source"]["frames"]:
                if f["label"] in services:
                    f["service"] = services[f["label"]]
            return None
        if not isinstance(url_or_layers, (str, dict)):
            raise NotImplementedError("A timelapse from a list of layers is not supported yet; give a time-enabled "
                                      "ArcGIS service URL, or tile templates ({label: template}, or one with "
                                      "{time} and viz['times']).")
        kind, url = classify(url_or_layers)
        if kind == "asset":
            raise ValueError("{!r} looks like an Earth Engine asset id: Earth Engine time lapses need geeViz.".format(url))
        if kind != "esri":
            raise ValueError("addTimeLapse takes a time-enabled ArcGIS service URL; got {!r}.".format(url_or_layers))
        self._esri(url, esri_kind(url) if esri_kind(url) != "esri.feature" else "esri.feature", name, visible,
                   viz, "all", None)

    @staticmethod
    def _vector_frames(obj):
        """[(label, GeoJSON)] when ``obj`` is ``{label: vectors}`` (GeoJSON,
        a list of features, or a table with a geometry column), else None."""
        if not isinstance(obj, dict) or not obj or obj.get("type") or "url" in obj:
            return None
        frames = []
        for label, value in obj.items():
            if isinstance(value, str) or (isinstance(value, dict) and isinstance(value.get("url"), str)):
                return None   # a template or a search result: tile frames
            gj = _features(value)
            if gj is None:
                return None
            if gj.get("type") == "Feature":
                gj = {"type": "FeatureCollection", "features": [gj]}
            frames.append((str(label), gj))
        return frames

    def _vector_timelapse(self, frames, viz, name, visible):
        """A GeoJSON layer per frame, played as a time lapse: colored and
        charted as a GeoJSON layer is, with one legend and one ramp over
        every frame."""
        viz = dict(viz or {})
        opacity = viz.pop("opacity", None)
        name = name or "Time Lapse"
        every = {"type": "FeatureCollection", "features": [f for _, gj in frames for f in gj.get("features") or []]}
        legend_given = "legend" in viz
        if viz.get("classProperty") is not None:
            _class_legend(viz, every, name)
        elif viz.get("colorProperty") is not None:
            _ramp_legend(viz, every, name)
        if viz.get("styles") is not None or viz.get("styleProperty") is not None:
            _styles_legend(viz, every, name, legend_given)
        if viz.get("chartField") is not None:
            _chart_fields(viz, every)
        add_layer(self._doc, "geojson.timelapse", {"frames": [{"label": label, "geojson": gj} for label, gj in frames]},
                  viz=viz, name=name, visible=visible, opacity=opacity)

    @staticmethod
    def _tile_frames(obj, viz):
        """[{label, url}] when ``obj`` is tile templates, else None."""
        viz = viz or {}

        def url_of(v):   # a template, or a portal search result for one
            return v.get("url") if isinstance(v, dict) and isinstance(v.get("url"), str) else v

        if isinstance(obj, dict) and "url" not in obj and obj and all(_is_url(url_of(v)) for v in obj.values()):
            frames = [{"label": str(k), "url": xyz_template(url_of(v).strip())} for k, v in obj.items()]
        elif _is_url(obj) and any(t in obj for t in _XYZ_TOKENS + ("{time}",)):
            if "{time}" not in obj:
                raise ValueError("addTimeLapse takes one tile template only with {time} in it (and viz['times']); "
                                 "for one tile layer use addTileLayer, for frames give {label: template}.")
            times = viz.get("times")
            if not isinstance(times, (list, tuple)) or not times:
                raise ValueError("A tile template with {time} needs viz['times'], the values to put there.")
            labels = viz.get("labels", times)
            if not isinstance(labels, (list, tuple)) or len(labels) != len(times):
                raise ValueError("viz['labels'] names the frames: one per entry of viz['times'].")
            frames = [{"label": str(lb), "url": xyz_template(obj.replace("{time}", str(t)))}
                      for lb, t in zip(labels, times)]
        else:
            return None
        for f in frames:
            if not _is_template(f["url"]):
                raise ValueError(f"Each tile template must contain {{z}}, {{x}} and {{y}}; got {f['url']!r}")
        return frames

    def addSelectLayer(self, obj, viz=None, name=None):
        """Polygons to pick as Chart area's area: with **Chart area** and its
        **Select** source, clicking a polygon of this layer selects it (click
        more to add them), and every chartable layer is charted over the
        selected polygons. ``obj`` is anything ``addLayer`` takes as vectors:
        GeoJSON, a table with a geometry column, or a vector file or service
        anywhere (read whole: at most ``georest.vector.SMALL_FEATURES``
        features; filter with ``viz["where"]``).

        ``viz``: ``selectLayerNameProperty`` (the field that names a selected
        polygon in the chart's title; default its name field), and the
        styling keys of a GeoJSON layer (outlined by default)."""
        viz = dict(viz or {})
        viz.setdefault("strokeColor", "ffd400")
        viz.setdefault("strokeWeight", 2)
        viz.setdefault("fillOpacity", 0)
        kind, value = classify(obj)
        if kind == "vector":
            from .. import vector
            opts = {k: viz.pop(k) for k in ("layer", "storage_options", "gdal") if k in viz}
            src = vector.open_vector(value, layer=opts.get("layer"), gdal_env=opts.get("gdal"),
                                     storage_options=opts.get("storage_options"))
            where = viz.pop("where", None)
            count = src.info()["count"]
            if not where and not 0 <= count <= vector.SMALL_FEATURES:
                raise ValueError(f"{src.info()['name']} has {'more than ' if count < 0 else ''}"
                                 f"{max(count, vector.SMALL_FEATURES):,} features: a select layer is read whole, "
                                 f"so pick at most {vector.SMALL_FEATURES:,} with viz['where'].")
            obj = vector._geojson(src.read(where=where) if where else src.read())
            if len(obj["features"]) > vector.SMALL_FEATURES:
                raise ValueError(f"{len(obj['features']):,} features pass that where; a select layer holds at most "
                                 f"{vector.SMALL_FEATURES:,}.")
            name = name or src.info()["name"]
        elif kind not in (None, "geojson"):
            raise ValueError("addSelectLayer takes GeoJSON, a table with a geometry column, or a vector file or "
                             "service (for Earth Engine features, use geeViz).")
        viz["selectLayer"] = True
        self.addLayer(obj, viz, name or "Select layer")
        self._cmd("showSelectLayerAreaCharting")

    def addAreaChartLayer(self, url_or_result, viz=None, name=None):
        """An ArcGIS image or feature service charted by Chart area, not drawn."""
        viz = dict(viz or {}, canAreaChart=True)
        url = resolve_url(url_or_result)
        self._esri(url, esri_kind(url), name, True, viz, None, None)
        self._doc["layers"][-1]["viz"]["chartOnly"] = True

    # ---- view ----
    def setCenter(self, lng, lat, zoom=None):
        self._doc["view"] = {"center": [lng, lat], "zoom": zoom} if zoom is not None else {"center": [lng, lat]}

    def setZoom(self, zoom):
        self._cmd("mapSetZoom", zoom)

    def centerObject(self, obj, zoom=None):
        """Center on anything with bounds: a [w, s, e, n] box, GeoJSON (or an
        object with ``__geo_interface__``), a COG (a path or URL, a georest
        source, a list or ``{label: cog}`` dict of them, a Collection), a
        rasterio dataset, or a layer's name. With ``zoom``, center there at
        that zoom; without, fit the bounds."""
        if hasattr(obj, "getInfo"):
            raise NotImplementedError(EE_ONLY.format("centerObject on an Earth Engine object"))
        box = bounds_of(obj, self._doc["layers"])
        if zoom is None:
            self._doc["view"] = {"bounds": box}
        else:
            self._doc["view"] = {"center": [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2], "zoom": int(zoom)}

    def setTitle(self, title):
        self._doc["title"] = str(title)

    setMapTitle = setTitle

    # ---- query and tools ----
    def setQueryWindowMode(self, mode):
        self._cmd("setGlobal", "queryWindowMode", mode)

    def setQueryToInfoWindow(self):
        self.setQueryWindowMode("infoWindow")

    def setQueryToSidePane(self):
        self.setQueryWindowMode("sidePane")

    def setQueryBoxColor(self, color):
        self._cmd("setQueryBoxColor", color)

    def setQueryPrecision(self, chartPrecision=3, chartDecimalProportion=0.25):
        self._cmd("setQueryPrecision", chartPrecision, chartDecimalProportion)

    def turnOnInspector(self):
        self._cmd("turnOnInspector")

    def turnOnUserDefinedAreaCharting(self):
        self._cmd("turnOnUserDefinedAreaCharting")

    def turnOnSelectionAreaCharting(self):
        self._cmd("turnOnSelectionAreaCharting")

    def turnOnAutoAreaCharting(self):
        self._cmd("turnOnAutoAreaCharting")

    def setCanReorderLayers(self, can_reorder=True):
        self._cmd("setProperty", "canReorderLayers", bool(can_reorder))

    def turnOffAllLayers(self):
        self._cmd("turnOffAllLayers")

    def turnOnAllLayers(self):
        self._cmd("turnOnAllLayers")

    # ---- wind: COGs here, Earth Engine in geeViz ----
    def addWindLayer(self, image=None, viz=None, name="Wind", visible=True):
        """Wind from a COG with ``u`` and ``v`` bands in m/s (``viz["bands"]``
        names them otherwise): the speed field and moving particles, as
        geeViz's ``addWindLayer`` draws Earth Engine wind, with the same viz
        keys (``units``, ``min``, ``max``, ``palette``, ``particle*``).
        ``resample`` (``"bilinear"``, the default for wind, ``"nearest"`` or ``"near"``,
        or ``"bicubic"`` / ``"cubic"``) is applied on the server to the file's
        own cells, in the u/v tiles that both the speed colors and the
        particles read, so the two always show the same field; under
        nearest the cells stay sharp. The tiles go as fine as the file's
        cells. Query answers speed, and direction in degrees clockwise from
        north toward where the wind comes from (270 is a west wind), as
        forecasts give it, from the cells' own values."""
        if image is None or classify(image)[0] != "cog":
            raise NotImplementedError(EE_ONLY.format("addWindLayer") + " Here it takes a COG with u and v bands.")
        return cog_layer(self._doc, image, viz, name=name, visible=visible, wind=True)

    def addWindTimeLapse(self, collection=None, viz=None, name="Wind", visible=True):
        """Wind frame by frame from COGs with ``u`` and ``v`` bands: a list, a
        ``{label: cog}`` dict or a georest Collection. See ``addWindLayer``."""
        if collection is None or cog_items(collection) is None:
            raise NotImplementedError(EE_ONLY.format("addWindTimeLapse") + " Here it takes COGs with u and v bands.")
        return cog_layer(self._doc, collection, viz, name=name, visible=visible, timelapse=True, wind=True)

    def addLidarPoints(self, region, viz=None, name="Lidar points", visible=True, start=None, end=None,
                       collection=None):
        """USGS 3DEP lidar's points over ``region``, drawn in WebGL (deck.gl)
        on the map: each view's points are read as the map moves, at a level
        of detail that keeps to ``viz["maxPoints"]`` (default 300,000).

        ``viz``: ``color`` (``"height"``, the default, ``"classification"``
        or ``"intensity"``), ``palette``, ``min`` and ``max`` (for height
        and intensity; default the view's range), ``pointSize`` (pixels,
        default 2) and ``maxPoints``. ``collection`` picks one of
        :func:`georest.lidar.find`'s collections (default the newest);
        ``start``/``end`` limit them by date. For analysis, the same lidar
        as rasters: :func:`georest.lidar.rasters`."""
        from ..lidar import LidarPoints
        return self._lidar(LidarPoints(region, start=start, end=end, collection=collection), dict(viz or {}), name,
                           visible)

    def _lidar(self, src, viz, name, visible):
        """A lidar.points layer of ``src`` (a georest.lidar.LidarPoints),
        its ``color`` and ``show`` checked and another layer resolved to its id."""
        from ._cogroutes import register_lidar
        sid = getattr(src, "_view_id", None) or register_lidar(src)
        src._view_id = sid
        v = {"color": "height", "pointSize": 2, "maxPoints": 300_000, **viz, "collection": src.collection}
        v["color"] = self._lidar_color(v["color"])
        show = v.setdefault("show", "points")
        if show not in ("points", "surface", "ground"):
            raise ValueError(f"show: 'points' (the default), 'surface' (the lidar's surface model: tree tops and "
                             f"roofs, in 3D) or 'ground' (its bare-earth model, in 3D), not {show!r}")
        how = v.get("colorSampling", "smooth")
        if how not in ("smooth", "bilinear", "nearest"):
            raise ValueError("colorSampling (how a color layer's pixels are read for each point): 'smooth' (the "
                             f"default, a 3x3 1-2-1 kernel), 'bilinear' or 'nearest', not {how!r}")
        return add_layer(self._doc, "lidar.points", {"id": sid, "bounds": list(src.bbox)}, viz=v, name=name,
                         visible=visible)

    def _lidar_color(self, color):
        """A lidar layer's ``color``: a point attribute, or another layer on
        this map (the layer addLayer returned, or its name) as ``{"layer": id}``."""
        attributes = {"height": "height", "elevation": "height", "height_above_ground": "height_above_ground",
                      "intensity": "intensity", "classification": "classification"}
        if isinstance(color, str) and color in attributes:
            return attributes[color]
        layers = self._doc["layers"]
        want = color.get("layer", color.get("id")) if isinstance(color, dict) else color
        for lyr in layers:
            if want in (lyr["id"], lyr["name"]) and lyr["type"] != "lidar.points":
                return {"layer": lyr["id"]}
        raise ValueError("color: 'elevation' (the default), 'height_above_ground', 'intensity', 'classification', "
                         f"or a layer already on this map (what addLayer returned, or its name), not {color!r}")

    # ---- Earth Engine only ----

    def setQueryCRS(self, *a, **k):
        raise NotImplementedError(EE_ONLY.format("setQueryCRS"))

    def setQueryScale(self, *a, **k):
        raise NotImplementedError(EE_ONLY.format("setQueryScale"))

    def setQueryTransform(self, *a, **k):
        raise NotImplementedError(EE_ONLY.format("setQueryTransform"))

    # ---- showing it ----
    def setMapsKey(self, key):
        """Your Google Maps key, in place of the one geoView ships with."""
        self._maps_key = key

    def _key(self):
        return self._maps_key or os.environ.get("GOOGLE_MAPS_API_KEY") or None

    def view(self, open_browser=None, open_iframe=None, iframe_height=525):
        """Show the map, in a browser tab, a frame in the notebook, or both.

        With neither argument given, only one opens: a frame in a notebook, the
        browser elsewhere. As in geeViz, setting one (``open_browser=True``)
        opens only that one, turning one off (``open_iframe=False``) opens the
        other, and setting both to True opens both.

        A notebook frame is a self-contained page: the document inline and
        geoView's files from jsDelivr, so it shows on hosted notebooks and in
        saved output. A map with a secured layer needs the local server, which
        holds the token, so it is framed from there instead; so does a map
        with COG layers (their tiles and values come from the server), unless
        the environment variable GEOREST_VIEW_BAKE is set to a tile budget:
        then their tiles are baked into the frame as ``export_html`` bakes
        them, for a notebook run to be published with its maps. The browser
        shows the map from the local server, and view() prints where that
        serves from.

        Returns the local server's page URL, or None when the map was only
        framed inline. Run as a script, the server keeps serving after the
        script ends, until Ctrl+C.

        Args:
            open_browser (bool | None): open the map in the default browser.
                Default None: True outside notebooks, False in them.
            open_iframe (bool | None): show the map in a frame in the
                notebook. Default None: True in notebooks, False elsewhere.
            iframe_height (int): the frame's height in pixels."""
        in_notebook = _in_notebook()
        if open_browser is None and open_iframe is None:
            want_browser, want_frame = not in_notebook, in_notebook
        else:
            want_browser = open_browser if open_browser is not None else not open_iframe
            want_frame = open_iframe if open_iframe is not None else not open_browser
        doc = self.document()
        secured = any((l.get("viz") or {}).get("esri", {}).get("secured") for l in doc["layers"])
        has_cog = any(str(l.get("type", "")).startswith(("cog", "vector", "lidar", "tilearchive"))
                      for l in doc["layers"])
        local = view_assets() == "local"
        bake = _bake_budget()
        # lidar points are read from the server as the view moves; nothing to bake
        bakeable = bake is not None and not any(str(l.get("type", "")).startswith("lidar") for l in doc["layers"])
        inline = want_frame and in_notebook and not secured and (not has_cog or bakeable) and not local
        page = None
        if inline and has_cog:
            try:
                page = self.export_html(tile_budget=bake)
            except ValueError as e:
                # a layer a saved page cannot hold (millions of served features):
                # framed from the local server instead, as a lidar map is
                print("geoView: this map is framed from the local server, not saved in the page: {}".format(e),
                      flush=True)
                inline = False
        if inline:
            base = cdn_base()
            print("geoView files from {}".format(base), flush=True)
            page = page if page is not None else page_html(doc, base, self._key())
            _display_html('<iframe srcdoc="{}" style="width:100%;height:{}px;border:0" allowfullscreen>'
                          '</iframe>'.format(_html.escape(page, quote=True), int(iframe_height)))
            if not want_browser:
                return None
        from ._server import server
        from . import STATIC_DIR
        srv = server()
        srv.maps_key = self._key()
        doc["proxy"] = "/proxy"
        # COG tiles and values come from this server; in Colab the browser
        # reaches it through Colab's port proxy
        base = (_colab_base(srv.port) if in_notebook else None) or srv.base
        if has_cog:
            doc["cog"] = {"base": base}
        url = srv.url_for(doc)
        if base != srv.base:
            url = base + url[len(srv.base):]
        if local and want_frame and in_notebook:
            print("geoView: this georest is a development copy, so the map uses its own viewer files "
                  "(GEOREST_VIEW_ASSETS=cdn uses the released ones)", flush=True)
        print("geoView is serving {} at {}/geoview/".format(STATIC_DIR, srv.base), flush=True)
        print("geoView URL: {}".format(url), flush=True)
        url = _PrintedURL(url)
        if want_frame and not inline:
            _display_frame(url, iframe_height)
        if want_browser:
            webbrowser.open(url)
            if not in_notebook and not _interactive() and not _KEEP_SERVING[0]:
                _KEEP_SERVING[0] = True
                atexit.register(_keep_serving)
        return url

    def export_html(self, filename=None, asset_base=None, title=None, inline=False, tile_budget=None):
        """A page that carries the map: the viewer's files from ``asset_base``
        (default: jsDelivr at this georest release), or the viewer itself
        inline with ``asset_base="inline"`` (about 1.3 MB more, and it draws
        with this copy's viewer whatever is released). Written to
        ``filename`` when given. Secured layers need the local server or the
        geeViz agent.

        COG layers are baked: their tiles go in a ``<name>_tiles/`` folder
        beside ``filename``, or inline as data URIs with ``inline=True`` (and
        always when no filename is given), up to ``tile_budget`` tiles over
        all COG layers (default 4000), from each layer's extent zoom upward.
        The page draws them without the view server; its Query and Chart area
        read the tile colors and say so. Opened from disk, a browser does not
        let a page read pixels from files beside it, so color answers need the
        inline form or the page served over http(s)."""
        doc = self.document()
        if title:
            doc["title"] = title
        if any(str(lay.get("type", "")).startswith(("cog", "vector", "tilearchive")) for lay in doc["layers"]):
            from ._bake import COG_TILE_BUDGET, bake
            doc = bake(doc, filename, inline=inline,
                       tile_budget=COG_TILE_BUDGET if tile_budget is None else int(tile_budget))
        if asset_base == "inline":
            from ._page import self_contained
            html = self_contained(page_html(doc, cdn_base(), self._key()))
        else:
            html = page_html(doc, asset_base or cdn_base(), self._key())
        if filename:
            with open(filename, "w", encoding="utf-8") as f:
                f.write(html)
        return html


_KEEP_SERVING = [False]


def _bake_budget():
    """GEOREST_VIEW_BAKE as a tile budget, or None when it is not set."""
    raw = (os.environ.get("GEOREST_VIEW_BAKE") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"GEOREST_VIEW_BAKE is a number of tiles to bake (such as 300), not {raw!r}.") from None


def _keep_serving():
    """At the end of a script: keep the local server up so the opened page
    can load its map, until Ctrl+C."""
    print("geoView is serving the map. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            _time.sleep(3600)
    except KeyboardInterrupt:
        pass


def _interactive() -> bool:
    """A Python prompt (python -i, the REPL): the process stays up anyway."""
    return bool(getattr(sys, "ps1", None) or sys.flags.interactive)


def _display_html(markup):
    # published as text/html directly: IPython's HTML() warns about markup
    # that is one <iframe>, and the warning would show under every map
    from IPython.display import display
    display({"text/html": markup}, raw=True)


def _colab_base(port):
    """The URL Colab's port proxy gives the local server, or None outside
    Colab."""
    try:
        from google.colab.output import eval_js
    except ImportError:
        return None
    try:
        return str(eval_js(f"google.colab.kernel.proxyPort({int(port)})")).rstrip("/")
    except Exception:
        return None


def _display_frame(url, height):
    from IPython.display import IFrame, display
    display(IFrame(url, width="100%", height=height))


def _in_notebook() -> bool:
    try:
        from IPython import get_ipython
    except ImportError:
        return False
    ip = get_ipython()
    return bool(ip) and getattr(ip, "kernel", None) is not None


__all__ = ["mapper", "cog_layer", "cog_items", "bounds_of", "with_maps_key", "cdn_base", "esri_layer", "esri_time_span", "esri_default_name", "esri_kind"]
