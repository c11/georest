"""Opening multidimensional data as georest sources: Zarr stores (v2 and
v3, consolidated metadata when present, GeoZarr multiscales), NetCDF and
HDF5 files, Kerchunk references, and xarray objects, from local paths,
``https://``, ``gs://``, ``s3://`` and ``az://``.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import io
import os
import sys
import warnings

import numpy as np
import pandas as pd

from ..sources import Collection, Source
from ._detect import NETCDF_EXTENSIONS, is_xarray, kind_of
from ._source import ArraySource, _axis_dims, _Grid

_ACCEPTED = ("a Zarr store (.zarr), a NetCDF or HDF5 file (.nc, .nc4, .h5, .hdf5), a Kerchunk reference "
             "(.json), as a local path or an https://, gs://, s3:// or az:// URL, or an xarray Dataset or DataArray")


class ArrayCollection(Collection):
    """The steps of a dataset along one dimension (a time series, levels),
    one ArraySource each, labeled by the dimension's values: dates as
    ``YYYY-MM-DD`` (with the time when the steps are within a day).

    ``dim`` is the dimension, ``values`` its coordinate values in item
    order. ``select`` picks some of the steps."""

    def __init__(self, items, dim, values, max_workers=8):
        super().__init__(items, max_workers=max_workers)
        self.dim = dim
        self.values = list(values)

    def _index(self):
        return pd.Index(self.values)

    def _steps(self):
        """The items' sources when they are steps of one dataset (read
        together: a chunk holding several steps is read once), else None."""
        sources = [src for _lb, src in self]
        if all(isinstance(s, ArraySource) for s in sources) and ArraySource._batch(sources):
            return sources
        return None

    def _labeled(self, dfs):
        parts = []
        for (lb, _src), df in zip(self, dfs):
            if "label" in df.columns:
                df = df.rename(columns={"label": "feature"})
            df = df.copy()
            df.insert(0, "label", lb)
            parts.append(df)
        return pd.concat(parts, ignore_index=True)

    def sample_points(self, lon, lat) -> pd.DataFrame:
        sources = self._steps()
        if sources is None:
            return super().sample_points(lon, lat)
        return self._labeled(ArraySource.sample_points_many(sources, lon, lat))

    def reduce(self, geometry, stat="mean", **kwargs) -> pd.DataFrame:
        sources = self._steps()
        if sources is None or set(kwargs) - {"scale"}:
            return super().reduce(geometry, stat, **kwargs)
        return self._labeled(ArraySource.reduce_many(sources, geometry, stat, scale=kwargs.get("scale")))

    def _position(self, which):
        """The item position for a label, a coordinate value or a position."""
        labels = [str(lb) for lb in self.labels]
        if isinstance(which, str) and which in labels:
            return labels.index(which)
        idx = self._index()
        if isinstance(which, (int, np.integer)) and not isinstance(which, bool) and not (
                pd.api.types.is_integer_dtype(idx) or pd.api.types.is_float_dtype(idx)):
            n = len(self.labels)
            if not -n <= int(which) < n:
                raise IndexError(f"Step {which} is out of range: {self.dim} has {n} steps.")
            return int(which) % n
        try:
            if isinstance(idx, pd.DatetimeIndex):
                which = pd.Timestamp(which)
            loc = idx.get_loc(which)
        except (KeyError, TypeError, ValueError):
            loc = None
        if isinstance(loc, (int, np.integer)):
            return int(loc)
        starts = [i for i, lb in enumerate(labels) if lb.startswith(str(which))]
        if len(starts) == 1:
            return starts[0]
        raise KeyError(f"No step {which!r} along {self.dim}; the steps are {', '.join(labels)}.")

    def select(self, which) -> ArrayCollection:
        """Some of the steps: a label or value (``"2024-07-01"``), a position
        (``0``, ``-1``), a list of those, or a slice of labels or values
        (``slice("2024-07-01", "2024-07-31")``, both ends included) or of
        positions. The steps stay in their order."""
        if which is None:
            return self
        if isinstance(which, slice):
            start, stop = which.start, which.stop
            ints = all(v is None or (isinstance(v, (int, np.integer)) and not isinstance(v, bool))
                       for v in (start, stop))
            idx = self._index()
            if ints and not (pd.api.types.is_integer_dtype(idx) or pd.api.types.is_float_dtype(idx)):
                picked = list(range(len(self.labels)))[which]
            else:
                lo = 0 if start is None else self._bound(start, "left")
                hi = len(self.labels) if stop is None else self._bound(stop, "right")
                picked = list(range(lo, hi))[::which.step or 1]
        elif isinstance(which, (list, tuple)):
            picked = [self._position(w) for w in which]
        else:
            picked = [self._position(which)]
        if not picked:
            raise ValueError(f"{which!r} picks none of the steps along {self.dim}; they are "
                             f"{', '.join(map(str, self.labels))}.")
        items = list(self)
        return ArrayCollection([items[i] for i in picked], self.dim, [self.values[i] for i in picked],
                               max_workers=self.max_workers)

    def _bound(self, v, side):
        idx = self._index()
        if isinstance(idx, pd.DatetimeIndex):
            t = pd.Timestamp(v)
            if side == "right" and isinstance(v, str) and len(v) <= 10:
                t = t + pd.Timedelta(days=1) - pd.Timedelta(1, "ns")  # a whole day
            return int(idx.searchsorted(t, side=side))
        try:
            return int(idx.searchsorted(v, side=side))
        except TypeError:
            labels = [str(lb) for lb in self.labels]
            return int(np.searchsorted(labels, str(v), side=side))


# ---- the dataset ----

def _as_dataset(data):
    if not is_xarray(data):
        raise TypeError(f"Expected an xarray Dataset or DataArray; got {type(data).__name__}.")
    if type(data).__name__ == "DataArray":
        return data.to_dataset(name=data.name if data.name is not None else "value")
    return data


def _gridded(ds):
    return [v for v in ds.data_vars if ds[v].ndim >= 2 and _axis_dims(ds[v]) is not None]


def _pick_variables(ds, variable, name):
    """The variables to use: those asked for, or every one on the first
    gridded variable's dimensions."""
    gridded = _gridded(ds)
    if variable is None:
        if not gridded:
            raise ValueError(f"{name} has no variable on an x and y grid; its variables are "
                             f"{', '.join(map(str, ds.data_vars)) or 'none'}.")
        dims = ds[gridded[0]].dims
        return [v for v in gridded if ds[v].dims == dims]
    wanted = [variable] if isinstance(variable, str) else list(variable)
    missing = [v for v in wanted if v not in ds.data_vars]
    if missing:
        raise KeyError(f"No variable {', '.join(map(str, missing))} in {name}; the variables are "
                       f"{', '.join(map(str, gridded or ds.data_vars))}.")
    dims = ds[wanted[0]].dims
    other = [v for v in wanted if ds[v].dims != dims]
    if other:
        raise ValueError(f"{', '.join(other)} and {wanted[0]} are on different dimensions ({ds[other[0]].dims} and "
                         f"{dims}); open them separately.")
    return wanted


