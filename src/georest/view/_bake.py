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

#: Tiles baked over all COG layers of one page, at most. Zooms are added
#: from the layer's extent zoom upward until the next would pass it.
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


def bake(doc, filename=None, inline=False, tile_budget=COG_TILE_BUDGET) -> dict:
    """A copy of ``doc`` whose COG layers carry baked tiles: written under
    ``<stem>_tiles/`` beside ``filename``, or inline (``inline=True`` or no
    filename). Prints the zooms baked for each layer."""
    from ..cog import TRANSPARENT_PNG
    from ._cogroutes import REGISTRY
    doc = copy.deepcopy(doc)
    inline = inline or not filename
    folder = None
    if not inline:
        stem = os.path.splitext(os.path.basename(filename))[0]
        folder = (os.path.join(os.path.dirname(os.path.abspath(filename)), f"{stem}_tiles"), f"{stem}_tiles")
    used = 0
    size = 0
    for layer in doc["layers"]:
        if not str(layer.get("type", "")).startswith("cog"):
            continue
        frames = _frames(layer)
        bounds = layer["source"]["bounds"]
        top = int(layer["source"].get("maxZoom", 18))
        z0 = min(extent_zoom(bounds), top)
        zooms = []
        for z in range(z0, top + 1):
            n = len(tiles_covering(bounds, z)) * len(frames)
            if zooms and used + n > tile_budget:
                break
            zooms.append(z)
            used += n
        for fi, frame in enumerate(frames):
            entry = REGISTRY.get(frame.get("id"))
            if entry is None:
                raise ValueError(f"{layer['name']}: its COG is no longer registered; add the layer again.")
            tiles = {}
            for z in zooms:
                for x, y in tiles_covering(bounds, z):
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
                            raise ValueError(
                                f"The inline page would pass {INLINE_MAX_BYTES:,} bytes of tiles. Give a filename, "
                                "export_html(filename), to write the tiles in a folder beside the page, or lower "
                                "tile_budget.")
                        tiles[f"{z}/{x}/{y}"] = uri
            if folder:
                frame["baked"] = {"url": f"{folder[1]}/{layer['id']}/{fi}/{{z}}/{{x}}/{{y}}.png",
                                  "maxZoom": zooms[-1]}
            else:
                frame["baked"] = {"tiles": tiles, "maxZoom": zooms[-1]}
        count = len(frames) * sum(len(tiles_covering(bounds, z)) for z in zooms)
        print(f"Baked zooms {zooms[0]}-{zooms[-1]} for {layer['name']} ({count} tiles).", flush=True)
    doc["cog"] = {"base": None}
    return doc
