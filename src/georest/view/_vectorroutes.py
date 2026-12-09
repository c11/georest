"""The view server's vector routes: any vector source georest reads
(georest.vector), answered as an ArcGIS feature layer, so the viewer's
feature layer code draws it one view at a time, answers Query and charts it
at any size.

    GET  /vector/<id>/FeatureServer             the service
    GET  /vector/<id>/FeatureServer/0           the layer: fields, extent, renderer
    GET|POST /vector/<id>/FeatureServer/0/query  features (f=geojson or json),
         by envelope or polygon, where, outFields, objectIds, paging,
         maxAllowableOffset, returnCountOnly, and outStatistics with
         groupByFieldsForStatistics (count, sum, min, max, avg)

The id is the credential, as for the COG routes.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json
import math
import secrets
import threading
import urllib.parse

from ._cogroutes import CORS, BadRequest, NotFound

#: the object id field: OBJECTID, as ArcGIS names it, unless the source has one
OID = "OBJECTID"


def _oid(info) -> str:
    return OID if OID not in info["fields"] else "__oid"
#: features per page (the viewer pages past it)
MAX_RECORDS = 2000

_REGISTRY: dict = {}
#: ids of layers whose map was cleared: their requests are answered at once
_RETIRED: set = set()
_LOCK = threading.Lock()
#: what a cleared map's layer answers
CLEARED = "This map was cleared (Map.clearMap), so its layer is no longer read; run its cell again to draw it."


def retire(ids) -> None:
    """Drop the sources of a cleared map's layers: their tiles still asked
    for (an earlier map left open) are answered at once, not read."""
    with _LOCK:
        for sid in ids:
            if _REGISTRY.pop(sid, None) is not None:
                _RETIRED.add(sid)


def register(source, drawing_info=None, name=None) -> str:
    """Keep a vector source for the routes and return its id."""
    sid = secrets.token_urlsafe(16)
    with _LOCK:
        _REGISTRY[sid] = {"source": source, "drawingInfo": drawing_info, "name": name}
    return sid


class Cleared(Exception):
    """A cleared map's layer."""


def _entry(sid):
    e = _REGISTRY.get(sid)
    if e is None:
        if sid in _RETIRED:
            raise Cleared()
        raise NotFound()
    return e


_ESRI_TYPES = {"int": "esriFieldTypeInteger", "float": "esriFieldTypeDouble", "double": "esriFieldTypeDouble",
               "datetime": "esriFieldTypeDate", "date": "esriFieldTypeDate", "timestamp": "esriFieldTypeDate",
               "bool": "esriFieldTypeSmallInteger"}

_GEOMETRY = {"point": "esriGeometryPoint", "multipoint": "esriGeometryMultipoint",
             "linestring": "esriGeometryPolyline", "multilinestring": "esriGeometryPolyline",
             "polygon": "esriGeometryPolygon", "multipolygon": "esriGeometryPolygon"}


def _field_type(dtype: str) -> str:
    d = dtype.lower()
    for k, v in _ESRI_TYPES.items():
        if k in d:
            return v
    return "esriFieldTypeString"


def _geometry_type(gtype) -> str:
    g = str(gtype or "").lower().replace(" z", "").replace("3d ", "").strip()
    return _GEOMETRY.get(g, "esriGeometryPolygon")


def layer_info(sid) -> dict:
    e = _entry(sid)
    info = e["source"].info()
    w, s, east, n = info["bounds"] or (-180, -85, 180, 85)
    oid = _oid(info)
    fields = [{"name": oid, "type": "esriFieldTypeOID", "alias": oid}]
    fields += [{"name": k, "type": _field_type(v), "alias": k} for k, v in info["fields"].items()]
    text = [k for k, v in info["fields"].items() if _field_type(v) == "esriFieldTypeString"]
    out = {
        "currentVersion": 11.0, "id": 0, "name": e["name"] or info["name"], "type": "Feature Layer",
        "geometryType": _geometry_type(info["geometry_type"]), "objectIdField": oid,
        "displayField": text[0] if text else (list(info["fields"])[0] if info["fields"] else oid),
        "fields": fields, "maxRecordCount": MAX_RECORDS, "capabilities": "Query",
        "supportedQueryFormats": "JSON, geoJSON", "minScale": 0, "maxScale": 0,
        "advancedQueryCapabilities": {"supportsPagination": True, "supportsStatistics": True,
                                      "supportsOrderBy": False},
        "extent": {"xmin": w, "ymin": s, "xmax": east, "ymax": n, "spatialReference": {"wkid": 4326}},
        "count": info["count"],
    }
    if e["drawingInfo"]:
        out["drawingInfo"] = e["drawingInfo"]
    return out


def _params(query: str, body: bytes | None) -> dict:
    q = {k: v[-1] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    if body:
        q.update({k: v[-1] for k, v in urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True).items()})
    return q