def _position(ds, dim, value):
    """The position along dim of a coordinate value (nearest for numbers),
    or of a position when the coordinate is not numeric."""
    if dim in ds.indexes:
        idx = ds.indexes[dim]
        if isinstance(value, (int, np.integer)) and not isinstance(value, bool) and not (
                pd.api.types.is_integer_dtype(idx) or pd.api.types.is_float_dtype(idx)):
            return int(value) % len(idx)
        try:
            if isinstance(idx, pd.DatetimeIndex):
                value = pd.Timestamp(value)
            loc = idx.get_loc(value)
            if isinstance(loc, (int, np.integer)):
                return int(loc)
        except (KeyError, TypeError, ValueError):
            pass
        if pd.api.types.is_numeric_dtype(idx) or isinstance(idx, pd.DatetimeIndex):
            try:
                return int(idx.get_indexer([value], method="nearest")[0])
            except (TypeError, ValueError):
                pass
        raise KeyError(f"No {dim} {value!r}; the values are {', '.join(map(str, idx))}.")
    return int(value)


def _step_of(ds, var, grid, select):
    """({dim: position} picked by select, the dimensions left to step along)."""
    unknown = [d for d in select if d not in var.dims]
    if unknown:
        raise KeyError(f"select names {', '.join(map(str, unknown))}, which "
                       f"{var.name} does not have; its dimensions are {', '.join(map(str, var.dims))}.")
    step = {d: _position(ds, d, v) for d, v in select.items()}
    rest = [d for d in var.dims if d not in (grid.ydim, grid.xdim) and d not in step and var.sizes[d] > 1]
    for d in var.dims:  # a dimension of one step is that step
        if d not in (grid.ydim, grid.xdim) and d not in step and var.sizes[d] == 1:
            step[d] = 0
    return step, rest


