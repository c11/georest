---
name: hazards
description: Weather hazards now and disaster history, without Earth Engine (georest) - NWS watches, warnings and advisories, the official NWS forecast and current readings at a place, active hurricanes (NHC), and FEMA disaster declarations. Load for alerts, warnings, the forecast at a place, conditions now, hurricanes or disaster declarations.
---
# Hazards: alerts, the official forecast, conditions now, hurricanes, declared disasters

Everything runs in this Python process against NOAA and FEMA's public APIs, no account needed. Do not look these
functions up: their signatures are here. Flood zones, river gauges and tides: load `flood`. Gridded weather (HRRR,
GFS) for an area, a past date or a time lapse: load `weather`.

## Alerts in effect

```python
from georest.noaa import nws

alerts = nws.alerts(point=(-95.37, 29.76))          # or area="TX" (a state or marine area); neither: nationwide
alerts[["event", "severity", "urgency", "headline", "onset", "expires", "has_polygon"]]
red_flags = nws.alerts(area="CO", event="Red Flag Warning")
severe = nws.alerts(area="OK", severity="Severe")   # "Extreme", "Severe", "Moderate", "Minor"
```

With `point`, every row is in effect at that point, whatever its `area` text lists.

## The forecast and conditions now at a place

```python
forecast = nws.forecast(-95.37, 29.76)              # day and night periods; hourly=True for hours; units="si" for C, km/h
forecast[["name", "temperature_f", "precip_pct", "wind_max_mph", "wind_dir", "summary"]]
now = nws.observations(-95.37, 29.76, n=3)          # nearest stations with a reading in the last 90 minutes
now[["station", "name", "distance_km", "age_min", "conditions", "temperature_f", "wind_mph"]]
print(now.attrs["dropped_stale"], now.attrs["failed"])   # why a table is shorter than n
```

## Hurricanes

```python
from georest.noaa import nhc

storms = nhc.active_storms()                        # name, classification_name, wind_kt, pressure_mb, lon, lat, cone_url
storms[["name", "classification_name", "wind_kt", "pressure_mb", "moving_toward_deg", "speed_kt", "updated"]]
```

No rows: the NHC is advising on no storm now. Season is June to November in the Atlantic, May to November in the
eastern Pacific. `cone_url` is a zipped shapefile: `Map.addLayer(storm["cone_url"], ...)` draws it.

## Declared disasters

```python
from georest.fema import openfema

texas = openfema.disasters(state="TX", since="2020-01-01")                 # one row per disaster, newest first
harris = openfema.disasters(fips="48201", since="2000-01-01")              # those that covered one county
texas.groupby("incident_type").size().sort_values(ascending=False)
counties = openfema.declarations(number=4332)                              # one row per county of DR-4332
```

- `incident_type` is OpenFEMA's exact word: "Hurricane", "Flood", "Severe Storm", "Fire", "Severe Ice Storm",
  "Tornado", "Biological", ... `declaration_type`: "DR" major disaster, "EM" emergency, "FM" fire management.
- Count disasters with `disasters` (the `areas` column says how many counties each covered). Counting
  `declarations` rows counts counties, not disasters.

## On the map

```python
from georest.view import Map

fc = nws.alerts_geojson(area="CO")
Map.addLayer(fc, {"classProperty": "severity", "class_values": ["Extreme", "Severe", "Moderate", "Minor"],
                  "class_palette": ["7f0000", "d62728", "ff9900", "ffd700"], "fillOpacity": 0.3,
                  "hoverFields": ["event", "headline", "expires"]}, "NWS alerts by severity")
Map.centerObject([-109.1, 36.9, -101.9, 41.1])
Map.turnOnInspector()
Map.view()
```

## Pitfalls

- "No alerts" means the NWS lists none right now, never "no hazard". An alert issued for forecast zones has no
  polygon (`has_polygon` False): the map misses it, the `alerts` table does not.
- No declared disaster means no federal declaration, not that nothing happened.
- Alerts, forecasts and observations are live: say the time you read them. Past alerts are not kept here; for past
  weather use the `weather` skill (HRRR from 2014, GFS from 2021).
- Outside the NWS area (the US and its territories) `nws.forecast` and `nws.observations` raise `NotCovered`: say
  the place is outside it rather than calling it an outage.