def _merc_to_deg(x, y):
    lon = x / 6378137.0 * 180 / math.pi
    lat = (2 * math.atan(math.exp(y / 6378137.0)) - math.pi / 2) * 180 / math.pi
    return lon, lat


def _area(q):
    """(bbox in degrees, polygon mask or None) from geometry and inSR."""
    g = q.get("geometry")
    if not g:
        return None, None
    try:
        geom = json.loads(g)
    except ValueError:
        try:
            geom = dict(zip(("xmin", "ymin", "xmax", "ymax"), (float(v) for v in g.split(","))))
        except ValueError:
            raise BadRequest("geometry: an envelope or polygon (JSON), or xmin,ymin,xmax,ymax") from None
    sr = geom.get("spatialReference") or {}
    wkid = sr.get("latestWkid") or sr.get("wkid") or q.get("inSR") or 4326
    try:
        wkid = int(json.loads(wkid)["wkid"]) if isinstance(wkid, str) and wkid.startswith("{") else int(wkid)
    except (ValueError, KeyError, TypeError):
        raise BadRequest("inSR: 4326 or 3857") from None
    merc = wkid in (3857, 102100, 102113, 900913)
    conv = _merc_to_deg if merc else (lambda x, y: (x, y))
    if "rings" in geom:
        from shapely.geometry import Polygon
        rings = [[conv(x, y) for x, y, *_ in r] for r in geom["rings"]]
        poly = Polygon(rings[0], rings[1:]) if rings else None
        return (poly.bounds if poly is not None else None), poly
    if "xmin" in geom:
        (w, s), (e, n) = conv(geom["xmin"], geom["ymin"]), conv(geom["xmax"], geom["ymax"])
        return (w, s, e, n), None
    if "x" in geom:
        x, y = conv(geom["x"], geom["y"])
        return (x - 1e-7, y - 1e-7, x + 1e-7, y + 1e-7), None
    raise BadRequest("geometry: an envelope, a point or a polygon")


def _bool(v, default=True):
    if v is None or v == "":
        return default
    return str(v).lower() in ("true", "1", "yes")


def _clean(v):
    import numpy as np
    import pandas as pd
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if not math.isfinite(float(v)) else float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else int(v.timestamp() * 1000)
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (bytes, bytearray)):
        return None
    return v if isinstance(v, (str, int, bool)) else str(v)


def _round(coords, digits):
    if isinstance(coords, (list, tuple)):
        if coords and isinstance(coords[0], (int, float)):
            return [round(c, digits) for c in coords]
        return [_round(c, digits) for c in coords]
    return coords


def query(sid, q) -> dict:
    """The answer to an ArcGIS layer query, as a dict."""
    src = _entry(sid)["source"]
    info = src.info()
    fields = list(info["fields"])
    oid_name = _oid(info)
    fmt = (q.get("f") or "json").lower()
    where = (q.get("where") or "").strip() or None
    if where in ("1=1", "1 = 1"):
        where = None
    bbox, mask = _area(q)
    ids = q.get("objectIds")
    ids = [int(float(i)) for i in ids.split(",") if i.strip()] if ids else None
    stats = q.get("outStatistics")
    if stats:
        return _statistics(src, fields, json.loads(stats), q.get("groupByFieldsForStatistics"), bbox, mask, where,
                           oid_name)
    if _bool(q.get("returnCountOnly"), False):
        df = src.read(bbox=bbox, mask=mask, where=where, columns=[], ids=ids, geometry=mask is not None)
        return {"count": int(len(df))}
    want = q.get("outFields") or "*"
    out_fields = fields if want.strip() == "*" else [f for f in (s.strip() for s in want.split(",")) if f in fields]
    offset = int(float(q.get("resultOffset") or 0))
    count = q.get("resultRecordCount")
    limit = min(int(float(count)), MAX_RECORDS) if count else MAX_RECORDS
    geometry = _bool(q.get("returnGeometry"), True)
    simplify = q.get("maxAllowableOffset")
    simplify = float(simplify) if simplify not in (None, "") else None
    # one more than the page: whether there is more
    df = src.read(bbox=bbox, mask=mask, where=where, columns=out_fields, ids=ids, limit=limit + 1, offset=offset,
                  simplify=simplify, geometry=geometry or mask is not None)
    more = len(df) > limit
    df = df.iloc[:limit]
    digits = int(float(q.get("geometryPrecision") or 6))
    rows = []
    for oid, row in df.iterrows():
        props = {oid_name: int(oid)}
        props.update({k: _clean(row[k]) for k in out_fields if k in df.columns})
        geom = None
        if geometry and getattr(row, "geometry", None) is not None and not row.geometry.is_empty:
            geom = json.loads(json.dumps(row.geometry.__geo_interface__))
            geom["coordinates"] = _round(geom.get("coordinates"), digits) if "coordinates" in geom else None
            if geom["coordinates"] is None:
                geom.pop("coordinates")
        rows.append((int(oid), props, geom))
    if fmt == "geojson":
        out = {"type": "FeatureCollection",
               "features": [{"type": "Feature", "id": oid, "properties": p, "geometry": g} for oid, p, g in rows]}
        if more:
            out["properties"] = {"exceededTransferLimit": True}
        return out
    out = {"objectIdFieldName": oid_name, "geometryType": _geometry_type(info["geometry_type"]),
           "spatialReference": {"wkid": 4326},
           "fields": [{"name": oid_name, "type": "esriFieldTypeOID"}] + [
               {"name": k, "type": _field_type(info["fields"][k])} for k in out_fields],
           "features": [{"attributes": p, **({"geometry": _esri_geometry(g)} if g else {})} for _, p, g in rows]}
    if more:
        out["exceededTransferLimit"] = True
    return out


