"""Tile services that describe themselves: the colors, classes and values a
tile service publishes, as the viz keys georest's map uses.

A tile is a picture, so a map can only say what its colors mean when the
service says so. Some services do:

- NASA's Global Imagery Browse Services (GIBS) link each layer's colormap
  from their WMTS capabilities: class names and colors for a classified
  product, value ranges for a continuous one, plus the deepest tile level
  and the dates there are tiles for.
- Any other OGC WMTS that links a colormap the same way (give its
  capabilities URL as ``viz["capabilities"]``).
- ArcGIS tile caches (``.../MapServer/tile/{z}/{y}/{x}`` and
  ``.../ImageServer/tile/{z}/{y}/{x}``) publish a legend (each class's
  label and swatch) and their deepest level.

OGC map services become tile templates the map draws:

- :func:`wms`: a WMS layer as one GetMap image per map tile, through a
  template with ``{bbox-epsg-3857}`` (the viewer fills each tile's box). A
  WMS legend graphic is a picture, not data, so no classes are read from it.
- :func:`wmts`: a WMTS layer (REST or KVP) on its Web Mercator tile matrix
  set, with the colormap its capabilities link, as for GIBS.
- :func:`ogc_tiles`: an OGC API Tiles tileset (or its list of tilesets, or a
  tile template) as its XYZ template.

A tile layer's colors are the service's. To color gray tiles (night lights,
a hillshade) with a ramp of your own, :func:`brightness` reads them as data,
which the map colors like a COG.

``Map.addLayer(url, {"autoViz": True})`` (and ``addTileLayer`` and
``addTimeLapse``) uses :func:`autoviz`, so the legend, Query and Chart area
work with nothing written by hand::

    from georest import tiles
    from georest.view import Map

    template, viz = tiles.gibs("MODIS_Terra_L3_NDVI_Monthly", start="2024-01-01", end="2024-12-31")
    Map.addTimeLapse(template, {**viz, "canAreaChart": True})

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import io
import json
import math
import os
import pathlib
import re
import time
import urllib.parse
import warnings
import xml.etree.ElementTree as ET
from typing import Any

from .cloud._http import CloudError, _request

__all__ = ["describe", "autoviz", "brightness", "gibs", "gibs_layers", "wms", "wms_layers", "wmts", "wmts_layers", "ogc_tiles",
           "clear_cache", "CloudError", "GIBS"]

#: NASA GIBS's WMTS endpoints: {projection}/{set}/ (set "best", "std", "nrt" or "all")
GIBS = "https://gibs.earthdata.nasa.gov/wmts/{projection}/{set}/"

#: how long metadata read from a service is kept on disk, in seconds
CACHE_SECONDS = 24 * 3600

_OWS = "{http://www.opengis.net/ows/1.1}"
_WMTS = "{http://www.opengis.net/wmts/1.0}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_MEMO: dict[str, bytes] = {}

# the viz keys autoViz may fill
_KEYS = ("classLegendDict", "palette", "min", "max", "units", "colorValues", "maxZoom", "name", "times")


# --------------------------------------------------------------------------
# Fetching, cached for the process and on disk for a day
# --------------------------------------------------------------------------

def _fetch(url: str) -> bytes:
    return _request(url, headers={"Accept": "*/*"})


def _cache_dir() -> pathlib.Path:
    root = os.environ.get("GEOREST_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "georest")
    return pathlib.Path(root) / "tiles"


def clear_cache() -> None:
    """Forget metadata read in this process (the files on disk expire by themselves)."""
    _MEMO.clear()


def _read(url: str) -> bytes:
    if url in _MEMO:
        return _MEMO[url]
    path = _cache_dir() / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".bin")
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_SECONDS:
        body = path.read_bytes()
    else:
        body = _fetch(url)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_bytes(body)
            os.replace(part, path)
        except OSError:
            pass  # a read-only cache folder costs a refetch, nothing else
    _MEMO[url] = body
    return body


def _xml(url: str) -> ET.Element:
    return ET.fromstring(_read(url))


def _json(url: str) -> dict:
    body = json.loads(_read(url).decode("utf-8", errors="replace"))
    if isinstance(body, dict) and "error" in body:
        e = body["error"] or {}
        raise CloudError(f"{url} answered with an error: {e.get('code', '')} {e.get('message', '')}".strip())
    return body


# --------------------------------------------------------------------------
# Colors and times
# --------------------------------------------------------------------------

def _hex(rgb: str) -> str:
    return "".join(f"{int(float(v)):02x}" for v in str(rgb).split(",")[:3])


def _number(text: str | None) -> float | None:
    """A number, bare ("1") or alone in brackets ("[1]", as GIBS writes some
    colormaps' values)."""
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    try:
        return float(str(text).strip().strip("[]()"))
    except (TypeError, ValueError):
        return None


def _range(text: str | None) -> tuple[float, float] | None:
    """(low, high) of a GIBS value range such as "[0.0051,0.0101)"."""
    if not text:
        return None
    parts = str(text).strip().strip("[]()").split(",")
    if len(parts) != 2:
        return None
    low, high = _number(parts[0]), _number(parts[1])
    if low is None or high is None:
        return None
    return low, high


def _label_number(text: str | None) -> float | None:
    """The number a legend's end label gives: "1.0", or an open end such as
    "< 200.0" or "≥ 350.0" (GIBS's labels for the bins that catch everything
    below and above the ramp, whose own edges are not the ramp's range)."""
    if text is None:
        return None
    v = _number(text)
    if v is not None:
        return v
    m = re.fullmatch(r"\s*(?:<|>|≤|≥|<=|>=)?\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*[^\d\s]*\s*", str(text))
    return float(m.group(1)) if m else None


def _plain(v: float) -> float | int:
    return int(v) if float(v).is_integer() else v


def _colormap(url: str) -> dict:
    """The viz keys a GIBS colormap file (v1.3) gives."""
    root = _xml(url)
    out: dict[str, Any] = {}
    values: list[list] = []
    # classes, and the colors of their entries: the legend when the colormap
    # has no ramp; with a ramp (snow cover in percent, with cloud and night as
    # flags) they are no data, so the ramp is the legend and Chart area's mean
    classes: dict[str, str] = {}
    class_colors: list[str] = []
    for cmap in root.iter("ColorMap"):
        entries = list(cmap.iter("ColorMapEntry"))
        legend = cmap.find("Legend")
        if all(e.get("nodata") == "true" for e in entries):
            values += [[_hex(e.get("rgb")), None] for e in entries]
            continue
        if cmap.get("units"):
            out["units"] = cmap.get("units")
        kind = legend.get("type") if legend is not None else "continuous"
        if kind == "classification":
            for le in legend.iter("LegendEntry"):
                name = le.get("tooltip") or le.get("label") or le.get("id")
                classes[str(name)] = _hex(le.get("rgb"))
            class_colors += [_hex(e.get("rgb")) for e in entries if e.get("nodata") != "true"]
            values += [[_hex(e.get("rgb")), None] for e in entries if e.get("nodata") == "true"]
            continue
        shown = [e for e in entries if e.get("transparent") != "true" and e.get("nodata") != "true"]
        palette, lows, highs = [], [], []
        for e in shown:
            color = _hex(e.get("rgb"))
            palette.append(color)
            r = _range(e.get("value")) or _range(e.get("sourceValue"))
            if r is None:
                v = _number(e.get("value") or e.get("sourceValue"))
                if v is not None:
                    values.append([color, _plain(v)])
                    lows.append(v)
                    highs.append(v)
            else:
                values.append([color, _plain(r[0]), _plain(r[1])])
                lows.append(r[0])
                highs.append(r[1])
        values += [[_hex(e.get("rgb")), None] for e in entries if e.get("nodata") == "true"]
        if not palette:
            continue
        out["palette"] = palette
        low = _label_number(legend.get("minLabel")) if legend is not None else None
        high = _label_number(legend.get("maxLabel")) if legend is not None else None
        low = low if low is not None else (min(lows) if lows else None)
        high = high if high is not None else (max(highs) if highs else None)
        if low is not None and high is not None:
            out["min"], out["max"] = _plain(low), _plain(high)
    if classes and "palette" in out:
        values += [[c, None] for c in dict.fromkeys(class_colors)]
    elif classes:
        out["classLegendDict"] = classes
    if values:
        out["colorValues"] = values
    return out


_PERIOD = re.compile(r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _parse_time(text: str) -> _dt.datetime:
    return _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _step(t: _dt.datetime, years: int, months: int, delta: _dt.timedelta) -> _dt.datetime:
    if years or months:
        m = t.month - 1 + months + 12 * years
        y, m = t.year + m // 12, m % 12 + 1
        t = t.replace(year=y, month=m)
    return t + delta


def _times(values: list[str]) -> list[str]:
    """Every time a WMTS time dimension lists ("start/end/period" intervals
    or single times), in order."""
    out: list[str] = []
    for value in values:
        for part in str(value).split(","):
            part = part.strip()
            if not part:
                continue
            bits = part.split("/")
            if len(bits) != 3:
                out.append(part)
                continue
            start, end, period = bits
            m = _PERIOD.match(period)
            if not m:
                out += [start, end]
                continue
            y, mo, d, h, mi, s = (int(g or 0) for g in m.groups())
            delta = _dt.timedelta(days=d, hours=h, minutes=mi, seconds=s)
            daily = "T" not in start
            t, stop = _parse_time(start), _parse_time(end)
            while t <= stop:
                out.append(t.date().isoformat() if daily else t.isoformat().replace("+00:00", "Z"))
                t = _step(t, y, mo, delta)
    return out


# --------------------------------------------------------------------------
# WMTS (GIBS and others that link a colormap)
# --------------------------------------------------------------------------

def _gibs_root(url: str) -> str | None:
    u = urllib.parse.urlsplit(url)
    if u.netloc.lower() != "gibs.earthdata.nasa.gov":
        return None
    parts = u.path.strip("/").split("/")
    if len(parts) < 3 or parts[0] != "wmts":
        return None
    return f"{u.scheme}://{u.netloc}/wmts/{parts[1]}/{parts[2]}/"


def _kvp(url: str) -> dict:
    """A URL's query parameters, names upper-cased."""
    return {k.upper(): v for k, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query,
                                                            keep_blank_values=True)}


#: parameters an OGC request URL carries for the request itself (dropped
#: when the capabilities address is made from a service or GetTile URL)
_OGC_PARAMS = {"SERVICE", "REQUEST", "VERSION", "LAYER", "LAYERS", "STYLE", "STYLES", "TILEMATRIXSET",
               "TILEMATRIX", "TILEROW", "TILECOL", "FORMAT", "CRS", "SRS", "BBOX", "WIDTH", "HEIGHT",
               "TRANSPARENT", "TIME", "F"}


def _service_url(url: str, service: str) -> str:
    """The GetCapabilities address of an OGC service from any of its URLs:
    the URL itself when it asks for capabilities (or is an .xml document),
    else its address and own parameters (a MapServer ``map=``) with
    ``SERVICE=<service>&REQUEST=GetCapabilities``."""
    u = urllib.parse.urlsplit(url)
    q = _kvp(url)
    if q.get("REQUEST", "").lower() == "getcapabilities" or u.path.lower().endswith(".xml"):
        return url
    keep = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)
            if k.upper() not in _OGC_PARAMS]
    query = "".join(f"{k}={v}&" for k, v in keep)
    base = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, "", ""))
    return f"{base}?{query}SERVICE={service}&REQUEST=GetCapabilities"


