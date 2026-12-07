---
name: fire-weather
description: Without Earth Engine (georest) - a named wildfire's official perimeter and dates (NIFC), the weather that drove it hour by hour (HRRR temperature, humidity, wind, Fosberg fire weather index), and its wind on the terrain. Load for fire weather, what the wind was doing during a fire, or critical fire weather hours.
---
# Fire weather: a fire's perimeter, dates and the weather while it burned

For burn severity, dNBR or a before/after imagery change map, this is the wrong skill: in geeViz, load `fire`
(Earth Engine). Do not look these functions up: their signatures are here.

## The fire, then its weather, then the map

```python
import pandas as pd
from georest.nifc.perimeters import fire_perimeter
from georest.weather.hrrr import getHRRR
from georest.weather.fireweather import fosberg_table
from georest.view import Map

fire = fire_perimeter("Marshall", year=2021, state="CO")     # state= when the name is common
info = fire["features"][0]["properties"]                      # name, year, state, acres, discovered, contained, ...
print(info["name"], info["year"], info["state"], round(info["acres"]), info["discovered"], info["contained"])
print([(c["name"], c["state"], round(c["acres"] or 0)) for c in fire["candidates"]])

start = pd.Timestamp(info["discovered"])                     # a date: midnight UTC
hours = getHRRR(fire["features"][0], start, start + pd.Timedelta(hours=48),
                ["temperature_2m", "relative_humidity_2m", "wind", "wind_gust"], hourStep=2)
table = fosberg_table(hours, fire["features"][0])            # valid_time, fosberg_mean, fosberg_max, temp, RH, wind
peak = table.loc[table["fosberg_max"].idxmax()]
print(table.round(1).to_string()); print("peak:", peak["valid_time"], round(peak["fosberg_max"]))

Map.addWindTimeLapse(hours, {"units": "mph", "max": 60}, "HRRR wind (mph)")
Map.addLayer(fire, {"strokeColor": "000000", "strokeWeight": 2, "fillOpacity": 0}, f"{info['name']} perimeter")
Map.centerObject(fire)
Map.turnOnInspector()
Map.view()
```

- `fire_perimeter(name, year=None, state=None, min_acres=0, max_offset_m=10, timeout=None)`: the largest match, as
  a GeoJSON FeatureCollection, with `candidates` (the other fires of that name, largest first). If `candidates` is
  not empty, say which fire you used (state, acres) and that others share the name. `LookupError`: no such fire;
  try without `year` or with a shorter name. `find_fires(...)` lists matches without geometry.
- `fosberg_table(hours, area)`: per hour, the Fosberg Fire Weather Index (0 to 100; above about 50 is critical)
  computed cell by cell, its mean and max over the area, and mean temperature (C), humidity (%), wind (m/s) and the
  direction it blew from. One cell's index: `georest.weather.fireweather.fosberg(t_c, rh, wind_ms)`.
- The perimeter is the fire's final extent, not where it was each hour: say so when reporting weather "over the
  fire".

## Choosing the window

- NIFC's `discovered` is a date; the fire may have started any time that day. Start there and run 24 to 72 hours,
  or until `contained` for a short fire. Over 72 hours: raise `hourStep` (it is `max_hours=72` that refuses).
- Mountain or Pacific local time reads better in a report: `table["valid_time"].dt.tz_localize("UTC").dt.tz_convert("America/Denver")`.
- Before 2014 HRRR has no archive: use `georest.weather.gfs.getGFS` (2021 on) or say there is no gridded weather.

## The wind on the terrain

HRRR's 3 km cells smooth over ridges. For the peak hours: `downscaleWind(fire["features"][0], start, end)` (from
`georest.weather.downscale`; seconds) and map it beside HRRR with `Map.addWindTimeLapse`. WindNinja
(`method="windninja"`) only when asked: it must be installed, and takes minutes an hour.
