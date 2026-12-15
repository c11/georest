"""Baking COG tiles into an exported page, so it draws without the view
server: in a folder beside the HTML, or inline as data URIs.

An exported page has no server to ask for values, so its Query and Chart
area read tile colors, and say so on the card.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import base64
import copy
import math
import os

#: Tiles baked over all COG layers of one page, at most. Each layer gets its
#: extent zoom; deeper zooms are added a zoom at a time to every layer, the
#: top of the map first, until the next would pass it.
COG_TILE_BUDGET = 4000
#: The largest inline page (tiles as data URIs), in bytes.
INLINE_MAX_BYTES = 25 * 1024 * 1024
_MAX_LAT = 85.05112878


def _tile_xy(lon, lat, z):
    n = 2 ** z
    lat = max(-_MAX_LAT, min(_MAX_LAT, lat))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tiles_covering(bounds, z) -> list:
    """[(x, y)] of the Web Mercator tiles covering bounds [w, s, e, n] at z."""
    w, s, e, n = bounds
    x0, y0 = _tile_xy(w, n, z)
    x1, y1 = _tile_xy(e, s, z)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def extent_zoom(bounds, most=4) -> int:
    """The highest zoom at which bounds fit in ``most`` tiles."""
    z = 0
    while z < 24 and len(tiles_covering(bounds, z + 1)) <= most:
        z += 1
    return z


def _frames(layer):
    src = layer["source"]
    if layer["type"] == "cog":
        return [src]
    return src["frames"]


#: The most features a served vector layer may put into a saved page.
VECTOR_BAKE_MAX = 200000


def _bake_vector(layer):
    """A served vector layer, as the GeoJSON layer it becomes in a saved
    page (which has no server to ask for each view): its features, filtered
    by its where, with its renderer's legend."""
    from .. import vector
    from ._vectorroutes import _REGISTRY
    entry = _REGISTRY.get(layer["source"].get("id"))
    if entry is None:
        raise ValueError(f"{layer['name']}: its vector source is no longer registered; add the layer again.")
    src = entry["source"]
    esri = (layer.get("viz") or {}).get("esri") or {}
    count = src.info()["count"]
    if count > VECTOR_BAKE_MAX and not esri.get("where"):
        raise ValueError(f"{layer['name']} has {count:,} features, more than a saved page holds "
                         f"({VECTOR_BAKE_MAX:,}). Filter it with viz['where'], or save a smaller area "
                         "(georest.vector.read_vector(..., bbox=...)).")
    df = src.read(where=esri.get("where"))
    if len(df) > VECTOR_BAKE_MAX:
        raise ValueError(f"{layer['name']}: {len(df):,} features pass its where, more than a saved page holds "
                         f"({VECTOR_BAKE_MAX:,}).")
    viz = {k: v for k, v in (layer.get("viz") or {}).items() if k not in ("esri",)}
    drawing = entry.get("drawingInfo") or {}
    r = drawing.get("renderer") or {}
    if r.get("type") == "uniqueValue":
        infos = r["uniqueValueInfos"]
        viz.update({"classProperty": r["field1"], "class_values": [i["value"] for i in infos],
                    "class_names": [i["label"] for i in infos],
                    "class_palette": ["".join(f"{c:02x}" for c in i["symbol"]["color"][:3]) for i in infos]})
        viz["legend"] = {"type": "classes", "title": layer["name"],
                         "items": [{"label": i["label"], "color": "#" + c} for i, c in
                                   zip(infos, viz["class_palette"])]}
    elif r.get("type") == "classBreaks":
        breaks = r["classBreakInfos"]
        viz.update({"colorProperty": r["field"], "min": r.get("minValue"), "max": breaks[-1]["classMaxValue"],
                    "palette": ["".join(f"{c:02x}" for c in b["symbol"]["color"][:3]) for b in breaks]})
        viz["legend"] = {"type": "ramp", "title": layer["name"], "min": viz["min"], "max": viz["max"],
                         "palette": ["#" + c for c in viz["palette"]], "labels": [f"{viz['min']:g}", f"{viz['max']:g}"]}
    layer["type"] = "geojson"
    layer["source"] = {"geojson": vector._geojson(df)}
    layer["viz"] = viz
    print(f"Saved {len(df):,} features of {layer['name']} in the page.", flush=True)


