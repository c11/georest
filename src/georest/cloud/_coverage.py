"""How much of an area each date's scenes cover, from their footprints alone
(no pixels read): the check that a mosaic, a time lapse frame or a summary
over an area is of the whole area.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import datetime as _dt
import math

import numpy as np

#: Grouping of scenes by their capture time, as to_collection groups them.
FORMATS = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}

#: Points per side of the grid an area is sampled on (coverage is good to
#: about 1/GRID of the area's width).
GRID = 200


def when(text) -> _dt.datetime:
    return _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def label_of(text, by: str) -> str:
    """The group label of a capture time: "2019-03-18" by day, "2019-03" by
    month, "2019" by year, the time itself for "time"."""
    t = when(text)
    if by == "time":
        return t.isoformat().replace("+00:00", "Z")
    if by not in FORMATS:
        raise ValueError(f"by is one of day, month, year or time; got {by!r}.")
    return t.strftime(FORMATS[by])


def _get(row, key):
    try:
        v = row[key]
    except (KeyError, IndexError, TypeError):
        return None
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return v


def _polygons(geom):
    """[[exterior ring, hole, ...], ...] for a GeoJSON Polygon or MultiPolygon
    (or a Feature, FeatureCollection or GeometryCollection of them, as
    ``stac.search(intersects=...)`` takes), or a [west, south, east, north] box."""
    if isinstance(geom, (list, tuple)) and len(geom) >= 4 and all(isinstance(v, (int, float)) for v in geom[:4]):
        w, s, e, n = (float(v) for v in (geom[:4] if len(geom) == 4 else (geom[0], geom[1], geom[3], geom[4])))
        return [[[(w, s), (e, s), (e, n), (w, n), (w, s)]]]
    if isinstance(geom, dict):
        kind = geom.get("type")
        if kind == "Feature":
            return _polygons(geom.get("geometry"))
        if kind == "Polygon":
            return [geom["coordinates"]]
        if kind == "MultiPolygon":
            return list(geom["coordinates"])
        if kind in ("FeatureCollection", "GeometryCollection"):
            parts = geom.get("features") if kind == "FeatureCollection" else geom.get("geometries")
            polys = [p for part in parts or [] if part
                     for p in (_polygons(part) if _has_polygon(part) else [])]
            if polys:
                return polys
            raise ValueError(f"An area is a [west, south, east, north] box or a GeoJSON polygon; "
                             f"this {kind} holds no polygon.")
    raise ValueError(f"An area is a [west, south, east, north] box or a GeoJSON polygon; got {geom!r}.")


def _has_polygon(geom) -> bool:
    """Whether a Feature or geometry inside a collection is (or holds) a polygon;
    points and lines in a collection are left out of an area."""
    if not isinstance(geom, dict):
        return False
    kind = geom.get("type")
    if kind == "Feature":
        return _has_polygon(geom.get("geometry"))
    if kind in ("FeatureCollection", "GeometryCollection"):
        parts = geom.get("features") if kind == "FeatureCollection" else geom.get("geometries")
        return any(_has_polygon(p) for p in parts or [])
    return kind in ("Polygon", "MultiPolygon")


def _inside(xs, ys, polygons):
    """True where (xs, ys) falls inside any of the polygons (even-odd rule per
    polygon, so holes are out)."""
    hit = np.zeros(xs.shape, bool)
    for rings in polygons:
        inside = np.zeros(xs.shape, bool)
        for ring in rings:
            pts = np.asarray(ring, float)[:, :2]
            x0, y0 = pts[:-1, 0], pts[:-1, 1]
            x1, y1 = pts[1:, 0], pts[1:, 1]
            for a, b, c, d in zip(x0, y0, x1, y1):
                crosses = (b > ys) != (d > ys)
                with np.errstate(divide="ignore", invalid="ignore"):
                    xcross = a + (ys - b) * (c - a) / (d - b)
                inside ^= crosses & (xs < xcross)
        hit |= inside
    return hit


def _footprint(row):
    geom = _get(row, "geometry")
    if geom:
        return _polygons(geom)
    bbox = _get(row, "bbox")
    if bbox is not None:
        return _polygons(list(bbox))
    return []


def coverage(scenes, area, by: str = "day"):
    """The fraction (0 to 1) of ``area`` that each date's scenes cover
    together, from the scenes' footprints (``geometry``, else ``bbox``): a
    pandas Series indexed by the date label, in time order.

    ``scenes`` is a ``stac.search`` result (or a list of its rows); ``area``
    a ``[west, south, east, north]`` box or a GeoJSON polygon (a Feature or
    FeatureCollection of them too, as ``stac.search`` takes), in degrees;
    ``by`` groups scenes as ``to_collection`` does ("day", "month", "year" or
    "time"). No pixels are read, so a footprint's edge counts as data.

    Example::

        s1 = stac.search("planetary-computer", "sentinel-1-rtc", bbox=area,
                         datetime="2019-01-01/2019-04-30")
        cov = stac.coverage(s1, area)
        cov[cov == 1]   # the dates whose scenes cover the whole area
    """
    import pandas as pd
    rows = [r for _, r in scenes.iterrows()] if hasattr(scenes, "iterrows") else list(scenes)
    area_polys = _polygons(area)
    pts = np.concatenate([np.asarray(r, float)[:, :2] for poly in area_polys for r in poly[:1]])
    w, s = pts.min(axis=0)
    e, n = pts.max(axis=0)
    xs, ys = np.meshgrid(np.linspace(w, e, GRID), np.linspace(s, n, GRID))
    inside = _inside(xs, ys, area_polys)
    xs, ys = xs[inside], ys[inside]
    groups: dict = {}
    for r in rows:
        label = label_of(_get(r, "datetime"), by)
        first = when(_get(r, "datetime"))
        got = groups.setdefault(label, [first, np.zeros(xs.shape, bool)])
        got[0] = min(got[0], first)
        got[1] |= _inside(xs, ys, _footprint(r))
    order = sorted(groups, key=lambda lb: groups[lb][0])
    total = max(len(xs), 1)
    return pd.Series([float(groups[lb][1].sum()) / total for lb in order], index=order, name="coverage")
