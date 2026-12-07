"""georest.weather - weather models on your own disk, without Earth Engine.

Modules
-------
hrrr
    NOAA's HRRR (3 km, hourly, the lower 48) as one Cloud Optimized GeoTIFF
    per hour for a region and time window.
windninja
    HRRR's wind solved over the terrain at 100 m by WindNinja (installed
    separately), with elevation from USGS 3DEP.
downscale
    Coarse weather sharpened with the terrain the model could not see:
    wind (MicroMet's slope and curvature, or WindNinja), temperature and
    dewpoint (lapse rates) and precipitation (orographic enhancement).
fireweather
    The Fosberg Fire Weather Index, per cell and hour by hour over an area.

WindNinja itself is a separate program (see :mod:`georest.weather.windninja`).

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import importlib

__all__ = ["hrrr", "gfs", "windninja", "downscale", "learn", "fireweather"]


def __getattr__(name):
    # lazy: rasterio and numpy load only when a module is used
    if name in __all__:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
