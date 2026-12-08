"""The view server's COG routes: tiles, points, statistics and transitions
for sources registered under unguessable ids.

The id is the credential, as a hosted service's link token would be: the
server serves only sources the user's own Python registered, and answers
any origin (so Colab's port proxy and remote Jupyter work). Anyone who can
reach the port and holds a map's ids can read those layers' tiles and
values; the server binds 127.0.0.1.

    GET  /cog/<id>/<z>/<x>/<y>.png
    GET  /cog/point?ids=a,b&lon=&lat=
    POST /cog/stats        {"ids": [...], "geometry": GeoJSON, "stat": "histogram" | "mean" | ..., "scale": m}
    POST /cog/transitions  {"ids": [...], "geometry": GeoJSON, "scale": m}

``scale`` (optional) is the chart's pixel size in meters: the map's pixel at
its zoom, so a zoomed-out chart reads a file's overviews rather than every
native pixel (never finer than the file's own pixels).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses
import json
import math
import secrets
import threading
import urllib.parse

CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "86400"}
TILE_CACHE = "public, max-age=3600"
#: a time lapse's frames read at once by one point, stats or transitions request
FRAME_WORKERS = 8


@dataclasses.dataclass
class Entry:
    source: object
    plan: object
    label: str | None
    wind_units: str | None
    #: the bands Query charts: the viz's ``bands`` when it names any, else None (every band)
    query_bands: list | None = None


#: id -> Entry, for every map in this process (ids can be issued before the
#: server starts, so documents can carry them)
REGISTRY: dict = {}
_LOCK = threading.Lock()


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


def register(source, viz, label=None, wind_units=None) -> str:
    """Keep ``source`` (drawn with ``viz``) and return its id."""
    from ..sources._viz import _list, plan_for
    plan = plan_for(viz, source.describe())
    named = _list((viz or {}).get("bands"))
    query_bands = list(dict.fromkeys(plan.bands)) if named else None
    sid = secrets.token_urlsafe(16)
    with _LOCK:
        REGISTRY[sid] = Entry(source, plan, None if label is None else str(label), wind_units, query_bands)
    if getattr(source, "reads_remote", True):
        _frame_pool()  # its threads get ready while the map loads
    return sid


#: id -> lidar.LidarPoints, for the /cog/lidar route
LIDAR: dict = {}


def register_lidar(points) -> str:
    """Keep a :class:`georest.lidar.LidarPoints` for the map and return its id."""
    sid = secrets.token_urlsafe(16)
    with _LOCK:
        LIDAR[sid] = points
    return sid


def lidar_points(sid, q):
    from ..lidar import encode_points
    src = LIDAR.get(sid)
    if src is None:
        raise NotFound()
    try:
        view = [float(v) for v in (q.get("bbox") or [""])[0].split(",")]
    except ValueError:
        raise BadRequest("bbox: west,south,east,north in degrees") from None
    if len(view) != 4:
        raise BadRequest("bbox: west,south,east,north in degrees")
    max_points = int(float((q.get("max") or ["300000"])[0]))
    pts, head = src.read(view, max_points)
    return 200, encode_points(pts, head), "application/octet-stream", dict(CORS)


def lidar_query(sid, what, q, body):
    """Query (``column``: the points around a spot) and Chart area
    (``area``: the points in a polygon) on lidar points, as JSON."""
    src = LIDAR.get(sid)
    if src is None:
        raise NotFound()
    if what == "column":
        try:
            lon, lat = float(q["lon"][0]), float(q["lat"][0])
            radius = float((q.get("radius") or ["5"])[0])
        except (KeyError, ValueError):
            raise BadRequest("lon, lat (degrees) and radius (meters)") from None
        return _json(src.column(lon, lat, radius))
    try:
        geometry = json.loads(body or b"{}")["geometry"]
    except (ValueError, KeyError):
        raise BadRequest('a JSON body {"geometry": GeoJSON polygon}') from None
    return _json(src.within(geometry))


def lidar_surface(sid, z, x, y, band="surface"):
    """The lidar's surface model (``band`` "surface": the highest returns)
    or bare-earth model ("ground") on one web map tile, as Terrarium heights
    (what a 3D view lays imagery on)."""
    from ..lidar import surface_tile, terrarium_png
    src = LIDAR.get(sid)
    if src is None:
        raise NotFound()
    png = terrarium_png(surface_tile(src, int(z), int(x), int(y), band=band))
    return 200, png, "image/png", {**CORS, "Cache-Control": TILE_CACHE}


def _entry(sid) -> Entry:
    e = REGISTRY.get(sid)
    if e is None:
        raise NotFound()
    return e


def _clean(v):
    """JSON-safe: NaN to null, numpy numbers to Python numbers."""
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        v = v.item()
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return int(v) if v.is_integer() else v
    return v


def _rows(df) -> list:
    return [_clean(r) for r in df.to_dict("records")]


def _json(obj):
    return 200, json.dumps(_clean(obj)).encode(), "application/json", dict(CORS)


def _number(q, name):
    try:
        v = float((q.get(name) or [""])[0])
    except ValueError:
        raise BadRequest(f"{name} must be a number") from None
    if math.isnan(v):
        raise BadRequest(f"{name} must be a number")
    return v


def _ids(value) -> list:
    ids = [i for i in (value if isinstance(value, list) else str(value or "").split(",")) if i]
    if not ids:
        raise BadRequest("ids: one or more source ids")
    return ids


def tile(sid, z, x, y):
    e = _entry(sid)
    png = e.source.tile(int(z), int(x), int(y), e.plan)
    headers = {**CORS, "Cache-Control": TILE_CACHE}
    # a source that read fewer cells than the tile shows (georest.multidim's
    # chunk budget) says so
    note = getattr(e.source, "tile_note", None)
    text = note(int(z), int(x), int(y)) if note is not None else None
    if text:
        headers["X-Georest-Note"] = text
        headers["Access-Control-Expose-Headers"] = "X-Georest-Note"
    return 200, png, "image/png", headers


def point(q):
    entries = [(sid, _entry(sid)) for sid in _ids((q.get("ids") or [""])[0])]
    lon, lat = _number(q, "lon"), _number(q, "lat")

    dfs = _each_frame(entries, lambda s: s.sample_points([lon], [lat]),
                      lambda group: type(group[0]).sample_points_many(group, [lon], [lat]))

    def one(item, df):
        sid, e = item
        values = {k: v for k, v in _clean(df.iloc[0].to_dict()).items() if k != "point"}
        if e.query_bands:  # the viz named its bands: Query charts those, in that order
            values = {b: values.get(b) for b in e.query_bands}
        row = {"id": sid, "label": e.label, "values": values}
        if e.plan.db:
            from ..sources._viz import to_db
            for b in dict.fromkeys(e.plan.bands):  # a band drawn twice is converted once
                if values.get(b) is not None:
                    values[b] = _clean(float(to_db(values[b])))
            row["band_units"] = {b: "dB" for b in dict.fromkeys(e.plan.bands)}
        if e.wind_units:
            from ..sources._viz import speed_direction
            u, v = (values.get(b) for b in e.plan.bands)
            if u is not None and v is not None:
                row["speed"], row["direction"] = speed_direction(u, v, e.wind_units)
            else:
                row["speed"] = row["direction"] = None
            row["units"] = e.wind_units
        return row

    rows = [one(item, df) for item, df in zip(entries, dfs)]
    first = entries[0][1]
    bands = first.query_bands or list(first.source.describe().bands)
    # every band's value (or the bands the viz names), and which the layer draws
    # (its classes are that band's)
    return _json({"bands": bands, "drawn": list(first.plan.bands), "rows": rows})


def _each_frame(entries, one, many) -> list:
    """A request's frames read at once, results in frame order: ``one(source)``
    for each frame, or ``many(sources)`` for frames that read together (the
    steps of one Zarr store, whose chunks hold several steps). A time lapse's
    frames are separate files or steps; the first (in order) that fails
    fails the request, as reading one at a time would."""
    from ..sources._base import batched
    sources = [e.source for _sid, e in entries]
    if not any(getattr(s, "reads_remote", True) for s in sources):
        return batched(sources, one, many, 1)  # local files: faster on this thread
    return batched(sources, one, many, FRAME_WORKERS, executor=_frame_pool())


_POOL = None
#: set once every frame thread is started and has made its first GDAL open
_warmed = threading.Event()


def _warm_thread():
    try:
        from ..cog._source import warm_gdal_thread
    except ImportError:  # no raster readers installed: nothing to warm
        return
    warm_gdal_thread()


def _frame_pool():
    """The threads frames are read on, kept for the life of the process and
    started (each with its first GDAL open made) when the first layer is
    registered, so the map's first Query or chart does not wait for them:
    new threads per request would pay that on every request."""
    global _POOL
    with _LOCK:
        if _POOL is None:
            from ..sources._base import started_pool
            _POOL = started_pool(FRAME_WORKERS, "georest-frames", _warm_thread, _warmed)
        return _POOL


def _body(raw) -> dict:
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise BadRequest("the body must be JSON") from None
    if not isinstance(body, dict) or "geometry" not in body:
        raise BadRequest("the body needs ids and geometry")
    return body


def _scale(body):
    """The chart's pixel size in meters (``scale``), or None for the data's own."""
    v = body.get("scale")
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise BadRequest("scale: the chart's pixel size in meters, a positive number") from None
    if not math.isfinite(v) or v <= 0:
        raise BadRequest("scale: the chart's pixel size in meters, a positive number")
    return v


def stats(raw):
    body = _body(raw)
    entries = [(sid, _entry(sid)) for sid in _ids(body.get("ids"))]
    stat = body.get("stat") or "mean"
    scale = _scale(body)

    dfs = _each_frame(entries, lambda s: s.reduce(body["geometry"], stat, scale=scale),
                      lambda group: type(group[0]).reduce_many(group, body["geometry"], stat, scale=scale))

    def one(item, df):
        sid, e = item
        df = df[df["band"].isin(e.plan.bands)]  # the band(s) the layer draws
        if e.plan.db and stat in df:
            # power is averaged, then converted: the mean of decibels is not the mean backscatter
            from ..sources._viz import to_db
            df = df.assign(**{stat: to_db(df[stat]) if stat in ("mean", "median", "min", "max") else df[stat]})
        return [{"id": sid, "label": e.label, **r} for r in _rows(df)]

    rows = [r for item, df in zip(entries, dfs) for r in one(item, df)]
    scale_m = max([r.get("scale_m") or 0.0 for r in rows] or [0.0])
    return _json({"rows": rows, "scale_m": scale_m})


def transitions(raw):
    from ..sources import Collection
    body = _body(raw)
    ids = _ids(body.get("ids"))
    entries = {sid: _entry(sid) for sid in ids}
    if len(ids) < 2:
        raise BadRequest("transitions need two or more ids")
    df = Collection([(sid, entries[sid].source) for sid in ids], max_workers=FRAME_WORKERS).transitions(
        body["geometry"], scale=_scale(body), band=entries[ids[0]].plan.bands[0])
    rows = []
    for r in _rows(df):
        a, b = r.pop("from_label"), r.pop("to_label")
        rows.append({"from_id": a, "to_id": b, "from_label": entries[a].label, "to_label": entries[b].label, **r})
    scale = max([r.get("scale_m") or 0.0 for r in rows] or [0.0])
    return _json({"rows": rows, "scale_m": scale})


def handle(method, path, query, body=None):
    """(status, body, content type, headers) for a /cog request."""
    try:
        if method == "OPTIONS":
            return 204, b"", "text/plain; charset=utf-8", dict(CORS)
        parts = [p for p in path.split("/") if p]
        q = urllib.parse.parse_qs(query)
        if method == "GET" and len(parts) == 5 and parts[4].endswith(".png"):
            return tile(parts[1], parts[2], parts[3], parts[4][:-4])
        if method == "GET" and len(parts) == 3 and parts[:2] == ["cog", "lidar"]:
            return lidar_points(parts[2], q)
        if len(parts) == 4 and parts[:2] == ["cog", "lidar"] and (method, parts[3]) in (("GET", "column"), ("POST", "area")):
            return lidar_query(parts[2], parts[3], q, body)
        if method == "GET" and len(parts) == 7 and parts[:2] == ["cog", "lidar"] and parts[3] in ("surface", "ground"):
            return lidar_surface(parts[2], parts[4], parts[5], parts[6].removesuffix(".png"), band=parts[3])
        if method == "GET" and parts == ["cog", "point"]:
            return point(q)
        if method == "POST" and parts == ["cog", "stats"]:
            return stats(body)
        if method == "POST" and parts == ["cog", "transitions"]:
            return transitions(body)
        raise NotFound()
    except NotFound:
        return 404, b"not found", "text/plain; charset=utf-8", dict(CORS)
    except (BadRequest, ValueError, KeyError, TypeError) as e:
        return 400, str(e).encode(), "text/plain; charset=utf-8", dict(CORS)
    except Exception as e:  # a read error: the file or the network
        return 502, f"The file could not be read: {e}".encode(), "text/plain; charset=utf-8", dict(CORS)