def _capabilities_url(url: str, viz: dict | None) -> str | None:
    given = (viz or {}).get("capabilities")
    if given:
        return str(given)
    root = _gibs_root(url)
    if root:
        return root + "1.0.0/WMTSCapabilities.xml"
    q = _kvp(url)
    if q.get("SERVICE", "").upper() == "WMTS" and q.get("REQUEST", "").lower() == "gettile":
        return _service_url(url, "WMTS")
    return None


def _prefix(template: str) -> str:
    return template.split("{", 1)[0]


def _layers(capabilities: str) -> list[ET.Element]:
    root = _xml(capabilities)
    contents = root.find(_WMTS + "Contents")
    return list(contents.findall(_WMTS + "Layer")) if contents is not None else []


def _layer_id(layer: ET.Element) -> str:
    return (layer.findtext(_OWS + "Identifier") or "").strip()


def _templates(layer: ET.Element) -> list[str]:
    return [r.get("template") for r in layer.findall(_WMTS + "ResourceURL")
            if r.get("resourceType", "tile") == "tile" and r.get("template")]


def _find_layer(capabilities: str, url: str) -> ET.Element | None:
    named = _kvp(url).get("LAYER")
    if named and _kvp(url).get("REQUEST", "").lower() == "gettile":
        return next((lay for lay in _layers(capabilities) if _layer_id(lay) == named), None)
    best, best_len = None, 0
    for layer in _layers(capabilities):
        for t in _templates(layer):
            p = _prefix(t)
            if url.startswith(p) and len(p) > best_len:
                best, best_len = layer, len(p)
    return best