def _labels(values) -> list:
    v = np.asarray(values)
    if np.issubdtype(v.dtype, np.datetime64):
        t = pd.DatetimeIndex(v)
        if (t == t.normalize()).all():
            fmt = "%Y-%m-%d"
        elif (t.second == 0).all() and (t.microsecond == 0).all():
            fmt = "%Y-%m-%dT%H:%M"
        else:
            fmt = "%Y-%m-%dT%H:%M:%S"
        return [x.strftime(fmt) for x in t]
    out = []
    for x in v.tolist():
        if isinstance(x, float) and x.is_integer():
            x = int(x)
        out.append(str(x))
    return out


def _cut(ds, levels, dim, which):
    """``ds`` (and its coarser levels) cut to some steps along ``dim``: a
    slice of positions, or of values or labels (both ends included; dates as
    pandas reads them, so ``slice("2024-07-01", "2024-07-03")`` is every step
    of those three days), or a list of either."""
    if dim not in ds.dims:
        raise KeyError(f"select names {dim!r}, which the data does not have; its dimensions are "
                       f"{', '.join(map(str, ds.dims))}.")
    ints = lambda v: isinstance(v, (int, np.integer)) and not isinstance(v, bool)  # noqa: E731
    idx = ds.indexes.get(dim)
    numeric = idx is not None and (pd.api.types.is_integer_dtype(idx) or pd.api.types.is_float_dtype(idx))
    if isinstance(which, slice):
        if all(v is None or ints(v) for v in (which.start, which.stop)) and not numeric:
            stop = None if which.stop is None else which.stop + 1  # both ends included, as for labels
            pick = lambda d: d.isel({dim: slice(which.start, stop, which.step)})  # noqa: E731
        else:
            pick = lambda d: d.sel({dim: which})  # noqa: E731
    else:
        pos = [_position(ds, dim, w) for w in which]
        pick = lambda d: d.isel({dim: pos})  # noqa: E731
    cut = pick(ds)
    if not cut.sizes.get(dim):
        raise KeyError(f"select {dim}={which!r} picks no steps; {dim} runs from {_labels(ds[dim].values[:1])[0]} "
                       f"to {_labels(ds[dim].values[-1:])[0]}." if dim in ds.coords else
                       f"select {dim}={which!r} picks no steps.")
    return cut, [pick(lv) for lv in levels or []]


def from_dataset(ds, variable=None, *, select=None, crs=None, name="the data", levels=None):
    """An ArraySource, or an ArrayCollection along the one dimension beyond
    x and y that ``select`` leaves (one item per step). ``levels`` are
    coarser copies of ``ds`` (GeoZarr multiscales) used for zoomed-out
    views."""
    variables = _pick_variables(ds, variable, name)
    select = dict(select or {})
    # a slice or list of steps keeps that dimension, cut to those steps (a time lapse of them)
    for dim in [d for d, v in select.items() if isinstance(v, (slice, list, tuple))]:
        ds, levels = _cut(ds, levels, dim, select.pop(dim))
    grid = _Grid(ds, variables, crs=crs, name=name)
    grids = [grid] + [_Grid(lv, variables, crs=crs if crs is not None else grid.crs, name=name)
                      for lv in levels or []]
    step, rest = _step_of(ds, ds[variables[0]], grid, select)
    if not rest:
        return ArraySource._of(grids, step, name)
    if len(rest) > 1:
        raise ValueError(f"{variables[0]} in {name} has {', '.join(map(str, rest))} beyond its x and y; a "
                         f"Collection steps along one of them. Pick a step of the others: "
                         f"select={{{rest[1]!r}: ...}}.")
    dim = rest[0]
    values = ds[dim].values if dim in ds.coords else np.arange(ds.sizes[dim])
    items = [(lb, ArraySource._of(grids, {**step, dim: i}, name)) for i, lb in enumerate(_labels(values))]
    return ArrayCollection(items, dim, list(values))


