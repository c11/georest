"""georest - Python clients for geospatial REST APIs.

Subpackages
-----------
esri
    ArcGIS / Esri REST services: Image, Map and Feature Services, the USFS
    Enterprise Data Warehouse (EDW), and ArcGIS Portal search.
usgs
    USGS APIs: the Water Data OGC API (monitoring locations, daily and
    continuous values, field measurements, peaks).
usfs
    USDA Forest Service APIs: FIA estimates with their sampling errors
    (EVALIDator) and LCMS land cover, land use and change summaries.
fema
    FEMA APIs: the flood zone at a point from the National Flood Hazard
    Layer, and when that map took effect, with new maps coming.
noaa
    NOAA APIs: NWS alerts, forecasts and observations, river forecast
    gauges (NWPS), tides (CO-OPS) and active hurricanes (NHC).
cloud
    Cloud-native catalogs: STAC catalogs and collections for imagery and
    gridded data, returned as links rather than pixels.

Quick start::

    from georest.esri import portal, services
    from georest.usfs import edw
    from georest.usgs import waterdata

    hits = edw.search_edw_services("fire")
    found = portal.searchPortal("World Imagery", portal="agol")
    imagery = next(h["url"] for h in found if h["owner"] == "esri" and h["title"] == "World Imagery")
    meta = portal.getServiceMetadata(imagery)
    tiles = services.getImageServiceTileUrl(imagery)
    flow = waterdata.get_daily_values("USGS-09380000", "00060", start="2024-01-01")

The public provider modules are also re-exported here for convenience. They
are imported lazily (PEP 562), so ``import georest`` itself costs almost
nothing::

    from georest import edw          # the same module object as
                                     # georest.usfs.edw
    from georest import waterdata    # georest.usgs.waterdata

``esri`` uses only the standard library. ``usgs`` and ``usfs`` return
pandas DataFrames, and ``usfs``' Earth Engine path needs the optional
``georest[ee]`` extra.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

__version__ = "0.7.0"

__all__ = ["esri", "edw", "portal", "services", "usgs", "waterdata",
           "usfs", "fia", "lcms", "fema", "nfhl", "noaa", "nws", "nwps", "coops",
           "nhc", "view", "cloud", "stac", "weather", "lidar", "palettes", "to_frame",
           "__version__"]

if TYPE_CHECKING:  # so IDEs, mypy and pyright resolve the re-exports statically
    from . import cloud, esri, fema, lidar, noaa, palettes, usfs, usgs, view, weather
    from .cloud import stac
    from .esri import portal, services
    from .fema import nfhl
    from .noaa import coops, nhc, nwps, nws
    from .usfs import edw, fia, lcms
    from .usgs import waterdata

#: Names resolved on first access by :func:`__getattr__`, mapped to the
#: module they alias. The private transports (``esri._http``,
#: ``usgs._http``, ``usgs._ogc``) are deliberately absent - callers
#: who genuinely need one should reach it through the explicit dotted path so
#: its private status stays visible at the call site.
_LAZY = {
    "esri": ".esri",
    "edw": ".usfs.edw",
    "portal": ".esri.portal",
    "services": ".esri.services",
    "usgs": ".usgs",
    "waterdata": ".usgs.waterdata",
    "usfs": ".usfs",
    "fia": ".usfs.fia",
    "lcms": ".usfs.lcms",
    "fema": ".fema",
    "nfhl": ".fema.nfhl",
    "noaa": ".noaa",
    "nws": ".noaa.nws",
    "nwps": ".noaa.nwps",
    "coops": ".noaa.coops",
    "nhc": ".noaa.nhc",
    "view": ".view",
    "cloud": ".cloud",
    "stac": ".cloud.stac",
    "weather": ".weather",
    "lidar": ".lidar",
    "palettes": ".palettes",
    # Pre-0.5 names, kept importable (with a DeprecationWarning); not in __all__.
    "restesri": ".restesri",
    "restusgs": ".restusgs",
}


def to_frame(data, *, geometry: bool = False):
    """A pandas DataFrame of any georest result: a FeatureCollection, a list
    of Features, or a list of records. See :func:`georest.frames.to_frame`.

    Example::

        import georest
        from georest.usfs import edw

        georest.to_frame(edw.search_edw_services("fire"))
    """
    from .frames import to_frame as _to_frame
    return _to_frame(data, geometry=geometry)


def __getattr__(name: str):
    """PEP 562 lazy attribute access for the re-exported provider modules.

    ``importlib.import_module`` returns the object already registered in
    ``sys.modules``, so ``georest.edw is georest.usfs.edw``. That identity
    matters: the test suite patches the network layer with
    ``setattr(edw, ...)``, which would silently stop working against one
    import path if these were distinct module objects.
    """
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target, __name__)
    globals()[name] = module  # cache; __getattr__ won't fire again
    return module


def __dir__() -> list[str]:
    return sorted(__all__)