def _wmts_viz(layer: ET.Element) -> dict:
    out: dict[str, Any] = {}
    title = layer.findtext(_OWS + "Title")
    if title:
        out["name"] = title.strip()
    links = {}
    for md in layer.findall(_OWS + "Metadata"):
        role = md.get(_XLINK + "role") or ""
        href = md.get(_XLINK + "href")
        if href and "colormap" in role:
            links[role] = href
    href = next((h for r, h in links.items() if r.rstrip("/").endswith("1.3")), None) or next(iter(links.values()),
                                                                                              None)
    if href:
        out.update(_colormap(href))
    tms = layer.findtext(_WMTS + "TileMatrixSetLink/" + _WMTS + "TileMatrixSet") or ""
    m = re.search(r"Level(\d+)$", tms.strip())
    if m:
        out["maxZoom"] = int(m.group(1))
    for dim in layer.findall(_WMTS + "Dimension"):
        if (dim.findtext(_OWS + "Identifier") or "").strip().lower() == "time":
            out["times"] = _times([v.text or "" for v in dim.findall(_WMTS + "Value")])
    if not (out.get("classLegendDict") or out.get("palette")):
        # no colors to read: the legend picture of its default style, when it links one
        styles = layer.findall(_WMTS + "Style")
        style = next((st for st in styles if st.get("isDefault") == "true"), styles[0] if styles else None)
        legend = style.find(_WMTS + "LegendURL") if style is not None else None
        if legend is not None:
            out.update(_picture(legend.get(_XLINK + "href"), out.get("name") or _layer_id(layer)))
    return out


def _wmts(url: str, viz: dict | None) -> dict | None:
    caps = _capabilities_url(url, viz)
    if not caps:
        return None
    layer = _find_layer(caps, url)
    if layer is None:
        path = urllib.parse.urlsplit(url).path
        raise ValueError(f"The service's capabilities ({caps}) list no layer at {path}: check the layer name in "
                         f"the tile URL ({url}).")
    return _wmts_viz(layer)


def gibs_layers(projection: str = "epsg3857", set: str = "best") -> list[dict]:
    """Every GIBS layer in a projection: ``{"id", "title", "template"}``."""
    caps = GIBS.format(projection=projection, set=set) + "1.0.0/WMTSCapabilities.xml"
    out = []
    for layer in _layers(caps):
        ts = _templates(layer)
        out.append({"id": _layer_id(layer), "title": (layer.findtext(_OWS + "Title") or "").strip(),
                    "template": _xyz(ts[0], layer) if ts else None})
    return out


def _xyz(template: str, layer: ET.Element) -> str:
    """A WMTS REST template as an XYZ template with {time}."""
    tms = (layer.findtext(_WMTS + "TileMatrixSetLink/" + _WMTS + "TileMatrixSet") or "").strip()
    return (template.replace("{Time}", "{time}").replace("{TileMatrixSet}", tms).replace("{TileMatrix}", "{z}")
            .replace("{TileRow}", "{y}").replace("{TileCol}", "{x}").replace("{Style}", "default"))


