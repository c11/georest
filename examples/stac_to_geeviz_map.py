"""Find the clearest satellite pictures of a place with STAC, and show them on a geeViz map.

A worked example for an AI agent (geeViz_Agent runs Python like this in its ``run_code``
tool) or for anyone who wants the same thing in a script. The request it answers:

    "Show me the clearest Sentinel-2 imagery of the whole Cameron Peak burn scar, after
     the fire was out."

Three pieces cooperate, and each does the one job it is good at:

* **STAC** (SpatioTemporal Asset Catalog) is the standard that cloud-hosted imagery
  catalogs use to list scenes. ``georest.cloud.stac`` searches one and returns a table with
  one row per **scene** (one image of one place on one day), including its cloud cover.
  It returns links and metadata, never pixels.
* **Earth Engine** (EE) is Google's platform for processing satellite imagery on its own
  servers. It holds its own copy of Sentinel-2 as ``COPERNICUS/S2_SR_HARMONIZED``.
  Earth Engine can read a GeoTIFF file from Google Cloud Storage but not from Amazon S3,
  where the Earth Search catalog's files sit, so a STAC link cannot be handed to it. What
  can be handed over is the scene's *identity*: its **MGRS tile** (the fixed square of
  ground Sentinel-2 divides the land into, for example ``13TDE``) and its date.
* **geeViz** draws Earth Engine images on an interactive map (``Map``).

So the script searches STAC to decide *which* scenes are worth showing, asks Earth Engine
for those same scenes by tile and date, joins them into one picture (a **mosaic**) and
adds it to the map.

Run it three ways:

* In geeViz_Agent's ``run_code``: ``ee`` and ``Map`` already exist there, so this file uses
  them as they are. Do not call ``ee.Initialize()`` or ``Map.view()`` in that sandbox. After
  this runs, ask for the map with the ``map_control`` tool.
* As a script (``python examples/stac_to_geeviz_map.py``): needs
  ``pip install georest earthengine-api geeViz`` and an Earth Engine login. It opens the
  map in a browser.
* To answer a different request, edit ``QUERY`` below and nothing else.

Copyright 2026 Lila Leatherman and Ian Housman. Licensed under the Apache License, Version 2.0.
"""

import re

import pandas as pd

from georest.cloud import stac

# --- The request -------------------------------------------------------------------------

QUERY = {
    "bbox": (-105.9, 40.5, -105.3, 40.9),   # west, south, east, north, in degrees
    # The Cameron Peak fire began on August 13, 2020 and grew for almost four months, to
    # 208,000 acres, before it was declared contained on December 2, 2020. A scene taken
    # while it still burned shows only the part burned *by that day*, so for a large fire the
    # search starts at containment ("start"), when the burn scar has its final shape.
    "start": "2020-12-03",
    "end": "2021-09-30",                     # snow-free summer scenes show the scar best
    "max_cloud": 30,                         # leave out scenes more than 30% cloudy
    "label": "Cameron Peak fire",
}

# --- Where the map comes from ------------------------------------------------------------
# geeViz_Agent has already set up ``ee`` and ``Map``. Standing alone, set them up here.

try:
    Map  # noqa: B018  (defined by the agent's run_code, so only look it up)
except NameError:
    import ee
    import geeViz.geeView as gv

    ee.Initialize()
    Map = gv.Map
    STANDALONE = True
else:
    import ee

    STANDALONE = False

# --- 1. Search STAC for scenes -----------------------------------------------------------

scenes = stac.search(
    "earth-search", "sentinel-2-l2a", bbox=QUERY["bbox"],
    datetime=f"{QUERY['start']}/{QUERY['end']}",
    max_cloud_cover=QUERY["max_cloud"], max_items=500,
)
if scenes.empty:
    raise SystemExit(f"No Sentinel-2 scenes under {QUERY['max_cloud']}% cloud over "
                     f"{QUERY['label']} from {QUERY['start']} to {QUERY['end']}. "
                     "Try a longer date range or a higher max_cloud.")
if scenes.attrs["truncated"]:
    print(f"Only the newest {len(scenes)} of {scenes.attrs['matched']} scenes were fetched.")

