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
import os
import pathlib
import re
import time
import urllib.parse
import warnings
import xml.etree.ElementTree as ET
from typing import Any

from .cloud._http import CloudError, _request

__all__ = ["describe", "autoviz", "gibs", "gibs_layers", "clear_cache", "CloudError", "GIBS"]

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
    try:
        return float(text)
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


def _plain(v: float) -> float | int:
    return int(v) if float(v).is_integer() else v


def _colormap(url: str) -> dict:
    """The viz keys a GIBS colormap file (v1.3) gives."""
    root = _xml(url)
    out: dict[str, Any] = {}
    values: list[list] = []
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
            classes = {}
            for le in legend.iter("LegendEntry"):
                name = le.get("tooltip") or le.get("label") or le.get("id")
                classes[str(name)] = _hex(le.get("rgb"))
            out.setdefault("classLegendDict", {}).update(classes)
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
        low = _number(legend.get("minLabel")) if legend is not None else None
        high = _number(legend.get("maxLabel")) if legend is not None else None
        low = low if low is not None else (min(lows) if lows else None)
        high = high if high is not None else (max(highs) if highs else None)
        if low is not None and high is not None:
            out["min"], out["max"] = _plain(low), _plain(high)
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


def _capabilities_url(url: str, viz: dict | None) -> str | None:
    given = (viz or {}).get("capabilities")
    if given:
        return str(given)
    root = _gibs_root(url)
    return root + "1.0.0/WMTSCapabilities.xml" if root else None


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