def gibs(layer: str, projection: str = "epsg3857", *, set: str = "best", start: Any = None,
         end: Any = None) -> tuple[str, dict]:
    """A GIBS layer by name: its tile template (with ``{time}`` when the
    layer has dates) and its viz (legend or color ramp, ``colorValues``,
    ``maxZoom``, ``name``, and ``times`` between ``start`` and ``end``, all
    of them without either).

    ``Map.addTimeLapse(template, viz)`` plays it; ``Map.addLayer`` takes one
    date: ``template.replace("{time}", "2024-07-01")``. ``gibs_layers()``
    lists the names."""
    caps = GIBS.format(projection=projection, set=set) + "1.0.0/WMTSCapabilities.xml"
    for el in _layers(caps):
        if _layer_id(el) == layer:
            ts = _templates(el)
            if not ts:
                raise ValueError(f"GIBS lists {layer} with no tile URL.")
            viz = _wmts_viz(el)
            times = viz.get("times")
            if times is not None:
                lo = str(start)[:10] if start is not None else None
                hi = str(end)[:10] if end is not None else None
                viz["times"] = [t for t in times if (lo is None or t[:10] >= lo) and (hi is None or t[:10] <= hi)]
                if not viz["times"]:
                    raise ValueError(f"{layer} has no tiles between {start} and {end}; it has {times[0]} to "
                                     f"{times[-1]}.")
            return _xyz(ts[0], el), viz
    raise ValueError(f"GIBS ({projection}, {set}) has no layer {layer!r}; tiles.gibs_layers() lists them.")


# --------------------------------------------------------------------------
# ArcGIS tile caches
# --------------------------------------------------------------------------

_ARCGIS = re.compile(r"^(.*?/(?:MapServer|ImageServer))/tile/", re.I)


def _swatch_color(data: str) -> str | None:
    """The fill color of a legend swatch (a base64 PNG): its most common
    opaque color, so a thin outline does not count."""
    import base64

    from PIL import Image
    try:
        img = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGBA")
    except Exception:  # noqa: BLE001 - an unreadable swatch is a class without a color
        return None
    counts = [(n, c) for n, c in img.getcolors(img.width * img.height) or [] if c[3] >= 128]
    if not counts:
        return None
    r, g, b, _ = max(counts)[1]
    return f"{r:02x}{g:02x}{b:02x}"


def _arcgis(url: str) -> dict | None:
    m = _ARCGIS.match(url)
    if not m:
        return None
    service = m.group(1)
    info = _json(service + "?f=json")
    out: dict[str, Any] = {}
    name = info.get("mapName") if info.get("mapName") not in (None, "", "Layers", "Map") else None
    out["name"] = name or info.get("name") or service.rstrip("/").split("/")[-2]
    if info.get("maxLOD") is not None:
        out["maxZoom"] = int(info["maxLOD"])
    else:
        lods = (info.get("tileInfo") or {}).get("lods") or []
        if lods:
            out["maxZoom"] = int(max(lod.get("level", 0) for lod in lods))
    legend = _json(service + "/legend?f=json")
    layers = legend.get("layers") or []
    classes: dict[str, str] = {}
    for lyr in layers:
        for entry in lyr.get("legend") or []:
            color = _swatch_color(entry.get("imageData") or "")
            if color is None:
                continue
            label = str(entry.get("label") or lyr.get("layerName") or "").strip()
            if len(layers) > 1:
                label = f"{lyr.get('layerName')}: {label}" if label else str(lyr.get("layerName"))
            classes[label] = color
    if classes:
        out["classLegendDict"] = classes
    return out


# --------------------------------------------------------------------------
# WMS: one GetMap image per map tile
# --------------------------------------------------------------------------

#: Web Mercator's codes, in the order georest asks for them
_MERCATOR = ("EPSG:3857", "EPSG:900913", "EPSG:102100", "EPSG:3785")
#: the scale denominator of Web Mercator's zoom 0 for 256 pixel tiles (OGC's WebMercatorQuad)
_Z0_SCALE = 559082264.0287178
_HALF = 20037508.342789244


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in el if _local(c.tag) == name), None)


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _text(el: ET.Element | None, name: str) -> str:
    c = _child(el, name) if el is not None else None
    return (c.text or "").strip() if c is not None and c.text else ""


def _href(el: ET.Element | None) -> str | None:
    if el is None:
        return None
    for k, v in el.attrib.items():
        if _local(k) == "href":
            return v
    return None


def _wms_layers(root: ET.Element) -> list[tuple[ET.Element, set]]:
    """Every named WMS layer with the coordinate systems it offers (its own
    and those its parents give it)."""
    out = []

    def walk(el, crs):
        here = crs | {(c.text or "").strip().upper() for c in el if _local(c.tag) in ("CRS", "SRS") and c.text}
        if _text(el, "Name"):
            out.append((el, here))
        for c in _children(el, "Layer"):
            walk(c, here)

    cap = _child(root, "Capability")
    for top in _children(cap, "Layer") if cap is not None else []:
        walk(top, set())
    return out


def wms_layers(url: str) -> list[str]:
    """The names of a WMS service's layers (``url``: its address or its
    GetCapabilities URL)."""
    return [_text(el, "Name") for el, _ in _wms_layers(_xml(_service_url(url, "WMS")))]