def _esri_geometry(g):
    t, c = g["type"], g.get("coordinates")
    if t == "Point":
        return {"x": c[0], "y": c[1]}
    if t == "MultiPoint":
        return {"points": c}
    if t == "LineString":
        return {"paths": [c]}
    if t == "MultiLineString":
        return {"paths": c}
    if t == "Polygon":
        return {"rings": c}
    if t == "MultiPolygon":
        return {"rings": [r for p in c for r in p]}
    return None


_AGG = {"count": "count", "sum": "sum", "min": "min", "max": "max", "avg": "mean", "stddev": "std"}


def _statistics(src, fields, stats, group_by, bbox, mask, where, oid=OID):
    groups = [g.strip() for g in (group_by or "").split(",") if g.strip()]
    for g in groups:
        if g not in fields:
            raise BadRequest(f"groupByFieldsForStatistics: no field {g!r}")
    need = set(groups)
    for s in stats:
        f = s.get("onStatisticField")
        if f and f != oid and f in fields:
            need.add(f)
    df = src.read(bbox=bbox, mask=mask, where=where, columns=sorted(need), geometry=mask is not None)
    import pandas as pd
    df = pd.DataFrame(df.drop(columns=["geometry"], errors="ignore"))
    df[oid] = df.index
    feats = []
    if groups:
        grouped = df.groupby(groups, dropna=False)
        out = pd.DataFrame(index=grouped.size().index)
        for s in stats:
            how = _AGG.get(str(s.get("statisticType", "count")).lower())
            if how is None:
                raise BadRequest(f"statisticType: one of {', '.join(_AGG)}")
            col = s.get("onStatisticField") or oid
            out[s.get("outStatisticFieldName") or f"{how}_{col}"] = grouped[col].agg(how)
        out = out.reset_index()
        for _, row in out.iterrows():
            feats.append({"attributes": {k: _clean(v) for k, v in row.items()}})
    else:
        attrs = {}
        for s in stats:
            how = _AGG.get(str(s.get("statisticType", "count")).lower())
            if how is None:
                raise BadRequest(f"statisticType: one of {', '.join(_AGG)}")
            col = s.get("onStatisticField") or oid
            attrs[s.get("outStatisticFieldName") or f"{how}_{col}"] = _clean(getattr(df[col], how)())
        feats.append({"attributes": attrs})
    return {"features": feats}


def handle(method, path, query_string, body=None):
    """(status, body, content type, headers) for a /vector request."""
    try:
        if method == "OPTIONS":
            return 204, b"", "text/plain; charset=utf-8", dict(CORS)
        parts = [p for p in path.split("/") if p]
        q = _params(query_string, body)
        if len(parts) >= 3 and parts[0] == "vector" and parts[2] == "FeatureServer":
            sid = parts[1]
            if len(parts) == 3:
                info = layer_info(sid)
                return _json({"currentVersion": 11.0, "layers": [{"id": 0, "name": info["name"],
                                                                   "geometryType": info["geometryType"]}],
                              "fullExtent": info["extent"], "maxRecordCount": MAX_RECORDS})
            if len(parts) == 4 and parts[3] == "0":
                return _json(layer_info(sid))
            if len(parts) == 5 and parts[3] == "0" and parts[4] == "query":
                return _json(query(sid, q))
        raise NotFound()
    except Cleared:
        return 200, json.dumps({"error": {"code": 410, "message": CLEARED}}).encode(), "application/json", dict(CORS)
    except NotFound:
        return 404, b"not found", "text/plain; charset=utf-8", dict(CORS)
    except (BadRequest, ValueError, KeyError, TypeError) as e:
        return 200, json.dumps({"error": {"code": 400, "message": str(e)}}).encode(), "application/json", dict(CORS)
    except Exception as e:  # noqa: BLE001 - a read error: the file or the network
        return 200, json.dumps({"error": {"code": 502, "message": f"The data could not be read: {e}"}}).encode(), \
            "application/json", dict(CORS)


def _json(obj):
    return 200, json.dumps(obj, allow_nan=False, default=str).encode(), "application/json", dict(CORS)
