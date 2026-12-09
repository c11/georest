"""The source interface: what every kind of data gives the map, the charts,
the pictures and the reports.

Three questions cover every output geeViz makes: describe (what is in it),
render (an image of an area) and sample (numbers at points and inside
shapes). ``read`` is the raw pixels inside an area, which the default
statistics and transitions are built on; a source whose service can answer
faster (Earth Engine's reduceRegions, an ArcGIS histogram) overrides
``reduce`` or ``Collection.transitions`` instead.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import abc
import dataclasses
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from ._geom import features_of, geometry_of

#: The statistics ``reduce`` computes. "histogram" is class pixel counts and
#: areas; the rest are per band, and mean and stdDev weigh each pixel by its
#: ground area.
STATS = ("histogram", "mean", "median", "min", "max", "sum", "stdDev", "count")

TRANSITION_COLUMNS = ["from_label", "to_label", "from_value", "to_value", "pixels", "area_m2", "scale_m"]


@dataclasses.dataclass(frozen=True)
class SourceInfo:
    """What a source holds.

    classes: {band: {value: (name, "#rrggbb")}} for bands whose values are
    classes. resolution is in the units of crs."""
    bands: tuple
    dtype: str
    nodata: float | None
    classes: dict
    bounds_4326: tuple
    crs: str
    resolution: float
    kind: str = "raster"
    #: the pixel size in meters, when the source knows it
    resolution_m: float | None = None


@dataclasses.dataclass
class Window:
    """Pixels read inside an area.

    data: a masked array (bands, rows, cols); masked is nodata or outside
    the area. bounds: (left, bottom, right, top) in crs, so another source can
    be read on exactly this grid. pixel_area_m2: each pixel's ground area,
    (rows, cols) or (rows, 1). scale_m: the pixel size used, in meters.
    note: how the pixels were read when it matters to the answer (a source
    that sampled fewer cells than asked says so here), else None."""
    data: np.ma.MaskedArray
    bounds: tuple
    crs: str
    pixel_area_m2: np.ndarray
    scale_m: float
    note: str | None = None


def check_options(options: dict, known, source_name: str) -> None:
    """Refuse options a source does not understand, rather than ignore them."""
    unknown = sorted(set(options) - set(known))
    if unknown:
        takes = ", ".join(sorted(known)) if known else "no other options"
        raise TypeError("{} does not understand {}; it takes {}.".format(source_name, ", ".join(unknown), takes))


def _check_stat(stat):
    if stat not in STATS:
        raise ValueError("stat {!r} is not one of {}.".format(stat, ", ".join(STATS)))


def _areas(win: Window) -> np.ndarray:
    return np.broadcast_to(np.asarray(win.pixel_area_m2, dtype=float), win.data.shape[1:])


def _number(v):
    """An integer value as int (class values), anything else as float."""
    f = float(v)
    return int(f) if f.is_integer() else f


#: the most value combinations _unique_rows counts in a table rather than by sorting
_MAX_CODES = 1 << 22


def _unique_rows(cols):
    """(unique rows, each pixel's row) of value columns, as np.unique gives
    them (rows in lexicographic order). Class values (whole numbers over a
    modest range) are counted in a table of every combination, which takes
    a fraction of the time sorting millions of pixels does; anything else is
    sorted."""
    n = len(cols[0])
    if n:
        lows, spans = [], []
        for c in cols:
            lo, hi = float(c.min()), float(c.max())
            lows.append(lo)
            spans.append(hi - lo + 1)
        size = float(np.prod(spans))
        if size <= _MAX_CODES and all(lo.is_integer() for lo in lows) and all(
                np.array_equal(c, np.floor(c)) for c in cols):
            code = np.zeros(n, np.int64)
            for c, lo, span in zip(cols, lows, spans):
                code = code * int(span) + (c - lo).astype(np.int64)
            present = np.bincount(code, minlength=int(size)) > 0
            codes = np.flatnonzero(present)
            inv = (np.cumsum(present) - 1)[code]
            rows = np.empty((len(codes), len(cols)))
            rest = codes
            for k in range(len(cols) - 1, -1, -1):
                rows[:, k] = rest % int(spans[k]) + lows[k]
                rest = rest // int(spans[k])
            return rows, inv
    if len(cols) == 1:
        uniq, inv = np.unique(cols[0], return_inverse=True)
        return uniq[:, None], np.asarray(inv).ravel()
    uniq, inv = np.unique(np.stack(cols, axis=1), axis=0, return_inverse=True)
    return uniq, np.asarray(inv).ravel()


def summarize(win: Window, stat: str, info: SourceInfo) -> pd.DataFrame:
    """One statistic per band of a window, as ``Source.reduce`` returns it.
    A window read with a note (read coarsely) gives every row a "note"
    column saying so."""
    _check_stat(stat)
    area = _areas(win)
    rows = []
    for i, band in enumerate(info.bands[: win.data.shape[0]]):
        layer = win.data[i]
        keep = ~np.ma.getmaskarray(layer)
        vals = np.asarray(layer.data)[keep].astype(float)
        w = area[keep]
        if stat == "histogram":
            uniq, inv = _unique_rows([vals])
            uniq = uniq[:, 0]
            counts = np.bincount(inv, minlength=len(uniq))
            sums = np.bincount(inv, weights=w, minlength=len(uniq))
            total = float(sums.sum())
            names = info.classes.get(band) or {}
            for v, n, a in zip(uniq, counts, sums):
                v = _number(v)
                name = names.get(v)
                rows.append({"band": band, "value": v, "name": name[0] if name else None, "pixels": int(n),
                             "area_m2": float(a), "percent": 100.0 * a / total if total else np.nan,
                             "scale_m": float(win.scale_m)})
            continue
        n = len(vals)
        if not n:
            value = np.nan
        elif stat == "mean":
            value = float(np.average(vals, weights=w))
        elif stat == "stdDev":
            m = np.average(vals, weights=w)
            value = float(np.sqrt(np.average((vals - m) ** 2, weights=w)))
        elif stat == "median":
            value = float(np.median(vals))
        elif stat == "min":
            value = float(vals.min())
        elif stat == "max":
            value = float(vals.max())
        elif stat == "sum":
            value = float(vals.sum())
        else:  # count
            value = n
        row = {"band": band, stat: value, "scale_m": float(win.scale_m)}
        if stat != "count":
            row["count"] = n
        rows.append(row)
    cols = (["band", "value", "name", "pixels", "area_m2", "percent", "scale_m"] if stat == "histogram"
            else ["band", stat, "scale_m"] if stat == "count" else ["band", stat, "count", "scale_m"])
    df = pd.DataFrame(rows, columns=cols)
    if win.note:
        df["note"] = win.note
    return df


def _in_order(fn, items, max_workers):
    """fn over items in threads, results in item order."""
    items = list(items)
    if len(items) <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items)))) as pool:
        return list(pool.map(fn, items))


def _hold(barrier):
    import threading
    try:
        barrier.wait()
    except threading.BrokenBarrierError:
        pass


def started_pool(workers, name, initializer=None, ready=None) -> ThreadPoolExecutor:
    """A ThreadPoolExecutor of ``workers`` threads, every one started now
    (each running ``initializer`` first) rather than one at a time as work
    arrives; ``ready`` (a threading.Event) is set once all have started."""
    import threading
    pool = ThreadPoolExecutor(workers, thread_name_prefix=name, initializer=initializer)
    # one task per thread, each held until all have started
    barrier = threading.Barrier(workers, action=ready.set if ready is not None else None, timeout=60)
    for _ in range(workers):
        pool.submit(_hold, barrier)
    return pool


def batched(sources, one, many, max_workers, executor=None) -> list:
    """``one(source)`` for each source, in threads, results in source order;
    sources that read together (the same ``batch_key()``, such as the steps
    of one Zarr store) go to ``many(sources)`` as one group instead, which
    answers for each of them in order. The first unit (in order) that fails
    raises. ``executor`` (a ThreadPoolExecutor kept by the caller) runs the
    units instead of a new pool of max_workers threads."""
    units, where = [], {}
    for i, s in enumerate(sources):
        key_of = getattr(s, "batch_key", None)
        key = key_of() if key_of is not None else None
        if key is None:
            units.append([i])
        elif key in where:
            units[where[key]].append(i)
        else:
            where[key] = len(units)
            units.append([i])

    def run(unit):
        if len(unit) == 1:
            return [one(sources[unit[0]])]
        return list(many([sources[i] for i in unit]))

    out = [None] * len(sources)
    if executor is not None and len(units) > 1:
        results = list(executor.map(run, units))
    elif max_workers <= 1:
        results = [run(u) for u in units]
    else:
        results = _in_order(run, units, max_workers)
    for unit, got in zip(units, results):
        for i, r in zip(unit, got):
            out[i] = r
    return out


class Source(abc.ABC):
    """One layer of data: a raster file, a service, a feature set.

    Subclasses implement describe, render, read and sample_points; reduce
    is built on read, and is overridden only to answer faster."""

    #: options reduce accepts beyond its own arguments (Earth Engine's
    #: reducer, tile_scale, ...); others are refused
    reduce_options = frozenset()
    #: threads for per-feature reductions
    max_workers = 8
    #: True when a read on the source's own grid (no crs, bounds or shape)
    #: gives exactly the pixels a read asked for on that same grid gives, so
    #: ``Collection.transitions`` can read a period once and use it on both
    #: sides; a source that resamples on the way (a strided array read)
    #: leaves it False
    grid_reads_match = False
    #: True when reads go over the network (a remote file, a service), where
    #: reading a time lapse's frames on several threads at once pays; a
    #: local file is read faster on one
    reads_remote = True

    @abc.abstractmethod
    def describe(self) -> SourceInfo:
        """Bands, classes, extent and resolution."""

    @abc.abstractmethod
    def render(self, bounds, crs, width, height, viz, *, geometry=None, clip=False, outline=None, scale=None,
               transform=None) -> np.ndarray:
        """An image of ``bounds`` (in ``crs``) at ``width`` x ``height``,
        styled by ``viz``: uint8 (4, height, width), RGBA."""

    @abc.abstractmethod
    def read(self, geometry, *, crs=None, bounds=None, shape=None, scale=None) -> Window:
        """The pixels inside ``geometry``; with crs, bounds and shape, on
        exactly that grid."""

    @abc.abstractmethod
    def sample_points(self, lon, lat) -> pd.DataFrame:
        """Values at points: a "point" column (the point's index) then one
        column per band; NaN where there is no data."""

    def reduce(self, geometry, stat="mean", *, scale=None, label=None, **options) -> pd.DataFrame:
        """A statistic inside an area, per band (see ``STATS``).

        With ``label``, ``geometry`` is features and each gets its own rows,
        labeled by that property, in feature order."""
        check_options(options, self.reduce_options, type(self).__name__)
        _check_stat(stat)
        info = self.describe()
        feats = features_of(geometry, label) if label is not None else [(None, geometry_of(geometry))]

        def one(item):
            lb, geom = item
            df = summarize(self.read(geom, scale=scale), stat, info)
            if label is not None:
                df.insert(0, "label", lb)
            return df

        return pd.concat(_in_order(one, feats, self.max_workers), ignore_index=True)


class Collection:
    """Sources in order: frames of a time lapse, years of a series.

    ``items`` is ``{label: source}`` or a sequence of ``(label, source)``.
    Every answer has a "label" column naming the item, in item order (a
    per-feature reduction's own feature labels move to a "feature" column).
    """

    def __init__(self, items, max_workers=8):
        pairs = list(items.items()) if isinstance(items, dict) else [tuple(x) for x in items]
        if not pairs:
            raise ValueError("A Collection needs at least one source; it is empty.")
        for lb, src in pairs:
            if not isinstance(src, Source):
                raise TypeError(f"Collection item {lb!r} is not a Source: {src!r}.")
        self._items = pairs
        self.max_workers = max_workers

    @property
    def labels(self) -> list:
        return [lb for lb, _ in self._items]

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def _source(self, label):
        for lb, src in self._items:
            if lb == label:
                return src
        raise KeyError(f"No item labeled {label!r}; the labels are {self.labels}.")

    def describe(self) -> SourceInfo:
        return self._items[0][1].describe()

    def _each(self, fn):
        def run(item):
            lb, src = item
            df = fn(src)
            if "label" in df.columns:
                df = df.rename(columns={"label": "feature"})
            df.insert(0, "label", lb)
            return df

        return pd.concat(_in_order(run, self._items, self.max_workers), ignore_index=True)

    def sample_points(self, lon, lat) -> pd.DataFrame:
        return self._each(lambda s: s.sample_points(lon, lat))

    def reduce(self, geometry, stat="mean", **kwargs) -> pd.DataFrame:
        return self._each(lambda s: s.reduce(geometry, stat, **kwargs))

    def render_frames(self, bounds, crs, width, height, viz, **kwargs) -> list:
        return _in_order(lambda item: item[1].render(bounds, crs, width, height, viz, **kwargs), self._items,
                         self.max_workers)

    def transitions(self, geometry, pairs=None, *, scale=None, band=None, **options) -> pd.DataFrame:
        """Class changes between items: for each pair, the pixels (and
        ground area) going from each value to each value. The second item of
        a pair is read on the first's grid. ``pairs`` defaults to each item
        and the next; ``band`` to the first band."""
        check_options(options, set(), "Collection.transitions")
        if pairs is None:
            pairs = list(zip(self.labels, self.labels[1:]))
        geom = geometry_of(geometry)
        info = self.describe()
        bi = info.bands.index(band) if band is not None else 0
        # each pair's first item on its own grid, each read once (a period in
        # the middle of a series is the first of one pair and the second of
        # the one before)
        firsts = list(dict.fromkeys(a for a, _b in pairs))
        own = dict(zip(firsts, _in_order(lambda lb: self._source(lb).read(geom, scale=scale), firsts,
                                         self.max_workers)))

        def grid(w):
            return w.crs, tuple(w.bounds), tuple(w.data.shape[1:])

        def second(pair):
            """The pair's second item on the first's grid: its own read when
            that is on the same grid and the source reads a grid exactly."""
            la, lb = pair
            w1, sb = own[la], self._source(lb)
            w2 = own.get(lb)
            if w2 is not None and sb.grid_reads_match and grid(w2) == grid(w1):
                return w2
            return sb.read(geom, crs=w1.crs, bounds=w1.bounds, shape=tuple(w1.data.shape[1:]))

        resolved = [(a, b, own[a], w2) for (a, b), w2 in zip(pairs, _in_order(second, pairs, self.max_workers))]

        def one(item):
            la, lb, w1, w2 = item
            d1, d2 = w1.data[bi], w2.data[bi]
            keep = ~np.ma.getmaskarray(d1) & ~np.ma.getmaskarray(d2)
            v1 = np.asarray(d1.data)[keep].astype(float)
            v2 = np.asarray(d2.data)[keep].astype(float)
            w = _areas(w1)[keep]
            if not len(v1):
                return []
            uniq, inv = _unique_rows([v1, v2])
            counts = np.bincount(inv, minlength=len(uniq))
            sums = np.bincount(inv, weights=w, minlength=len(uniq))
            return [{"from_label": la, "to_label": lb, "from_value": _number(f), "to_value": _number(t),
                     "pixels": int(n), "area_m2": float(a), "scale_m": float(w1.scale_m)}
                    for (f, t), n, a in zip(uniq, counts, sums)]

        rows = [r for part in _in_order(one, resolved, self.max_workers) for r in part]
        return pd.DataFrame(rows, columns=TRANSITION_COLUMNS)
