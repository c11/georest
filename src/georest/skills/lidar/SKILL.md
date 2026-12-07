---
name: lidar
description: Lidar without Earth Engine (georest) - USGS 3DEP or your own COPC/LAZ/LAS files as 1 m rasters (canopy height, bare earth, surface, density), point clouds on the map, tree tops and crowns, and vegetation in each home's ignition zones. Load for lidar, canopy height, tree height or count, DEM/DSM from points, or defensible space.
---
# Lidar: rasters, points, trees and home ignition zones

`from georest import lidar`. Everything reads only the points over the area asked for. Do not look these up:
their signatures are here.

## Rasters: canopy height, bare earth, surface

```python
from georest import lidar
from georest.view import Map

area = [-105.2985, 40.0005, -105.2935, 40.0045]          # west, south, east, north: keep 1 m areas under ~1 km
print(lidar.find(area)[["collection_label", "datetime"]].drop_duplicates())   # which flights cover it
files = lidar.rasters(area, resolution=1.0)               # {collection: COG}, oldest to newest
chm = list(files.values())[-1]                             # the newest flight
print(files.table)
Map.addLayer(chm, {"bands": "height_above_ground", "min": 0, "max": 30, "palette": ["f7fcb9", "41ab5d", "004529"]},
             "Canopy height (m)")
Map.centerObject(area)
Map.turnOnAutoAreaCharting()
Map.view()
```

- `rasters(region=None, resolution=1.0, start=None, end=None, out=None, workers=4, verbose=True, max_cells=25000000, files=None, storage_options=None)`
- Bands (`lidar.PRODUCTS`): `surface` (highest return: tree tops, roofs), `ground` (bare earth), `height_above_ground`
  (canopy height), `intensity`, `density`, `ground_fraction`. Band `i` is `PRODUCTS.index(name) + 1` in rasterio.
- Your own files: `lidar.rasters(files="gs://bucket/flight/*.laz")` (a path, URL, list, or `{label: paths}` for
  flights to compare); `region` then defaults to the files' extent.
- `out="gs://bucket/prefix"` (or `s3://`) writes the rasters to a bucket.

## Points on the map

```python
points = lidar.LidarPoints(area)                           # the newest flight; collection= for another
Map.addLayer(points, {"color": "height_above_ground", "max": 30}, "Points by height")
Map.addLayer(points, {"color": "classification"}, "Points by class", visible=False)
```

Color by `elevation`, `intensity`, `classification` or `height_above_ground`, or by another layer
(`{"color": naip_layer}`, the value `Map.addLayer` returned). `{"show": "ground"}` drapes on the bare earth.

## Trees

```python
t = lidar.trees(chm)                                       # from a rasters() COG
t.tops[["height_m", "crown_diameter_m"]].describe()        # one row per tree: lon, lat, height_m, crown_diameter_m
Map.addLayer(t.crowns, {"strokeColor": "ffd400", "strokeWeight": 1, "fillOpacity": 0}, f"Crowns ({len(t.tops):,})")
Map.addLayer(t.points, {"strokeColor": "ff3b30", "strokeWeight": 1}, "Tree tops")
```

## Home ignition zones (defensible space)

```python
from georest.esri import services

STRUCTURES = "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/USA_Structures_View/FeatureServer/0"
homes = services.queryFeatureService(STRUCTURES, geometry=",".join(map(str, area)), out_fields="OCC_CLS,PRIM_OCC")
zones = lidar.home_ignition_zones(files, homes, points=lidar.LidarPoints(area))
zones.table                                                # per home: cover_0..2, tallest_0..2, ladder_0..2, nearest tree
Map.addLayer(zones.rings, {"strokeColor": "ffffff", "fillOpacity": 0}, "Home ignition zones")
```

Zones 0, 1, 2 are 0-5, 5-30 and 30-100 ft from the walls. Report the measures; what counts as too much depends on
the guidance the person follows.

## Pitfalls

- 3DEP covers most of the US, flown in different years: say which flight (`files.table`, `points.collection`) and
  when. Leaf-off eastern flights understate canopy cover.
- `max_cells` refuses rasters over 25 million cells (5 x 5 km at 1 m). Use `resolution=10` over larger areas.
- Rasters are on a UTM grid; the first call reads the points, later calls read the cached COGs.