# ---- stores and files ----

def _fsspec_options(url, storage_options):
    """fsspec options for a store URL, as georest.storage reads them
    (endpoint_url for an S3-compatible store)."""
    opts = dict(storage_options or {})
    if url.startswith("s3://") and "endpoint_url" in opts:
        opts.setdefault("client_kwargs", {})["endpoint_url"] = opts.pop("endpoint_url")
    return opts


def _remote(src) -> bool:
    s = str(src)
    return "://" in s and len(s.split("://", 1)[0]) > 1 and not s.startswith("file://")


def _store_url(src):
    s = str(src)
    return "az://" + s.split("://", 1)[1] if s.startswith("abfs://") else s


class _ChunkCache:
    """Remote Zarr chunk bytes by (store, key, byte range), least recently
    used dropped first, within ``georest.multidim.ZARR_CACHE_BYTES`` and
    ``ZARR_CACHE_SECONDS``. Shared by every store this process opens; a
    request for bytes already being fetched waits for that fetch."""

    def __init__(self):
        import collections
        import threading
        self.items = collections.OrderedDict()  # key -> (bytes, time)
        self.size = 0
        self.lock = threading.Lock()
        self.pending = {}  # key -> asyncio future, on zarr's event loop

    @staticmethod
    def limits():
        md = sys.modules["georest.multidim"]
        return md.ZARR_CACHE_BYTES, md.ZARR_CACHE_SECONDS

    def take(self, key):
        import time
        limit, seconds = self.limits()
        with self.lock:
            hit = self.items.get(key)
            if hit is None:
                return None
            if limit <= 0 or time.monotonic() - hit[1] > seconds:
                self.size -= len(hit[0])
                del self.items[key]
                return None
            self.items.move_to_end(key)
            return hit[0]

    def put(self, key, data):
        import time
        limit, _seconds = self.limits()
        if limit <= 0 or len(data) > limit // 4:
            return
        with self.lock:
            old = self.items.pop(key, None)
            if old is not None:
                self.size -= len(old[0])
            self.items[key] = (data, time.monotonic())
            self.size += len(data)
            while self.size > limit and self.items:
                _k, (b, _t) = self.items.popitem(last=False)
                self.size -= len(b)


_CHUNKS = _ChunkCache()
_METADATA = (".json", ".zarray", ".zattrs", ".zgroup", ".zmetadata")


def _buffer(prototype, data):
    if prototype is None:
        from zarr.core.buffer import default_buffer_prototype
        prototype = default_buffer_prototype()
    return prototype.buffer.from_bytes(data)


