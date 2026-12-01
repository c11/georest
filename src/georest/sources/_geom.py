"""Areas as sources take them: GeoJSON, anything with __geo_interface__, or
a [west, south, east, north] box. No shapely: plain dicts in, plain dicts out.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

ACCEPTED = ("a GeoJSON geometry, Feature or FeatureCollection, a list of Features, an object with "
            "__geo_interface__, or a [west, south, east, north] box in degrees")

GEOMETRY_TYPES = {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon",
                  "GeometryCollection"}


def _is_box(obj) -> bool:
    return (isinstance(obj, (list, tuple)) and len(obj) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in obj))


def _box(obj) -> dict:
    w, s, e, n = (float(v) for v in obj)
    if not (w < e and s < n):
        raise ValueError("A box is [west, south, east, north] with west < east and south < north; "
                         f"got {list(obj)!r}.")
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def _plain(obj):
    """A dict for obj, through __geo_interface__ when it has one."""
    gi = getattr(obj, "__geo_interface__", None)
    if gi is not None and not isinstance(obj, dict):
        return gi() if callable(gi) else gi
    return obj


def geometry_of(obj) -> dict:
    """One GeoJSON geometry for obj; a FeatureCollection (or a list of
    Features) becomes a GeometryCollection of its geometries."""
    if _is_box(obj):
        return _box(obj)
    obj = _plain(obj)
    if isinstance(obj, (list, tuple)):
        return {"type": "GeometryCollection", "geometries": [geometry_of(f) for f in obj]}
    if isinstance(obj, dict):
        t = obj.get("type")
        if t in GEOMETRY_TYPES:
            return obj
        if t == "Feature":
            return geometry_of(obj.get("geometry"))
        if t == "FeatureCollection":
            return {"type": "GeometryCollection", "geometries": [geometry_of(f) for f in obj.get("features") or []]}
    raise TypeError(f"An area is {ACCEPTED}; got {obj!r}.")


def features_of(obj, label=None) -> list:
    """[(label, geometry)], one per feature, in order. ``label`` names the
    property that labels each feature; without it every label is None."""
    if _is_box(obj):
        return [(None, _box(obj))]
    obj = _plain(obj)
    if isinstance(obj, dict) and obj.get("type") == "FeatureCollection":
        feats = obj.get("features") or []
    elif isinstance(obj, (list, tuple)):
        feats = [_plain(f) for f in obj]
    else:
        feats = [obj]
    out = []
    for f in feats:
        if label is not None:
            props = (f.get("properties") if isinstance(f, dict) else None) or {}
            if label not in props:
                raise ValueError(f"No property {label!r} on a feature to label it by; "
                                 f"its properties are {sorted(props)}.")
            out.append((props[label], geometry_of(f)))
        else:
            out.append((None, geometry_of(f)))
    return out
