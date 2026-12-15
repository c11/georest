---
name: weather
description: Weather without Earth Engine (georest) - HRRR (3 km, hourly, lower 48, 2014 to 48 hours ahead) or GFS (global, 0.25 degree) for an area or points, as a table, map or time lapse, and wind, temperature or rain sharpened to the terrain. Load for gridded weather over an area or past hours; the NWS forecast or alerts at a place are the hazards skill.
---
# Weather: HRRR and GFS, an area or points

Everything runs in this Python process: only the fields and area asked for are downloaded (byte ranges of NOAA's
public files), no account needed. Do not look these functions up: their signatures are here.

## At points: a table, no files

```python
from georest.weather.hrrr import sample_points

df = sample_points([-105.17], [39.95], "2021-12-30T15:00", "2021-12-31T00:00",
                   ["temperature_2m", "relative_humidity_2m", "wind", "wind_gust"])
# one row per hour and point: valid_time, point, lon, lat, then one column per band (wind is u and v)
```

## Over an area: one COG per hour, on the map

```python
from georest.weather.hrrr import getHRRR
from georest.palettes import TEMPERATURE_PALETTE
from georest.view import Map

area = [-105.70, 39.91, -105.05, 40.27]           # west, south, east, north (or a GeoJSON Feature)
hours = getHRRR(area, "2026-08-07T18:00", "2026-08-08T00:00", ["temperature_2m", "wind", "wind_gust"])
print(hours.units); hours.table[["label", "run_time", "lead_hours", "source"]]
Map.addTimeLapse(hours, {"bands": ["temperature_2m"], "min": 15, "max": 35, "palette": list(TEMPERATURE_PALETTE)},
                 "Temperature (C)")
Map.addWindTimeLapse(hours, {"units": "mph", "max": 40}, "Wind (mph)")
Map.centerObject(area)
Map.turnOnInspector()
Map.view()
```

- `getHRRR(region, start, end, variables=None, out=None, hourStep=1, now=None, max_hours=72, workers=8, verbose=True)`
- Variables: `temperature_2m`, `dewpoint_2m`, `relative_humidity_2m`, `wind` (bands `u`, `v`), `wind_gust`,
  `precipitation`, `total_cloud_cover`, `smoke_near_surface`. Default: temperature, humidity, wind, gusts.
- Returns `{valid time: file}` in time order, with `units` and `table` (each hour's run, lead and source).
- A summary over the area: `open_cog(path).read(area)` (`from georest.cog import open_cog`) gives a window whose
  `data[i]` is band `i` of `describe().bands`, masked outside the area. Summarize per cell, then over cells.
- Fire weather (the Fosberg index, hour by hour): load the `fire-weather` skill.

## Outside the lower 48, or before HRRR: GFS

```python
from georest.weather.gfs import getGFS

gfs = getGFS([10.0, 45.0, 12.0, 47.0], "2024-07-01T00:00", "2024-07-02T00:00", ["temperature_2m", "wind"], hourStep=3)
```

Same arguments and result as `getHRRR`. Its archive starts 2021-01-01, and it has no precipitation at analysis time.

## Sharper than 3 km: downscaling

```python
from georest.weather.downscale import downscaleWind, downscaleTemperature

wind_100m = downscaleWind(area, "2021-12-30T15:00", "2021-12-30T23:00")         # MicroMet: seconds, nothing to install
temp_100m = downscaleTemperature(area, "2021-12-30T15:00", "2021-12-30T23:00")  # lapse rate from 3DEP elevation
```

- Wind: `method="micromet"` (default); add `shelter_weight=1.0` for slower lees, `z0="landcover"` for rough ground;
  `method="windninja"` (or `georest.weather.windninja.getWindNinja`) needs the WindNinja program installed, takes
  minutes an hour, and caps the area near 50 by 50 km. Use WindNinja only when asked, or when ridge and gap
  speed-ups decide the answer.
- Also `downscaleDewpoint` and `downscalePrecipitation`. All return the same `{valid time: file}` series.

## Pitfalls

- Times are UTC unless they carry an offset (`"2021-12-30T08:00-07:00"`), and the window is `[start, end)`: the end
  hour is not included. Labels are **valid** times (the hour the weather is for), not run times.
- `max_hours=72`: a longer window raises before downloading. Thin it with `hourStep` rather than raising the cap.
- HRRR reaches 48 hours ahead; past that it raises. For longer forecasts use GFS.
- Units: C, %, m/s, mm/hr (the hour ending at the valid time), ug/m3. Winds are already turned to true north.
- Files are cached under `$GEOREST_CACHE/hrrr`; asking again is instant. `out="gs://bucket/prefix"` (or `s3://`,
  `az://`) writes them to a bucket instead.