def _cached_store(url, storage_options):
    """A read-only Zarr store at url (fsspec) whose chunk reads go through
    the process's chunk cache."""
    import asyncio

    from zarr.storage import FsspecStore, WrapperStore

    class CachedStore(WrapperStore):
        async def get(self, key, prototype=None, byte_range=None):
            if key.endswith(_METADATA):
                return await self._store.get(key, prototype, byte_range)
            ck = (url, key, repr(byte_range))
            data = _CHUNKS.take(ck)
            if data is None:
                loop = asyncio.get_running_loop()
                fut = _CHUNKS.pending.get(ck)
                if fut is not None and fut.get_loop() is loop:
                    data = await asyncio.shield(fut)
                else:
                    fut = loop.create_future()
                    _CHUNKS.pending[ck] = fut
                    try:
                        buf = await self._store.get(key, prototype, byte_range)
                        data = None if buf is None else buf.to_bytes()
                        fut.set_result(data)
                    except BaseException as e:
                        fut.set_exception(e)
                        fut.exception()  # retrieved: waiters re-raise it
                        raise
                    finally:
                        _CHUNKS.pending.pop(ck, None)
                    if data is not None:
                        _CHUNKS.put(ck, data)
            if data is None:
                return None
            return _buffer(prototype, data)

        async def get_ranges(self, key, byte_ranges, *, prototype, **options):
            """Chunks inside a shard (read by byte range, as NOAA's GFS
            analysis stores them): each range from the cache, from a fetch
            already under way, or fetched with the others missing (merged
            into as few requests as the store makes), then kept."""
            loop = asyncio.get_running_loop()
            hits, waits, misses = [], [], []
            for i, r in enumerate(byte_ranges):
                ck = (url, key, repr(r))
                data = _CHUNKS.take(ck)
                fut = _CHUNKS.pending.get(ck)
                if data is not None:
                    hits.append((i, _buffer(prototype, data)))
                elif fut is not None and fut.get_loop() is loop:
                    waits.append((i, fut))
                else:
                    fut = loop.create_future()
                    _CHUNKS.pending[ck] = fut
                    misses.append((i, r, ck, fut))
            if hits:
                yield hits
            try:
                if misses:
                    async for group in self._store.get_ranges(key, [m[1] for m in misses], prototype=prototype,
                                                              **options):
                        out = []
                        for j, buf in group:
                            i, _r, ck, fut = misses[j]
                            data = None if buf is None else buf.to_bytes()
                            if data is not None:
                                _CHUNKS.put(ck, data)
                            fut.set_result(data)
                            _CHUNKS.pending.pop(ck, None)
                            out.append((i, buf))
                        yield out
            finally:
                for _i, _r, ck, fut in misses:  # a fetch that failed or was abandoned
                    if not fut.done():
                        fut.set_exception(OSError(f"Reading {key} did not finish."))
                        fut.exception()  # retrieved: waiters re-raise it
                    _CHUNKS.pending.pop(ck, None)
            for i, fut in waits:
                data = await asyncio.shield(fut)
                if data is None:
                    # as zarr's own get_ranges says so (zarr 3 runs on Python 3.11 and later)
                    import builtins
                    raise builtins.ExceptionGroup(f"No {key} in the store", [FileNotFoundError(key)])
                yield [(i, _buffer(prototype, data))]

    return CachedStore(FsspecStore.from_url(url, storage_options=storage_options, read_only=True))


def _open_zarr(src, storage_options):
    import xarray as xr
    kw = {"engine": "zarr", "chunks": None, "decode_coords": "all", "consolidated": None}
    if _remote(src):
        url = _store_url(src).rstrip("/")
        opts = _fsspec_options(src, storage_options)
        if _ChunkCache.limits()[0] > 0:
            path = _cached_store(url, opts)
        else:
            kw["storage_options"] = opts
            path = url
    else:
        path = os.fspath(src)
        if not os.path.isdir(path):
            raise FileNotFoundError(f"No Zarr store at {src}.")
    with warnings.catch_warnings():
        # zarr warns that consolidated metadata is not in the v3 spec yet
        warnings.filterwarnings("ignore", message=".*[Cc]onsolidated metadata.*")
        ds = xr.open_dataset(path, **kw)
        levels = _multiscale_paths(ds.attrs)
        if not levels:
            return ds, []
        opened = [xr.open_dataset(path, group=p, **kw) for p in levels]
    return opened[0], opened[1:]


def _multiscale_paths(attrs):
    """The level groups of a GeoZarr (or OME-style) multiscales attribute,
    finest first as listed."""
    ms = attrs.get("multiscales")
    if not ms:
        return []
    if isinstance(ms, dict):
        layout = ms.get("layout") or ms.get("datasets") or []
        return [str(x.get("asset") or x.get("id") or x.get("path")) for x in layout
                if isinstance(x, dict) and (x.get("asset") or x.get("id") or x.get("path"))]
    if isinstance(ms, list) and ms and isinstance(ms[0], dict):
        return [str(d["path"]) for d in ms[0].get("datasets") or [] if isinstance(d, dict) and d.get("path")]
    return []


def _engine(head: bytes):
    if head[:3] == b"CDF":
        return "scipy"  # classic NetCDF (version 3)
    if head[:8] == b"\x89HDF\r\n\x1a\n":
        return "h5netcdf"
    return None


