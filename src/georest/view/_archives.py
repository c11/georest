"""Tile archives on the map (georest.tilearchive): a raster PMTiles or
MBTiles archive is served by the view server as map tiles and drawn as a
tile layer, whose Query and Chart area read the tile colors; a vector one
goes through the vector path (georest.view._vectorlayer).

    GET /pmtiles/<id>/<z>/<x>/<y>[.ext]   a tile, as the archive stores it
        (uncompressed); a raster archive answers a tile it does not have
        with a transparent PNG, a vector one with no content

The id is the credential, as for the COG routes.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import secrets
import threading

from ._cogroutes import CORS, TILE_CACHE, BadRequest, NotFound

#: id -> {"archive", "name"}
REGISTRY: dict = {}
_LOCK = threading.Lock()

#: viz keys that open the archive, not style it
OPEN_OPTIONS = ("storage_options", "layer", "gdal")


def register(archive, name=None) -> str:
    """Keep a tile archive for the routes and return its id."""
    sid = secrets.token_urlsafe(16)
    with _LOCK:
        REGISTRY[sid] = {"archive": archive, "name": name}
    return sid


def archive_of(sid):
    e = REGISTRY.get(sid)
    if e is None:
        raise NotFound()
    return e["archive"]


def tile(sid, z, x, y):
    """(status, body, content type, headers) for one tile."""
    a = archive_of(sid)
    try:
        z, x, y = int(z), int(x), int(y.split(".", 1)[0])
    except ValueError:
        raise BadRequest("a tile is /pmtiles/<id>/<z>/<x>/<y>, each a whole number") from None
    info = a.info()
    data = a.tile(z, x, y)
    headers = {**CORS, "Cache-Control": TILE_CACHE}
    if data is None:
        if info["kind"] == "vector":
            return 204, b"", info["media_type"], headers
        from ..cog import TRANSPARENT_PNG
        return 200, TRANSPARENT_PNG, "image/png", headers
    return 200, data, info["media_type"], headers


def handle(method, path, query, body=None):
    """(status, body, content type, headers) for a /pmtiles request."""
    try:
        if method == "OPTIONS":
            return 204, b"", "text/plain; charset=utf-8", dict(CORS)
        parts = [p for p in path.split("/") if p]
        if method == "GET" and len(parts) == 5 and parts[0] == "pmtiles":
            return tile(*parts[1:])
        raise NotFound()
    except NotFound:
        return 404, b"not found", "text/plain; charset=utf-8", dict(CORS)
    except (BadRequest, ValueError) as e:
        return 400, str(e).encode(), "text/plain; charset=utf-8", dict(CORS)
    except Exception as e:  # noqa: BLE001 - a read error: the file or the network
        return 502, f"The archive could not be read: {e}".encode(), "text/plain; charset=utf-8", dict(CORS)


def archive_layer(doc, obj, viz, name, visible, add_vector):
    """Add a tile archive to ``doc``: a raster one as a served tile layer
    (``viz["autoViz"]`` fills its legend from the archive's metadata), a
    vector one through ``add_vector(source, viz, name, visible)``."""
    from .. import tilearchive
    from ._document import add_layer
    from ._map import tile_viz
    viz = dict(viz or {})
    opts = viz.pop("storage_options", None)
    archive = tilearchive.open_tiles(obj, storage_options=opts)
    info = archive.info()
    if info["kind"] == "vector":
        if opts is not None:
            viz["storage_options"] = opts
        layer = viz.pop("layer", None)
        src = archive.vector_source(layer)
        if layer is not None and layer not in src.layers():
            raise ValueError(f"{archive.src} has no vector layer {layer!r}; its layers are "
                             f"{', '.join(src.layers())}.")
        viz.pop("storage_options", None)
        return add_vector(src, viz, name, visible)
    for k in OPEN_OPTIONS:
        viz.pop(k, None)
    if viz.pop("autoViz", None):
        found = tilearchive.archive_viz(archive.metadata())
        if "classLegendDict" in viz or "palette" in viz:
            for k in ("classLegendDict", "palette", "min", "max"):
                found.pop(k, None)
        for k, v in found.items():
            viz.setdefault(k, v)
    name = name or viz.pop("name", None) or info["name"]
    viz.pop("name", None)
    opacity = viz.pop("opacity", None)
    viz.pop("maxZoom", None)
    sid = register(archive, name)
    source = {"id": sid, "bounds": info["bounds"], "maxZoom": info["max_zoom"], "minZoom": info["min_zoom"],
              "format": info["tile_type"]}
    return add_layer(doc, "tilearchive", source, viz=tile_viz(viz), name=name, visible=visible,
                     opacity=None if opacity is None else float(opacity))
