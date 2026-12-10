---
name: flood
description: Flood risk and flooding now, without Earth Engine (georest) - the FEMA flood zone at a place and its map date, river gauges near it (stage, forecast crest, flood stages), coastal water levels and tides, flood alerts and past flood disasters. Load for flood zone, floodplain, flood insurance, river flooding, storm surge or tide requests.
---
# Flood: the mapped risk, the rivers and coast now, the history

Everything runs in this Python process against FEMA and NOAA's public services, no account needed. Do not look
these functions up: their signatures are here.

## A place's flood zone, and how old that map is

```python
from georest.fema import nfhl

lon, lat = -95.3698, 29.7604
zone = nfhl.flood_zone(lon, lat)      # zone, subtype, sfha, static_bfe, depth, units, datum, dfirm_id, mapped, zones
dates = nfhl.map_dates(lon, lat)      # panel, effective, revised, pending_effective, preliminary_issued, unchecked
print(zone["zone"], zone["subtype"], "SFHA" if zone["sfha"] else "not SFHA", "| map effective", dates["effective"])
```

- `sfha` True is the 1%-annual-chance floodplain (zones A*, V*): where flood insurance is required with a federal
  mortgage. Zone X with subtype "0.2 PCT ANNUAL CHANCE FLOOD HAZARD" is the 500-year floodplain.
- `mapped` False: FEMA has no digital map there. Say "not mapped", never "no flood risk". `zone` None with `mapped`
  True: no zone polygon covers the point.
- `map_dates` asks four services and can take up to a minute. A name in `unchecked` means that lookup failed: its
  value is "could not check", not "none".

## Rivers near it: gauges, flood stages, forecast crest

```python
from georest.noaa import nwps

box = (lon - 0.4, lat - 0.4, lon + 0.4, lat + 0.4)                # west, south, east, north
gauges = nwps.gauges(box)                                         # add flooding_only=True for those at action stage or above
print(gauges.attrs["flooding_now"], "gauges at a flood category now")
gauges[["lid", "name", "stage", "stage_unit", "flood_category", "forecast_stage", "forecast_category", "forecast_at"]]
one = nwps.gauge(gauges.iloc[0]["lid"])                           # adds usgs_id, county, in_service, flood_stages
print(one["stage"], one["flood_stages"])                          # {action, minor, moderate, major}: None where unset
```

- `flood_category` is one of `no_flooding`, `action`, `minor`, `moderate`, `major` (or missing where the gauge has
  no flood stages). Forecast columns are NaN when the NWS has no current forecast for that gauge.
- For a gauge's full record (daily flow for decades), take its `usgs_id` to `georest.usgs.waterdata`.

## The coast: measured water and the tide

```python
from datetime import date, timedelta
from georest.noaa import coops

stations = coops.nearest(-94.79, 29.31, n=3, max_km=100)          # station, name, state, lon, lat, distance_km
station = stations.iloc[0]["station"]
measured = coops.water_levels(station, hours=24)                  # time (UTC), water_level_ft, quality, flags
tide = coops.predictions(station, date.today(), date.today() + timedelta(days=2))   # time, prediction_ft, type H/L
```

- Measured above predicted is surge (weather pushing water in). Compare on the same `datum` (default MLLW).
- Times are UTC. `hours` reaches back up to 720. No rows from `nearest`: no station within `max_km`.

## Flooding now and in the past

```python
from georest.fema import openfema
from georest.noaa import nws

alerts = nws.alerts(point=(lon, lat))                             # every row is in effect at the point
floods = alerts[alerts["event"].str.contains("Flood|Surge", case=False)]
history = openfema.disasters(fips="48201", incident_type="Flood", since="2000-01-01")   # one row per disaster
history[["declaration_string", "title", "declaration_date", "incident_begin"]]
```

- Hurricanes and severe storms flood too: drop `incident_type` to see every declared disaster, then read `title`.
- Count disasters with `openfema.disasters` (one row each), never by counting `openfema.declarations` rows (one per
  county per disaster).

## On the map

```python
import geopandas as gpd
from georest.view import Map

gauge_points = gpd.GeoDataFrame(gauges, geometry=gpd.points_from_xy(gauges["lon"], gauges["lat"]), crs=4326)
Map.addLayer(nfhl.NFHL_URL, {"layers": f"show:{nfhl.ZONE_LAYER}"}, "FEMA flood zones", opacity=0.6)
Map.addLayer(nws.alerts_geojson(point=(lon, lat)), {"strokeColor": "d62728", "fillOpacity": 0.15}, "Active alerts")
Map.addLayer(gauge_points[["lid", "name", "stage", "flood_category", "geometry"]], {
    "classProperty": "flood_category",
    "class_values": ["no_flooding", "action", "minor", "moderate", "major"],
    "class_palette": ["2b83ba", "ffff00", "ff9900", "ff0000", "cc33ff"]}, "River gauges by flood category")
Map.centerObject(list(box))
Map.turnOnInspector()
Map.view()
```

## Pitfalls

- A flood zone is a regulatory map, not a forecast and not a guarantee: always give its effective date
  (`map_dates`), and say when newer maps are pending or preliminary.
- "No active alerts" and "no gauges flooding" mean nothing is listed right now, not that there is no hazard.
- An alert issued for forecast zones has no polygon (`has_polygon` False), so the alerts layer can miss some: the
  table from `nws.alerts` is the complete list.
- Everything here is US only. Outside the NWS area `nws` raises `NotCovered`: say the point is outside it.