def _join(href: str, params: list[tuple[str, str]]) -> str:
    """``href`` with parameters added; braces stay as they are (the viewer
    fills them)."""
    base = href.rstrip("?&")
    # a parameter the address already gives (SERVICE=WMS) is not given twice
    have = {k.upper() for k, _ in urllib.parse.parse_qsl(urllib.parse.urlsplit(base).query, keep_blank_values=True)}
    params = [(k, v) for k, v in params if k.upper() not in have]
    sep = "&" if "?" in base else "?"
    return base + sep + "&".join(f"{k}={v}" for k, v in params)


def _picture(url: str | None, title: str) -> dict:
    """A legend picture the service draws, as the viewer shows one: inline
    (a data: URL), or {} when there is none to read."""
    if not url:
        return {}
    try:
        data = _read(url)
    except (CloudError, OSError, ValueError):
        return {}
    kinds = {b"\x89PNG\r\n\x1a\n": "png", b"GIF8": "gif", b"\xff\xd8\xff": "jpeg"}
    kind = next((k for magic, k in kinds.items() if data.startswith(magic)), None)
    if kind is None:
        return {}
    import base64
    return {"legend": {"type": "picture", "title": title,
                       "src": f"data:image/{kind};base64," + base64.b64encode(data).decode()}}


def _hexcolor(c) -> str | None:
    h = str(c or "").strip().lstrip("#").lower()
    return h if re.fullmatch(r"[0-9a-f]{6}", h) else None


def _geoserver_legend(doc: dict) -> dict:
    """The viz keys GeoServer's JSON legend (GetLegendGraphic,
    FORMAT=application/json) gives: a raster colormap's classes and each
    class color's value (type "values" or "intervals"), or its ramp; a
    vector style's rules as classes."""
    out: dict[str, Any] = {}
    classes: dict[str, str] = {}
    values: list[list] = []
    for lyr in doc.get("Legend") or []:
        for rule in lyr.get("rules") or []:
            for sym in rule.get("symbolizers") or []:
                raster = sym.get("Raster")
                if raster:
                    cmap = raster.get("colormap") or {}
                    entries = [e for e in cmap.get("entries") or [] if _hexcolor(e.get("color"))
                               and float(e.get("opacity", 1) or 0) > 0]
                    kind = str(cmap.get("type") or "ramp").lower()
                    if kind == "ramp":
                        nums = [_number(e.get("quantity")) for e in entries]
                        if entries and None not in nums:
                            out["palette"] = [_hexcolor(e["color"]) for e in entries]
                            out["min"], out["max"] = _plain(min(nums)), _plain(max(nums))
                        continue
                    low = None
                    for e in entries:
                        color, q = _hexcolor(e["color"]), _number(e.get("quantity"))
                        classes[str(e.get("label") or e.get("quantity"))] = color
                        if q is not None:
                            values.append([color, _plain(q)] if kind == "values" or low is None
                                          else [color, _plain(low), _plain(q)])
                        low = q
                    continue
                for key in ("Polygon", "Line", "Point"):
                    part = sym.get(key)
                    if not part:
                        continue
                    color = _hexcolor(part.get("fill") or part.get("stroke")
                                      or ((part.get("graphics") or [{}])[0] or {}).get("fill"))
                    label = rule.get("title") or rule.get("name")
                    if color and label:
                        classes.setdefault(str(label), color)
                    break
    if classes:
        out["classLegendDict"] = classes
    if values:
        out["colorValues"] = values
    return out


def _wms_legend(href: str, name: str, title: str, legend_url: str | None) -> dict:
    """What a WMS tells about one layer's colors: classes or a ramp from
    GeoServer's JSON legend, else the legend picture it draws (its
    capabilities' LegendURL, or GetLegendGraphic)."""
    ask = [("SERVICE", "WMS"), ("VERSION", "1.1.1"), ("REQUEST", "GetLegendGraphic"), ("LAYER", _quote(name))]
    try:
        found = _geoserver_legend(json.loads(_read(_join(href, ask + [("FORMAT", "application/json")]))))
        if found:
            return found
    except (CloudError, OSError, ValueError, AttributeError, TypeError):
        pass
    return (_picture(legend_url, title)
            or _picture(_join(href, ask + [("FORMAT", "image/png")]), title))


def _quote(v: str) -> str:
    return urllib.parse.quote(str(v), safe=":,/")