_EXT = {"png": "png", "jpg": "jpg", "webp": "webp", "avif": "avif"}


def _bake_archive(layer, zooms, folder):
    """A raster tile archive's tiles, copied as the archive stores them: into
    ``folder`` (a template), or as data URIs. Returns (baked, uri bytes)."""
    from ._archives import REGISTRY
    entry = REGISTRY.get(layer["source"].get("id"))
    if entry is None:
        raise ValueError(f"{layer['name']}: its tile archive is no longer registered; add the layer again.")
    archive = entry["archive"]
    info = archive.info()
    ext = _EXT.get(info["tile_type"], "png")
    bounds = layer["source"]["bounds"]
    tiles, size = {}, 0
    for z in zooms:
        for x, y in tiles_covering(bounds, z):
            data = archive.tile(z, x, y)
            if data is None:
                continue
            if folder:
                d = os.path.join(folder[0], layer["id"], str(z), str(x))
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, f"{y}.{ext}"), "wb") as f:
                    f.write(data)
            else:
                uri = f"data:{info['media_type']};base64," + base64.b64encode(data).decode("ascii")
                size += len(uri)
                tiles[f"{z}/{x}/{y}"] = uri
    if folder:
        return {"url": f"{folder[1]}/{layer['id']}/{{z}}/{{x}}/{{y}}.{ext}", "maxZoom": zooms[-1]}, 0
    return {"tiles": tiles, "maxZoom": zooms[-1]}, size


def _inline_too_big():
    return ValueError(f"The inline page would pass {INLINE_MAX_BYTES:,} bytes of tiles. Give a filename, "
                      "export_html(filename), to write the tiles in a folder beside the page, or lower "
                      "tile_budget.")


def _plan_zooms(layers, tile_budget) -> dict:
    """{id(layer): [zooms]} for the raster layers (COGs and tile archives):
    each gets its extent zoom, then the budget goes a zoom at a time to
    every layer, from the top of the map (the layer added last, the one it
    shows) down, while each next zoom fits."""
    plans, steps, used = {}, [], 0
    for layer in layers:
        archive = layer.get("type") == "tilearchive"
        if not (archive or str(layer.get("type", "")).startswith("cog")):
            continue
        nframes = 1 if archive else len(_frames(layer))
        bounds = layer["source"]["bounds"]
        top = int(layer["source"].get("maxZoom", 18))
        # wind particles read u/v tiles no deeper than windMaxTileZoom
        wind_top = (layer.get("viz") or {}).get("windMaxTileZoom")
        if wind_top is not None:
            top = min(top, int(wind_top))
        z0 = min(max(extent_zoom(bounds), int(layer["source"].get("minZoom", 0))), top)
        n0 = len(tiles_covering(bounds, z0)) * nframes
        if archive and used + n0 > tile_budget:
            # an archive that starts deep (imagery from zoom 12) can need
            # hundreds of tiles at its first zoom: left served, not baked
            plans[id(layer)] = []
            print(f"{layer['name']} is not baked: its shallowest zoom ({z0}) needs {n0:,} tiles, more than the "
                  f"budget of {tile_budget:,} leaves; the page draws it only while the view server runs.", flush=True)
            continue
        plans[id(layer)] = [z0]
        used += n0
        steps.append((layer, bounds, top, nframes))
    growing = list(reversed(steps))
    while growing:
        still = []
        for layer, bounds, top, nframes in growing:
            zooms = plans[id(layer)]
            z = zooms[-1] + 1
            n = len(tiles_covering(bounds, z)) * nframes if z <= top else None
            if n is not None and used + n <= tile_budget:
                zooms.append(z)
                used += n
                still.append((layer, bounds, top, nframes))
        growing = still
    return plans


