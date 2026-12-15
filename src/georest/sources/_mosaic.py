"""MosaicSource: several sources of one kind covering one area, such as the
Sentinel-2 tiles of one date; each pixel comes from the first source in
order that has data there.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses

import numpy as np

from ._base import Source, Window
from ._geom import geometry_of
from ._viz import colorize, plan_for


def _fill(acc, part):
    """acc with whole pixels taken from part where acc lacks any band and part
    has every band: a pixel's bands always come from one source, so a ratio of
    two bands (NDVI) never mixes two scenes."""
    if part is None:
        return acc
    if acc is None:
        return part.copy()
    am, pm = np.ma.getmaskarray(acc), np.ma.getmaskarray(part)
    take = (am.any(axis=0) & ~pm.any(axis=0))[None]
    data = np.where(take, np.asarray(part.data), np.asarray(acc.data))
    return np.ma.MaskedArray(data, mask=np.where(take, pm, am))


def _done(acc):
    return acc is not None and not np.ma.getmaskarray(acc).any(axis=0).any()


def _overlaps(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _bbox(geom):
    pts = []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            pts.append(c)
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)

    if geom.get("type") == "GeometryCollection":
        for g in geom.get("geometries") or []:
            walk(g.get("coordinates"))
    else:
        walk(geom.get("coordinates"))
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


class MosaicSource(Source):
    """``sources`` in priority order (for scenes of one date: least cloudy
    first). Bands, classes and the grid come from the first; the extent is
    all of them."""

    def __init__(self, sources):
        self.sources = list(sources)
        if not self.sources:
            raise ValueError("A MosaicSource needs at least one source.")

    @property
    def grid_reads_match(self):
        """Exact when each of its sources reads a grid exactly."""
        return all(getattr(s, "grid_reads_match", False) for s in self._all())

    @property
    def reads_remote(self):
        """Remote when any of its sources is."""
        return any(getattr(s, "reads_remote", True) for s in self._all())

    def __repr__(self):
        return f"MosaicSource({len(self.sources)} sources)"

    def _all(self):
        return self.sources

    def describe(self):
        infos = [s.describe() for s in self.sources]
        boxes = [i.bounds_4326 for i in infos]
        box = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
        return dataclasses.replace(infos[0], bounds_4326=box)

    def tile_array(self, z, x, y, bands=None, resampling="nearest"):
        acc = None
        for s in self.sources:
            acc = _fill(acc, s.tile_array(z, x, y, bands, resampling=resampling))
            if _done(acc):
                break
        return acc

    def read_part(self, bounds, crs, width, height, bands=None, resampling="nearest"):
        acc = None
        for s in self.sources:
            acc = _fill(acc, s.read_part(bounds, crs, width, height, bands, resampling=resampling))
            if _done(acc):
                break
        return acc

    def tile(self, z, x, y, plan):
        from ..cog._source import tile_png
        return tile_png(self.tile_array(z, x, y, plan.bands, resampling=plan.resampling), plan)

    def render(self, bounds, crs, width, height, viz, *, geometry=None, clip=False, outline=None, scale=None,
               transform=None):
        from ..cog._source import finish_render
        plan = plan_for(viz, self.describe())
        data = self.read_part(bounds, crs, width, height, plan.bands, resampling=plan.resampling)
        rgba = colorize(data, plan) if data is not None else np.zeros((4, int(height), int(width)), np.uint8)
        return finish_render(rgba, bounds, crs, width, height, geometry, clip, outline)

    def read(self, geometry, *, crs=None, bounds=None, shape=None, scale=None):
        geom = geometry_of(geometry)
        if crs is None or bounds is None or shape is None:
            # the grid: the first source (in order) that reaches the area
            box = _bbox(geom)
            base = next((s for s in self.sources if _overlaps(s.describe().bounds_4326, box)), self.sources[0])
            w0 = base.read(geom, crs=crs, bounds=bounds, shape=shape, scale=scale)
            crs, bounds, shape = w0.crs, w0.bounds, tuple(w0.data.shape[1:])
            areas, scale_m = w0.pixel_area_m2, w0.scale_m
        else:
            areas = scale_m = None
        acc = None
        for s in self.sources:
            try:
                w = s.read(geom, crs=crs, bounds=bounds, shape=shape)
            except Exception as e:
                # a source that does not reach the area adds nothing; any other
                # failure (an expired link, a refused read) is not hidden
                if type(e).__name__ != "TileOutsideBounds":
                    raise
                continue
            if areas is None:
                areas, scale_m = w.pixel_area_m2, w.scale_m
            acc = _fill(acc, w.data)
            if _done(acc):
                break
        if acc is None:
            raise ValueError("No source of the mosaic reaches this area.")
        return Window(data=acc, bounds=tuple(bounds), crs=crs, pixel_area_m2=areas, scale_m=scale_m)

    def sample_points(self, lon, lat):
        out = None
        for s in self.sources:
            df = s.sample_points(lon, lat)
            if out is None:
                out = df.copy()
                continue
            for col in out.columns[1:]:
                if col in df:
                    out[col] = out[col].where(out[col].notna(), df[col])
            if not out.iloc[:, 1:].isna().any().any():
                break
        return out