def wms(url: str, layers: Any, *, styles: Any = "", format: str | None = None, transparent: bool = True,
        version: str | None = None) -> tuple[str, dict]:
    """A WMS layer as a tile template: one GetMap image per map tile in Web
    Mercator, with ``{bbox-epsg-3857}`` where each tile's box goes (the
    viewer fills it). ``url`` is the service's address or GetCapabilities
    URL; ``layers`` one name, a comma-separated string or a list (drawn in
    one image). Returns ``(template, viz)``, the viz with the layers' titles
    (``name``).

    The capabilities give the version, the GetMap address, the image
    format (PNG unless ``format`` is given) and the Web Mercator code the
    service knows. For one layer, the viz also has its legend: from
    GeoServer's JSON legend, its classes (``classLegendDict``) and each
    class color's value (``colorValues``, for Query and Chart area), or its
    color ramp; else the legend picture the service draws (``legend``,
    shown as it is; give ``classLegendDict`` for Query and Chart area by
    class). Raises ``ValueError`` naming the service's layers when one is
    not there, and when the service does not draw in Web Mercator."""
    caps = _service_url(url, "WMS")
    root = _xml(caps)
    names = [n.strip() for n in (layers.split(",") if isinstance(layers, str) else list(layers or [])) if str(n).strip()]
    if not names:
        raise ValueError("Name the WMS layer (or layers) to draw.")
    found = {_text(el, "Name"): (el, crs) for el, crs in _wms_layers(root)}
    missing = [n for n in names if n not in found]
    if missing:
        raise ValueError(f"{caps} has no layer {', '.join(missing)}; its layers are {', '.join(found)}.")
    offered = set.intersection(*(found[n][1] for n in names))
    crs = next((c for c in _MERCATOR if c in offered), None)
    if crs is None:
        raise ValueError(f"{', '.join(names)} at {caps} is not offered in Web Mercator ({', '.join(_MERCATOR)}), "
                         "which the map draws in; it offers " + (", ".join(sorted(offered)) or "none") + ".")
    v = version or root.get("version") or "1.3.0"
    capability = _child(root, "Capability")
    request = _child(capability if capability is not None else root, "Request")
    getmap = _child(request, "GetMap") if request is not None else None
    formats = [(f.text or "").strip() for f in _children(getmap, "Format")] if getmap is not None else []
    fmt = format or ("image/png" if "image/png" in formats or not formats else formats[0])
    online = None
    if getmap is not None:
        for el in getmap.iter():
            if _local(el.tag) == "Get":
                online = _href(_child(el, "OnlineResource"))
                break
    href = online or caps.split("?", 1)[0]
    style = styles if isinstance(styles, str) else ",".join(str(x) for x in styles)
    params = [("SERVICE", "WMS"), ("VERSION", v), ("REQUEST", "GetMap"), ("LAYERS", ",".join(_quote(n) for n in names)),
              ("STYLES", _quote(style)), ("CRS" if v >= "1.3" else "SRS", crs), ("BBOX", "{bbox-epsg-3857}"),
              ("WIDTH", "256"), ("HEIGHT", "256"), ("FORMAT", _quote(fmt))]
    if transparent:
        params.append(("TRANSPARENT", "TRUE"))
    titles = [_text(found[n][0], "Title") or n for n in names]
    viz: dict[str, Any] = {"name": ", ".join(titles)}
    if len(names) == 1:
        legend_url = None
        for el in found[names[0]][0].iter():
            if _local(el.tag) == "LegendURL":
                legend_url = _href(_child(el, "OnlineResource"))
                break
        viz.update(_wms_legend(href, names[0], titles[0], legend_url))
    return _join(href, params), viz


# --------------------------------------------------------------------------
# WMTS on its Web Mercator tile matrix set (REST or KVP)
# --------------------------------------------------------------------------

def wmts_layers(url: str) -> list[dict]:
    """A WMTS service's layers: ``{"id", "title"}`` (``url``: its address,
    capabilities document or a GetTile URL)."""
    return [{"id": _layer_id(lay), "title": (lay.findtext(_OWS + "Title") or "").strip()}
            for lay in _layers(_service_url(url, "WMTS"))]


def _mercator_matrices(tms: ET.Element) -> dict | None:
    """{zoom: matrix identifier} when a tile matrix set is Web Mercator in
    256 pixel tiles from the usual corner, else None."""
    crs = (tms.findtext(_OWS + "SupportedCRS") or "").strip()
    if not re.search(r"(3857|900913|102100|3785)$", crs):
        return None
    out = {}
    for m in tms.findall(_WMTS + "TileMatrix"):
        scale = _number(m.findtext(_WMTS + "ScaleDenominator"))
        width = _number(m.findtext(_WMTS + "TileWidth"))
        corner = (m.findtext(_WMTS + "TopLeftCorner") or "").split()
        if not scale or width != 256 or len(corner) != 2:
            return None
        x0, y0 = (_number(c) for c in corner)
        if x0 is None or y0 is None or abs(x0 + _HALF) > 1 or abs(y0 - _HALF) > 1:
            return None
        z = math.log2(_Z0_SCALE / scale)
        if abs(z - round(z)) > 0.01:
            return None
        out[int(round(z))] = (m.findtext(_OWS + "Identifier") or "").strip()
    return out or None


def _matrix_token(matrices: dict) -> str | None:
    """The TileMatrix value with {z} in it: "{z}" when the matrices are
    named by their zoom, "<prefix>{z}" when every name is a prefix and its
    zoom; None when the names follow no such rule."""
    prefixes = {ident[: -len(str(z))] for z, ident in matrices.items() if ident.endswith(str(z))}
    if len(prefixes) == 1 and all(ident.endswith(str(z)) for z, ident in matrices.items()):
        return prefixes.pop() + "{z}"
    return None


