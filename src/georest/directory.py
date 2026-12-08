"""The services georest's own modules read, found by search.

ArcGIS portals, STAC catalogs and Source Cooperative list most data, and
georest searches them (``georest.esri.portal``, ``georest.cloud.stac``,
``georest.cloud.sourcecoop``). Some services those catalogs do not list well,
or at all: the USGS earthquake catalog, the USGS Water Data API, FEMA's
National Flood Hazard Layer, NOAA's HRRR and GFS buckets, NASA GIBS. georest
reads each of them through its own module, and this directory lists them, so
they are found by search like everything else rather than typed in::

    from georest import directory

    directory.search("earthquakes")            # the service, its module, the function that reads it
    quakes = directory.search("earthquakes").iloc[0]
    quakes["url"]       # the module's own constant: georest.usgs.earthquakes.BASE_URL

Each row's ``url`` is read from the module itself (its ``source``), so the
directory and the module never disagree.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import importlib
from typing import Any

__all__ = ["search", "COLUMNS"]

COLUMNS = ("id", "title", "kind", "url", "module", "reader", "description", "source")

# id, title, kind, source (module.CONSTANT), reader, description (searched too)
_ENTRIES = [
    ("usgs-earthquakes", "USGS earthquake catalog", "FDSN event API (GeoJSON)",
     "georest.usgs.earthquakes.BASE_URL", "search",
     "Earthquakes worldwide from the USGS Comprehensive Catalog (ComCat): time, place, magnitude, depth. "
     "Add /query.geojson?starttime=...&minmagnitude=... for a GeoJSON URL a map can draw."),
    ("usgs-waterdata", "USGS Water Data API", "OGC API Features",
     "georest.usgs.waterdata.BASE_URL", "search_monitoring_locations",
     "Stream gages and wells: monitoring locations, daily and continuous values (discharge, gage height, "
     "water temperature), field measurements and annual peaks."),
    ("usgs-nldi", "USGS Network Linked Data Index (NLDI)", "REST API (GeoJSON)",
     "georest.usgs.nldi.BASE_URL", "find_flowline",
     "The river network: the flowline at a point, upstream and downstream flowlines, gages along a river, "
     "the drainage basin."),
    ("usgs-sciencebase", "USGS ScienceBase catalog", "REST API",
     "georest.usgs.sciencebase.BASE_URL", "search",
     "USGS data releases and their files."),
    ("usgs-wqp", "Water Quality Portal", "REST API (CSV)",
     "georest.usgs.wqp.BASE_URL", "find_sites",
     "Water quality samples from USGS, EPA and state agencies: sites and results."),
    ("usgs-epqs", "USGS Elevation Point Query Service", "REST API",
     "georest.usgs.nationalmap.EPQS_URL", "elevation",
     "Ground elevation at a point, from the 3D Elevation Program (3DEP)."),
    ("usgs-tnm", "USGS National Map products (TNMAccess)", "REST API",
     "georest.usgs.nationalmap.TNM_URL", "find_products",
     "Downloadable National Map products over an area: elevation (DEM) tiles, lidar point clouds, "
     "hydrography, topographic maps."),
    ("usgs-3dep", "USGS 3DEP elevation", "ArcGIS image service",
     "georest.weather.windninja.DEM_URL", "getWindNinja",
     "The 3D Elevation Program's seamless elevation (DEM), as an image service; the terrain WindNinja runs on."),
    ("fema-nfhl", "FEMA National Flood Hazard Layer (NFHL)", "ArcGIS map service",
     "georest.fema.nfhl.NFHL_URL", "flood_zone",
     "Effective flood hazard zones (layer 28, drawn from about zoom 14 in), flood insurance rate map panels "
     "and map revisions (LOMR)."),
    ("fema-nfhl-preliminary", "FEMA preliminary flood hazard data", "ArcGIS map service",
     "georest.fema.nfhl.PRELIMINARY_URL", "flood_zone",
     "Flood hazard zones from studies not yet in effect: preliminary maps."),
    ("fema-nfhl-pending", "FEMA pending flood hazard data", "ArcGIS map service",
     "georest.fema.nfhl.PENDING_URL", "flood_zone",
     "Flood hazard zones from studies not yet in effect: pending maps."),
    ("fema-declarations", "FEMA disaster declarations (OpenFEMA)", "REST API",
     "georest.fema.openfema.DECLARATIONS_URL", "declarations",
     "Federal disaster and emergency declarations since 1953, by state, county, incident type and date."),
    ("nifc-wfigs", "WFIGS interagency fire perimeters", "ArcGIS feature layer",
     "georest.nifc.perimeters.WFIGS_URL", "find_fires",
     "Wildland fire (wildfire) perimeters reported through IRWIN since 2016, with discovery and "
     "containment dates."),
    ("nifc-history", "Interagency fire perimeter history", "ArcGIS feature layer",
     "georest.nifc.perimeters.HISTORY_URL", "find_fires",
     "The long historical record of wildland fire (wildfire) perimeters, by year."),
    ("noaa-hrrr", "NOAA High-Resolution Rapid Refresh (HRRR)", "GRIB2 files in a public bucket",
     "georest.weather.hrrr.SOURCE_URL", "getHRRR",
     "Hourly 3 km weather model for the contiguous US: wind, temperature, humidity, precipitation, "
     "analyses and forecasts to 48 hours."),
    ("noaa-gfs", "NOAA Global Forecast System (GFS)", "GRIB2 files in a public bucket",
     "georest.weather.gfs.SOURCE_URL", "getGFS",
     "Global weather model at 0.25 degree: temperature, wind, precipitation, forecasts to 16 days."),
    ("noaa-nws", "National Weather Service API", "REST API (GeoJSON)",
     "georest.noaa.nws.API_URL", "alerts",
     "Weather alerts (watches, warnings), point forecasts, stations and observations."),
    ("noaa-nwps", "NOAA National Water Prediction Service", "REST API",
     "georest.noaa.nwps.API_URL", "gauges",
     "River gauges with flood stages, observed and forecast stage and flow."),
    ("noaa-coops-data", "NOAA Tides and Currents data", "REST API",
     "georest.noaa.coops.DATA_URL", "water_levels",
     "Observed water levels, water temperature and tide predictions at coastal stations (CO-OPS)."),
    ("noaa-coops-stations", "NOAA Tides and Currents stations", "REST API",
     "georest.noaa.coops.STATIONS_URL", "stations",
     "Coastal water level and tide stations (CO-OPS)."),
    ("noaa-nhc", "National Hurricane Center current storms", "JSON feed",
     "georest.noaa.nhc.STORMS_URL", "active_storms",
     "Active tropical storms and hurricanes: position, intensity, movement."),
    ("nasa-gibs", "NASA GIBS imagery tiles", "WMTS (URL template: projection, set)",
     "georest.tiles.GIBS", "gibs",
     "Global Imagery Browse Services: daily satellite imagery and products (MODIS, VIIRS, night lights, "
     "fires, snow, aerosols) as map tiles."),
    ("usfs-edw", "Forest Service Enterprise Data Warehouse (EDW)", "ArcGIS map services",
     "georest.usfs.edw.EDW_BASE_URL", "search_edw_services",
     "Forest Service national data: forest and district boundaries, roads, trails, fire (MTBS), "
     "wildfire hazard, timber harvests."),
    ("usfs-fia", "Forest Inventory and Analysis (FIA) EVALIDator API", "REST API",
     "georest.usfs.vocab.FIA_BASE", "estimate",
     "Forest inventory estimates (area, volume, biomass, carbon, trees) with their sampling error."),
    ("usfs-fia-datamart", "FIA DataMart", "CSV files",
     "georest.usfs.fia.DATAMART", "plots",
     "The FIA database tables as CSV, by state: plots, conditions, trees."),
    ("usfs-lcms", "Landscape Change Monitoring System (LCMS) summaries", "REST API",
     "georest.usfs.vocab.LCMS_BASE", "lcms_summary",
     "Annual land cover, land use and change areas, summarized by state, county, forest and other areas."),
]

# a reader belongs to the module the source names, except where the reading module differs
_READER_MODULE = {
    "usfs-fia": "georest.usfs.fia",
    "usfs-lcms": "georest.usfs.lcms",
}


def _rows():
    for ident, title, kind, source, reader, description in _ENTRIES:
        module, attr = source.rsplit(".", 1)
        url = getattr(importlib.import_module(module), attr)
        reads = _READER_MODULE.get(ident, module)
        yield {"id": ident, "title": title, "kind": kind, "url": url, "module": reads,
               "reader": f"{reads}.{reader}", "description": description, "source": source}


def search(query: str = "") -> Any:
    """The services georest's own modules read, matching every word of ``query``.

    Words are matched, ignoring case, against each service's id, title, kind
    and description. Rows whose title holds the whole query come first. An
    empty query lists them all.

    Args:
        query: Words to look for, e.g. ``"earthquakes"``, ``"flood hazard"``,
            ``"hrrr wind"``.

    Returns:
        A DataFrame with ``id``, ``title``, ``kind``, ``url``, ``module`` (the
        georest module that reads it), ``reader`` (the function to call),
        ``description`` and ``source`` (the module constant the URL is read
        from). No match gives an empty DataFrame with those columns.

    Example::

        from georest import directory

        nfhl = directory.search("national flood hazard layer").iloc[0]
        nfhl["url"]       # FEMA's NFHL map service
        nfhl["reader"]    # "georest.fema.nfhl.flood_zone"
    """
    from .cloud._frames import frame

    words = str(query or "").lower().split()
    phrase = " ".join(words)
    found = []
    for row in _rows():
        text = " ".join(str(row[k]) for k in ("id", "title", "kind", "description")).lower()
        if all(w in text for w in words):
            found.append((0 if phrase and phrase in row["title"].lower() else 1, len(found), row))
    found.sort(key=lambda t: t[:2])
    return frame((row for _, _, row in found), COLUMNS)