# --- 2. Choose scenes that join without seams --------------------------------------------
# A scene id reads ``S2B_13TDE_20200928_0_L2A``: satellite, MGRS tile, date, then a
# processing version (_0_ and _1_ are the same picture, processed twice). The tile and date
# are what Earth Engine needs.
#
# A large fire spans several tiles. Taking the clearest scene of each tile separately gives
# tiles from different days, and the edges between them show as seam lines (different
# light, haze, vegetation or snow). So pick whole days instead: the day that covers the
# most tiles goes first, and a further day is used only for tiles that day lacks. Tiles of
# one day come from one satellite pass, so they match along their edges.

ID = re.compile(r"^S2[AB]_(?P<tile>\w{5})_(?P<day>\d{8})_")
parts = scenes["id"].str.extract(ID)
scenes = scenes.assign(tile=parts["tile"], day=pd.to_datetime(parts["day"], format="%Y%m%d"))
# Keep the clearest copy of each tile on each day (drops the _0_/_1_ duplicates).
scenes = scenes.sort_values("cloud_cover").drop_duplicates(["tile", "day"])

remaining = set(scenes["tile"])
chosen = []
while remaining:
    left = scenes[scenes["tile"].isin(remaining)]
    by_day = left.groupby("day").agg(tiles=("tile", "size"), cloud=("cloud_cover", "mean"))
    best_day = by_day.sort_values(["tiles", "cloud"], ascending=[False, True]).index[0]
    day_scenes = left[left["day"] == best_day]
    chosen.append(day_scenes)
    remaining -= set(day_scenes["tile"])
picked = pd.concat(chosen).sort_values(["day", "tile"]).reset_index(drop=True)
print(f"{len(scenes)} scenes over {QUERY['label']}; showing {len(picked)} scenes, one per "
      f"tile, from {picked['day'].nunique()} day(s):")
print(picked[["tile", "day", "cloud_cover", "platform"]].to_string(index=False))

# --- 3. Ask Earth Engine for the same scenes ---------------------------------------------
# Match on tile and day. Each test is "this tile, on this day"; the filter keeps a scene
# meeting any of them.

wanted = [
    ee.Filter.And(ee.Filter.eq("MGRS_TILE", row.tile),
                  ee.Filter.date(row.day.strftime("%Y-%m-%d"),
                                 (row.day + pd.Timedelta(days=1)).strftime("%Y-%m-%d")))
    for row in picked.itertuples()
]
area = ee.Geometry.Rectangle(list(QUERY["bbox"]))
found = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
         .filterBounds(area)
         .filter(ee.Filter.Or(*wanted)))

# Earth Engine can lag behind the catalog by a few days, so check what it has.
n_found = found.size().getInfo()
if n_found < len(picked):
    print(f"Earth Engine has {n_found} of those {len(picked)} scenes; the newest may "
          "not be ingested yet. Showing what it has.")
if n_found == 0:
    raise SystemExit("Earth Engine has none of those scenes yet.")

# --- 4. Join them into one picture and add it to the map ---------------------------------
# ``mosaic()`` stacks the images with the last on top, so sort the cloudiest first and
# the clearest scene wins wherever two tiles overlap. Surface reflectance is stored as an
# integer, 10000 meaning 100%, so 3000 is a good white point for a natural-looking picture.

mosaic = found.sort("CLOUDY_PIXEL_PERCENTAGE", False).mosaic()
dates = ", ".join(sorted({f"{d:%Y-%m-%d}" for d in picked["day"]}))

Map.addLayer(mosaic, {"bands": "B4,B3,B2", "min": 0, "max": 3000},
             f"Sentinel-2 true color ({dates})")
# Short-wave infrared, near infrared and red: burned ground shows up dark red or brown.
Map.addLayer(mosaic, {"bands": "B12,B8,B4", "min": 0, "max": 5000},
             f"Sentinel-2 burn view ({dates})", False)   # off until the user turns it on
# The outlines STAC reported, as a vector layer, so the user can see which tile is which.
Map.addLayer(ee.FeatureCollection(stac.footprints(picked)),
             {"strokeColor": "2563eb", "layerType": "geeVector"}, "Scene outlines", False)
Map.centerObject(area, 9)   # always last, or the viewer keeps showing the previous place

if STANDALONE:
    Map.view()