def wmts(url: str, layer: Any, *, style: str | None = None, format: str | None = None,
         tile_matrix_set: str | None = None) -> tuple[str, dict]:
    """A WMTS layer as a tile template on its Web Mercator tile matrix set:
    the layer's REST template where it publishes one, else a KVP GetTile
    URL. ``url`` is the service's address, its capabilities document or a
    GetTile URL; ``layer`` the layer's identifier. Returns ``(template,
    viz)``: the viz has the layer's title (``name``), deepest level
    (``maxZoom``), dates (``times``; the template then has ``{time}``) and
    the legend or color ramp of a colormap the capabilities link, as for
    GIBS (see :func:`describe`).

    Raises ``ValueError`` naming the layers when ``layer`` is not one, and
    when the layer has no Web Mercator tile matrix set in 256 pixel tiles."""
    caps = _service_url(url, "WMTS")
    layer = layer if isinstance(layer, str) else ",".join(map(str, layer))
    layers = _layers(caps)
    el = next((lay for lay in layers if _layer_id(lay) == layer), None)
    if el is None:
        raise ValueError(f"{caps} has no layer {layer!r}; its layers are "
                         f"{', '.join(_layer_id(lay) for lay in layers)}.")
    root = _xml(caps)
    contents = root.find(_WMTS + "Contents")
    sets = {(t.findtext(_OWS + "Identifier") or "").strip(): t
            for t in (contents.findall(_WMTS + "TileMatrixSet") if contents is not None else [])}
    linked = [(lk.findtext(_WMTS + "TileMatrixSet") or "").strip() for lk in el.findall(_WMTS + "TileMatrixSetLink")]
    chosen = None
    for name in ([tile_matrix_set] if tile_matrix_set else linked):
        if name in sets:
            matrices = _mercator_matrices(sets[name])
            token = _matrix_token(matrices) if matrices else None
            if token:
                chosen = (name, matrices, token)
                break
    if chosen is None:
        raise ValueError(f"{layer} at {caps} has no Web Mercator tile matrix set in 256 pixel tiles (it has "
                         f"{', '.join(linked) or 'none'}), so the map cannot draw its tiles. Give "
                         "tile_matrix_set= if one of them is, or use the service's WMS.")
    tms, matrices, token = chosen
    styles = el.findall(_WMTS + "Style")
    default = next((st for st in styles if st.get("isDefault") == "true"), styles[0] if styles else None)
    style = style or ((default.findtext(_OWS + "Identifier") or "default").strip() if default is not None
                      else "default")
    formats = [(f.text or "").strip() for f in el.findall(_WMTS + "Format")]
    fmt = format or ("image/png" if "image/png" in formats or not formats else formats[0])
    dims = {}
    for dim in el.findall(_WMTS + "Dimension"):
        ident = (dim.findtext(_OWS + "Identifier") or "").strip()
        dims[ident] = "{time}" if ident.lower() == "time" else (dim.findtext(_WMTS + "Default") or "").strip()
    rest = [r for r in el.findall(_WMTS + "ResourceURL")
            if r.get("resourceType", "tile") == "tile" and r.get("template")]
    rest = sorted(rest, key=lambda r: r.get("format") != fmt)
    if rest:
        template = rest[0].get("template")
        for ident, value in dims.items():
            template = template.replace("{" + ident + "}", value)
        template = (template.replace("{Style}", style).replace("{TileMatrixSet}", tms)
                    .replace("{TileMatrix}", token).replace("{TileRow}", "{y}").replace("{TileCol}", "{x}"))
    else:
        href = None
        meta = root.find(_OWS + "OperationsMetadata")
        for op in meta.findall(_OWS + "Operation") if meta is not None else []:
            if op.get("name") == "GetTile":
                get = op.find(f"{_OWS}DCP/{_OWS}HTTP/{_OWS}Get")
                href = _href(get)
        href = href or caps.split("?", 1)[0]
        params = [("SERVICE", "WMTS"), ("REQUEST", "GetTile"), ("VERSION", "1.0.0"), ("LAYER", _quote(layer)),
                  ("STYLE", _quote(style)), ("TILEMATRIXSET", _quote(tms)), ("TILEMATRIX", token),
                  ("TILEROW", "{y}"), ("TILECOL", "{x}"), ("FORMAT", _quote(fmt))]
        params += [(ident, value) for ident, value in dims.items() if value]
        template = _join(href, params)
    viz = _wmts_viz(el)
    viz["maxZoom"] = max(matrices)
    return template, viz


# --------------------------------------------------------------------------
# OGC API Tiles
# --------------------------------------------------------------------------

_OGC_TOKENS = {"{tileMatrix}": "{z}", "{tileRow}": "{y}", "{tileCol}": "{x}"}
_IMAGE_ORDER = ("image/png", "image/jpeg", "image/webp")


def _ogc_template(template: str) -> str:
    for k, v in _OGC_TOKENS.items():
        template = template.replace(k, v)
    return template


def _ogc_json(url: str) -> dict:
    base = url.split("#", 1)[0]
    q = _kvp(base)
    ask = base if q.get("F") else base + ("&" if "?" in base else "?") + "f=json"
    return _json(ask)


