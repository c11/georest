"""georest.multidim: multidimensional rasters (Zarr, NetCDF, HDF5, Kerchunk
references, xarray) as georest sources, read in place.

A variable is a band; a dimension beyond x and y (time, a level) makes a
Collection, one source per step, labeled by its values. They go on a
georest map (``Map.addLayer``, ``Map.addTimeLapse``) and into the analysis
helpers like any COG.

- Zarr (v2 and v3, consolidated metadata when present) from a local
  folder, ``https://``, ``gs://``, ``s3://`` or ``az://``: never converted
  or downloaded whole, and exempt from the COG checks. Zoomed-out views
  use a GeoZarr store's multiscale levels when it has them; otherwise a
  read takes at most ``MAX_READ_CHUNKS`` chunks, every so many cells, and
  says it was read coarsely.
- NetCDF and HDF5: local files are read in place; remote ones are not laid
  out for partial reads, so they follow the rule for remote files that are
  not COGs (small with a warning, large refused, naming the fix).
- Kerchunk (virtual Zarr) references: a JSON file of byte ranges in other
  files, read as Zarr, in place.
- GRIB2 is read by GDAL through ``georest.cog.COGSource``, as HRRR and GFS
  are.

Example::

    from georest.cloud import sourcecoop
    from georest.multidim import open_multidim
    from georest.view import Map

    # NOAA's GFS analysis as Zarr, found on Source Cooperative
    found = sourcecoop.search("NOAA GFS analysis")
    gfs = found[found["format"] == "zarr"].iloc[0]
    store = sourcecoop.files(gfs["id"], "*.zarr/zarr.json")["url"].iloc[0].rsplit("/zarr.json", 1)[0]
    july_1 = slice("2025-07-01T00:00", "2025-07-01T23:00")
    temps = open_multidim(store, "temperature_2m", select={"time": july_1})
    Map.addTimeLapse(store, {"variable": "temperature_2m", "time": july_1, "min": -10, "max": 35,
                             "palette": ["2166ac", "f7f7f7", "b2182b"]})

xarray, zarr, h5netcdf and h5py come with georest.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
#: The most stored chunks one read (a tile, a statistic) takes; a view that
#: would take more is read coarsely, every so many cells, and says so.
#: Raise it to read more of a store at once.
MAX_READ_CHUNKS = 256

#: Bytes of a remote Zarr store's chunks kept in memory, most recently used
#: first, for up to ZARR_CACHE_SECONDS: a time lapse's frames are steps of
#: one store, and a chunk often holds many steps (NOAA's GFS analysis keeps
#: 1440 hours in each), so every frame's tiles draw from the same chunks.
#: 0 turns the cache off.
ZARR_CACHE_BYTES = 512 * 1024 * 1024
ZARR_CACHE_SECONDS = 600.0

from ._detect import is_multidim, kind_of  # noqa: E402

# The readers (xarray, and the COG code they share) load on first use:
# georest.view asks is_multidim of every layer it is given, and that must
# not load them (a machine without them still maps GeoJSON).
_LAZY = {"MAP_KEYS": "._open", "ArrayCollection": "._open", "from_dataset": "._open", "open_for_map": "._open",
         "open_multidim": "._open", "ArraySource": "._source"}


def __getattr__(name):
    if name in _LAZY:
        import importlib
        value = getattr(importlib.import_module(_LAZY[name], __name__), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = ["MAX_READ_CHUNKS", "ZARR_CACHE_BYTES", "ZARR_CACHE_SECONDS", "ArrayCollection", "ArraySource", "MAP_KEYS", "from_dataset", "is_multidim", "kind_of",
           "open_for_map", "open_multidim"]