def _open_netcdf(src, storage_options):
    import xarray as xr
    kw = {"chunks": None, "decode_coords": "all"}
    if not _remote(src):
        path = os.fspath(src)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"No file at {src}.")
        with open(path, "rb") as fh:
            engine = _engine(fh.read(8))
        if engine is None:
            raise ValueError(f"{src} is not a NetCDF or HDF5 file (it does not start like one). If it is HDF4 or "
                             "another GDAL format, add it as a raster (georest.cog.COGSource).")
        return xr.open_dataset(path, engine=engine, **kw)
    from ..storage import filesystem
    url = _store_url(src)
    fs = filesystem(url, _fsspec_options(url, storage_options) if url.startswith("s3://") else storage_options)
    key = url if url.startswith(("http://", "https://")) else url.split("://", 1)[1]
    try:
        size = fs.size(key)
    except Exception:  # noqa: BLE001 - unknown size: refused below, as for a COG
        size = None
    limit = sys.modules["georest.cog"].REMOTE_NON_COG_MAX_BYTES
    name = os.path.basename(key.rstrip("/")) or "data.nc"
    fix = (f"Copy it once (georest.storage.download({src!r}, {name!r})) and open the local file, which is read in "
           f"place, or convert it to Zarr (xarray.open_dataset({name!r}).to_zarr('gs://bucket/{os.path.splitext(name)[0]}"
           ".zarr')) and add the store, which is read a chunk at a time.")
    if size is None or size > limit:
        what = "unknown size" if size is None else f"{size:,} bytes"
        raise ValueError(f"{src} is a NetCDF or HDF5 file of {what}, over the {limit:,} byte limit for remote files "
                         "not laid out for partial reads (georest.cog.REMOTE_NON_COG_MAX_BYTES, raise it to accept "
                         f"the cost), so it is not served: each view would read most of the file. {fix}")
    warnings.warn(f"{src} is a NetCDF or HDF5 file, not laid out for partial reads over the network, so it is "
                  f"read whole ({size:,} bytes) into memory. It is served anyway because it is small. {fix}",
                  UserWarning, stacklevel=3)
    data = fs.cat_file(key)
    engine = _engine(data[:8])
    if engine is None:
        raise ValueError(f"{src} is not a NetCDF or HDF5 file (it does not start like one).")
    return xr.open_dataset(io.BytesIO(data), engine=engine, **kw)


def _open_kerchunk(src, storage_options):
    import fsspec
    import xarray as xr
    url = _store_url(src)
    opts = _fsspec_options(url, storage_options) if _remote(url) else {}
    fs = fsspec.filesystem("reference", fo=url if _remote(url) else os.fspath(src), target_options=opts,
                           remote_options=dict(storage_options or {}), skip_instance_cache=True)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*[Cc]onsolidated metadata.*")
        return xr.open_dataset(fs.get_mapper(""), engine="zarr", chunks=None, decode_coords="all",
                               consolidated=False, zarr_format=2)