def ogc_tiles(url: str) -> tuple[str, dict]:
    """An OGC API Tiles map as an XYZ template: a tile template
    (``{tileMatrix}/{tileRow}/{tileCol}``) is rewritten without a request;
    a tileset (``.../tiles/WebMercatorQuad``) gives its template, title
    (``name``) and deepest level (``maxZoom``); a list of tilesets
    (``.../map/tiles``) is followed to its WebMercatorQuad one.

    Raises ``ValueError`` for vector tiles (read the collection's features
    from its OGC API Features ``/items`` instead) and for a tileset in a
    tile matrix set the map does not draw in."""
    if all(t in url for t in _OGC_TOKENS):
        return _ogc_template(url), {}
    doc = _ogc_json(url)
    if "tilesets" in doc:
        for ts in doc.get("tilesets") or []:
            ident = str(ts.get("tileMatrixSetURI") or ts.get("tileMatrixSetId") or "")
            if ident.rstrip("/").endswith("WebMercatorQuad"):
                link = next((lk for lk in ts.get("links") or [] if lk.get("rel") in ("self", "item")), None)
                if link:
                    return ogc_tiles(urllib.parse.urljoin(url, link["href"]))
        raise ValueError(f"{url} has no WebMercatorQuad tileset, the one the map draws in.")
    if str(doc.get("dataType", "map")).lower() == "vector":
        raise ValueError(f"{url} is vector tiles. Read its features from the collection's OGC API Features "
                         "items instead (Map.addLayer('.../collections/<id>')).")
    tms = str(doc.get("tileMatrixSetURI") or doc.get("tileMatrixSetId") or "")
    if tms and not tms.rstrip("/").endswith("WebMercatorQuad"):
        raise ValueError(f"{url} is in the tile matrix set {tms}; the map draws WebMercatorQuad tiles.")
    items = [lk for lk in doc.get("links") or [] if lk.get("rel") == "item"]
    if not items:
        raise ValueError(f"{url} lists no tile template (a link with rel 'item').")
    items.sort(key=lambda lk: _IMAGE_ORDER.index(lk.get("type")) if lk.get("type") in _IMAGE_ORDER else 9)
    template = _ogc_template(urllib.parse.urljoin(url, items[0]["href"]))
    viz: dict[str, Any] = {}
    if doc.get("title"):
        viz["name"] = str(doc["title"])
    levels = [int(lim["tileMatrix"]) for lim in doc.get("tileMatrixSetLimits") or []
              if str(lim.get("tileMatrix", "")).isdigit()]
    if levels:
        viz["maxZoom"] = max(levels)
    return template, viz


# --------------------------------------------------------------------------
# Public
# --------------------------------------------------------------------------

def describe(url: str, viz: dict | None = None) -> dict:
    """The viz keys a tile service publishes for ``url`` (a tile template):
    any of ``classLegendDict``, ``palette``, ``min``, ``max``, ``units``,
    ``colorValues`` (``[color, value]`` or ``[color, low, high]`` for each
    color the service draws, ``[color, None]`` for no data), ``maxZoom``,
    ``name`` and ``times``. ``{}`` for a service that publishes none (a
    plain XYZ service such as OpenStreetMap).

    ``viz["capabilities"]`` names a WMTS capabilities document for a
    service that is not GIBS. Raises ``ValueError`` when the service has
    metadata but it does not cover this URL, and ``CloudError`` when it
    cannot be read."""
    url = str(url).strip()
    for read in (lambda: _wmts(url, viz), lambda: _arcgis(url)):
        found = read()
        if found is not None:
            return found
    return {}


def autoviz(url: str, viz: dict | None = None) -> dict:
    """``viz`` with what the service publishes filled in (see
    :func:`describe`). Keys given in ``viz`` win; ``autoViz`` and
    ``capabilities`` are removed. When the service's metadata cannot be
    read, raises, unless ``viz`` already has a legend or a color ramp; then
    that is used and a warning says what failed."""
    viz = dict(viz or {})
    viz.pop("autoViz", None)
    try:
        found = describe(url, viz)
    except (CloudError, ValueError, ET.ParseError) as e:
        if viz.get("classLegendDict") or viz.get("palette"):
            viz.pop("capabilities", None)
            warnings.warn(f"autoViz could not read the colors this service publishes ({e}); using the viz given.",
                          UserWarning, stacklevel=2)
            return viz
        raise ValueError(f"autoViz could not read the colors this service publishes: {e}") from e
    viz.pop("capabilities", None)
    if not found:
        warnings.warn(f"{url} publishes no colors (no legend or colormap georest reads), so autoViz added nothing. "
                      "Give classLegendDict, or palette with min and max, for a legend, Query and Chart area.",
                      UserWarning, stacklevel=2)
        return viz
    if "classLegendDict" in viz or "palette" in viz:
        # the user's legend or ramp replaces the service's whole description of its colors
        for k in ("classLegendDict", "palette"):
            found.pop(k, None)
    for k in _KEYS:
        if k in found and k not in viz:
            viz[k] = found[k]
    return viz


def brightness(template: str, max_zoom: int | None = None):
    """A tile service's gray pictures as data: a georest source whose one
    band, ``brightness``, is each pixel's gray level, 0 (black, transparent
    or no tile) to 255, read from the tiles at ``max_zoom`` (the deepest
    level; by default the one the service publishes, as for GIBS). The map
    colors it as it colors a COG, so give it a ramp of your own, and Query
    and Chart area answer with the brightness::

        from georest import tiles
        from georest.view import Map

        template, viz = tiles.gibs("VIIRS_Night_Lights")
        lights = tiles.brightness(template.replace("{time}", viz["times"][-1]), viz["maxZoom"])
        Map.addLayer(lights, {"palette": ["000000", "3d5fc4", "f2c14e", "ffffff"], "min": 0, "max": 255})

    ``template`` has ``{z}``, ``{x}`` and ``{y}`` and nothing else to fill.
    A colored tile's first band is its red, not its brightness, so this is
    for gray tiles. Tiles are kept on disk for a week (``clear_cache``
    removes them)."""
    from .cog._tileservice import TileServiceSource, check_template
    template = check_template(str(template).strip())
    if max_zoom is None:
        max_zoom = describe(template).get("maxZoom")
    if max_zoom is None:
        raise ValueError(f"{template} does not say its deepest tile level: give max_zoom.")
    return TileServiceSource(template, int(max_zoom), str(_cache_dir() / "brightness"))
