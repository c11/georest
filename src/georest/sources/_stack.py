"""StackSource: several single-band sources as the bands of one, such as a
scene's red and near-infrared files, each read on the first one's grid.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses

import numpy as np
import pandas as pd

from ._base import Source, Window
from ._viz import colorize, plan_for


def _full(shape):
    return np.ma.MaskedArray(np.zeros(shape), mask=np.ones(shape, bool))


class StackSource(Source):
    """``sources`` is ``{band name: source}``; band k of the stack is the
    first band of source k. Reads put every source on the first one's grid,
    so files at different resolutions (Sentinel-2's 10 m and 20 m bands)
    line up."""

    def __init__(self, sources: dict):
        if not sources:
            raise ValueError("A StackSource needs at least one source.")
        self.sources = dict(sources)
        self.names = list(self.sources)

    @property
    def grid_reads_match(self):
        """Exact when each of its sources reads a grid exactly."""
        return all(getattr(s, "grid_reads_match", False) for s in self._all())

    @property
    def reads_remote(self):
        """Remote when any of its sources is."""
        return any(getattr(s, "reads_remote", True) for s in self._all())

    def __repr__(self):
        return f"StackSource({self.names})"

    def _all(self):
        return list(self.sources.values())

    def describe(self):
        infos = [s.describe() for s in self.sources.values()]
        first = infos[0]
        boxes = [i.bounds_4326 for i in infos]
        box = (max(b[0] for b in boxes), max(b[1] for b in boxes), min(b[2] for b in boxes), min(b[3] for b in boxes))
        return dataclasses.replace(first, bands=tuple(self.names), classes={}, bounds_4326=box)

    def _select(self, bands):
        return self.names if bands is None else list(bands)

    def tile_array(self, z, x, y, bands=None, resampling="nearest"):
        want = self._select(bands)
        parts = [self.sources[b].tile_array(z, x, y, [self.sources[b].describe().bands[0]], resampling=resampling)
                 for b in want]
        if all(p is None for p in parts):
            return None
        return np.ma.concatenate([p if p is not None else _full((1, 256, 256)) for p in parts], axis=0)

    def read_part(self, bounds, crs, width, height, bands=None, resampling="nearest"):
        want = self._select(bands)
        parts = [self.sources[b].read_part(bounds, crs, width, height, [self.sources[b].describe().bands[0]],
                                           resampling=resampling)
                 for b in want]
        if all(p is None for p in parts):
            return None
        shape = (1, int(height), int(width))
        return np.ma.concatenate([p if p is not None else _full(shape) for p in parts], axis=0)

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
        first = self.sources[self.names[0]]
        w0 = first.read(geometry, crs=crs, bounds=bounds, shape=shape, scale=scale)
        grid = {"crs": w0.crs, "bounds": w0.bounds, "shape": tuple(w0.data.shape[1:])}
        layers = [w0.data[:1]] + [self.sources[n].read(geometry, **grid).data[:1] for n in self.names[1:]]
        return Window(data=np.ma.concatenate(layers, axis=0), bounds=w0.bounds, crs=w0.crs,
                      pixel_area_m2=w0.pixel_area_m2, scale_m=w0.scale_m)

    def sample_points(self, lon, lat):
        out = None
        for name, src in self.sources.items():
            df = src.sample_points(lon, lat)
            col = df.iloc[:, 1]
            if out is None:
                out = pd.DataFrame({"point": df["point"]})
            out[name] = col.to_numpy()
        return out