def open_multidim(src, variable=None, *, select=None, crs=None, storage_options=None):
    """Multidimensional data as georest sources, read in place.

    ``src`` is a Zarr store (v2 or v3; consolidated metadata is used when
    there is some; a GeoZarr store's multiscale levels draw zoomed-out
    views), a NetCDF or HDF5 file, a Kerchunk reference (a JSON file of
    byte ranges in other files, read as Zarr), as a local path or a URL
    (``https://``, ``gs://``, ``s3://``, ``az://``), or an xarray Dataset or
    DataArray.

    Each variable is a band. With a dimension beyond x and y (time, a
    level), the result is a Collection with one source per step, labeled by
    the dimension's values (dates as ``YYYY-MM-DD``); without one, a single
    ArraySource. ``select`` picks a step of any dimension
    (``{"level": 500}``), and must leave at most one to step along.

    ``variable`` names one variable or a list (default: every variable on
    the first one's grid); ``crs`` gives the coordinate system when the
    data does not say it; ``storage_options`` opens a store (fsspec
    options: ``endpoint_url`` for an S3-compatible store, ``anon=True``
    for a public bucket, ``account_name`` for Azure, ...).

    Zarr is never converted or downloaded whole: only the chunks a view or
    a statistic needs are read. Remote NetCDF and HDF5 files are not laid
    out for partial reads, so they follow the rule for remote files that
    are not COGs: one up to ``georest.cog.REMOTE_NON_COG_MAX_BYTES`` is read
    with a warning, a larger one is refused with how to fix it. Local files
    are read in place.

    Example::

        from georest.cloud import sourcecoop
        from georest.multidim import open_multidim

        # NOAA's GFS analysis as Zarr, found on Source Cooperative
        found = sourcecoop.search("NOAA GFS analysis")
        gfs = found[found["format"] == "zarr"].iloc[0]
        store = sourcecoop.files(gfs["id"], "*.zarr/zarr.json")["url"].iloc[0].rsplit("/zarr.json", 1)[0]
        july_1 = slice("2025-07-01T00:00", "2025-07-01T23:00")
        temps = open_multidim(store, "temperature_2m", select={"time": july_1})
        temps.labels            # one per hour of July 1, 2025
        temps.sample_points([-105.1], [40.6])
    """
    if isinstance(src, (Source, Collection)):
        return src
    if is_xarray(src):
        return from_dataset(_as_dataset(src), variable, select=select, crs=crs, name="the xarray data")
    kind = kind_of(src, storage_options)
    name = str(src)
    if kind == "zarr":
        ds, levels = _open_zarr(src, storage_options)
        return _remote_reads(from_dataset(ds, variable, select=select, crs=crs, name=name, levels=levels), src)
    if kind == "netcdf":
        return from_dataset(_open_netcdf(src, storage_options), variable, select=select, crs=crs, name=name)
    if kind == "kerchunk" or str(src).lower().split("?")[0].endswith(".json"):
        # a reference's byte ranges are in other files, usually remote
        return _remote_reads(from_dataset(_open_kerchunk(src, storage_options), variable, select=select, crs=crs,
                                          name=name), "https://")
    raise ValueError(f"Cannot tell what {src!r} is. open_multidim takes {_ACCEPTED}.")


def _remote_reads(opened, src):
    """Mark the sources of a store opened from a URL as reading over the
    network (a remote NetCDF is read into memory whole, so it is not)."""
    if _remote(src):
        for s in ([opened] if isinstance(opened, ArraySource) else [s for _lb, s in opened]):
            s.reads_remote = True
    return opened


#: viz keys the map takes out for opening the data (the rest style it)
MAP_KEYS = ("variable", "time", "select", "storage_options", "crs")


def open_for_map(obj, viz, timelapse=False):
    """The source (or, for a time lapse, the Collection) Map.addLayer and
    Map.addTimeLapse draw for multidimensional data, taking ``variable``,
    ``time``, ``select``, ``storage_options`` and ``crs`` out of ``viz``.

    ``time`` picks steps (a label, a value, a position, a list or a slice;
    see ``ArrayCollection.select``). A layer draws one step: ``time`` when
    given, else the first. A time lapse plays every step ``time`` picks,
    or all of them."""
    opened = open_multidim(obj, viz.pop("variable", None), select=viz.pop("select", None), crs=viz.pop("crs", None),
                           storage_options=viz.pop("storage_options", None))
    which = viz.pop("time", None)
    if not isinstance(opened, Collection):
        if timelapse:
            raise ValueError(f"{_short(obj)} has no time (or other) dimension beyond x and y to play as a time "
                             "lapse; add it with Map.addLayer.")
        if which is not None:
            raise ValueError(f"{_short(obj)} has no time dimension, so viz['time'] picks nothing; leave it out.")
        return opened
    picked = opened.select(which) if isinstance(opened, ArrayCollection) else opened
    if timelapse:
        return picked
    if which is not None and len(picked) > 1:
        raise ValueError(f"A layer draws one step, and viz['time'] picks {len(picked)} "
                         f"({', '.join(map(str, picked.labels))}); pick one, or use Map.addTimeLapse.")
    return list(picked)[0][1]


def _short(obj):
    return "This xarray data" if is_xarray(obj) else str(obj)


def is_netcdf_asset(href, media_type) -> bool:
    """A STAC asset that is NetCDF or HDF5 (by media type or file name)."""
    from ._detect import NETCDF_TYPES
    t = str(media_type or "").lower()
    if any(t.startswith(x) for x in NETCDF_TYPES if x != "application/x-hdf"):
        return True
    path = str(href or "").split("?")[0].lower().rstrip("/")
    return path.endswith(NETCDF_EXTENSIONS)