def bake(doc, filename=None, inline=False, tile_budget=COG_TILE_BUDGET) -> dict:
    """A copy of ``doc`` whose COG layers carry baked tiles: written under
    ``<stem>_tiles/`` beside ``filename``, or inline (``inline=True`` or no
    filename). A raster tile archive's (PMTiles, MBTiles) tiles are copied
    the same way, from its extent zoom to its deepest, within the same
    budget; a served vector layer becomes the GeoJSON it holds. Prints the
    zooms baked for each layer."""
    from ..cog import TRANSPARENT_PNG
    from ._cogroutes import REGISTRY
    doc = copy.deepcopy(doc)
    inline = inline or not filename
    folder = None
    if not inline:
        stem = os.path.splitext(os.path.basename(filename))[0]
        folder = (os.path.join(os.path.dirname(os.path.abspath(filename)), f"{stem}_tiles"), f"{stem}_tiles")
    plans = _plan_zooms(doc["layers"], tile_budget)
    size = 0
    for layer in doc["layers"]:
        if layer.get("type") == "vector":
            _bake_vector(layer)
            continue
        archive = layer.get("type") == "tilearchive"
        if not (archive or str(layer.get("type", "")).startswith("cog")):
            continue
        frames = [layer["source"]] if archive else _frames(layer)
        bounds = layer["source"]["bounds"]
        zooms = plans[id(layer)]
        if not zooms:   # passed the budget at its first zoom (see _plan_zooms)
            continue
        if archive:
            baked, grew = _bake_archive(layer, zooms, folder)
            size += grew
            if size > INLINE_MAX_BYTES:
                raise _inline_too_big()
            layer["source"] = {"bounds": bounds, "baked": baked, "maxZoom": zooms[-1],
                               "minZoom": layer["source"].get("minZoom", 0), "format": layer["source"].get("format")}
            count = sum(len(tiles_covering(bounds, z)) for z in zooms)
            print(f"Baked zooms {zooms[0]}-{zooms[-1]} for {layer['name']} ({count} tiles).", flush=True)
            continue
        entries = []
        for frame in frames:
            entry = REGISTRY.get(frame.get("id"))
            if entry is None:
                raise ValueError(f"{layer['name']}: its COG is no longer registered; add the layer again.")
            entries.append(entry)
        tiles = [{} for _ in frames]
        # tile by tile, every frame of a tile in turn: a time lapse's frames
        # share their chunks (a Zarr chunk holds many time steps), which are
        # then read while still in the chunk cache, not again for each frame
        for z in zooms:
            for x, y in tiles_covering(bounds, z):
                for fi, entry in enumerate(entries):
                    png = entry.source.tile(z, x, y, entry.plan)
                    if folder:
                        d = os.path.join(folder[0], layer["id"], str(fi), str(z), str(x))
                        os.makedirs(d, exist_ok=True)
                        with open(os.path.join(d, f"{y}.png"), "wb") as f:
                            f.write(png)
                    elif png != TRANSPARENT_PNG:
                        uri = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                        size += len(uri)
                        if size > INLINE_MAX_BYTES:
                            raise _inline_too_big()
                        tiles[fi][f"{z}/{x}/{y}"] = uri
        # past the zoom baked the particles would find no u/v tiles: they
        # ask for the deepest baked, scaled up
        viz = layer.get("viz") or {}
        if viz.get("windMaxTileZoom") is not None:
            viz["windMaxTileZoom"] = min(int(viz["windMaxTileZoom"]), zooms[-1])
        for fi, frame in enumerate(frames):
            if folder:
                frame["baked"] = {"url": f"{folder[1]}/{layer['id']}/{fi}/{{z}}/{{x}}/{{y}}.png",
                                  "maxZoom": zooms[-1]}
            else:
                frame["baked"] = {"tiles": tiles[fi], "maxZoom": zooms[-1]}
        count = len(frames) * sum(len(tiles_covering(bounds, z)) for z in zooms)
        print(f"Baked zooms {zooms[0]}-{zooms[-1]} for {layer['name']} ({count} tiles).", flush=True)
    doc["cog"] = {"base": None}
    return doc
