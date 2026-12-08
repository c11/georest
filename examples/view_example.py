"""georest.view: Map.addLayer takes anything, and works out what it was given.

   - an ArcGIS feature layer, map service or image service URL, with its
     options in viz (where, layers, time, reducer, ...)
   - an XYZ tile URL; Query shows the color under the click, and the
     classLegendDict class it matches
   - GeoJSON as a URL, as text, or as a dict

Map.addTimeLapse plays a time-enabled ArcGIS service, one frame per time step.
No Earth Engine: geeViz's Map takes Earth Engine objects and asset ids too.

Every service is found first, by georest's search functions (portal,
edw, directory), and used from what was found: no URL is typed in.
"""
import datetime as dt
import json

from georest import directory
from georest.esri import portal, services
from georest.usfs import edw
from georest.view import Map

# ---- finding the data ----
# MTBS burned areas (all years), from the Forest Service's Enterprise Data Warehouse
mtbs = next(s for s in edw.search_edw_services("mtbs") if s["type"] == "MapServer")
burned = next(layer for layer in edw.get_service_info(mtbs["name"])["layers"]
              if layer["name"].startswith("Burned Area") and "All Years" in layer["name"])
MTBS_FIRES = edw.layer_url(mtbs["name"], int(burned["id"]))
# Esri's Landsat multispectral image service, on ArcGIS Online
LANDSAT = next(h["url"] for h in portal.searchPortal("Landsat Multispectral", portal="agol")
               if h["owner"] == "esri_imagery" and h["title"] == "Multispectral Landsat")
# LCMS annual change, on the Interagency Imagery Portal (IIPP)
LCMS_CHANGE = next(h["url"] for h in portal.searchPortal('LCMS annual change type:"Image Service"', portal="iipp", limit=100)
                   if "AnnualChange" in h["title"] and h["title"].endswith("_CONUS"))
# the USGS National Map's hydrography tile cache, on ArcGIS Online
hydro = next(h for h in portal.searchPortal("USGS hydro cached", portal="agol")
             if h["type"] == "Map Service" and "Hydro Cached" in h["title"])
HYDRO_TILES = services.getImageServiceTileUrl(hydro["url"])
# the past week's earthquakes as GeoJSON, from the USGS service georest.usgs.earthquakes reads
quakes = directory.search("earthquakes").iloc[0]
week_ago = (dt.date.today() - dt.timedelta(days=7)).isoformat()
QUAKES = f"{quakes['url']}/query.geojson?minmagnitude=2.5&starttime={week_ago}"
# FEMA's National Flood Hazard Layer, which georest.fema.nfhl reads
NFHL = directory.search("national flood hazard layer").iloc[0]["url"]
ZONE_LAYER = 28  # its flood hazard zones

# ArcGIS: the URL says which kind of service it is.
# A feature layer (MTBS fire perimeters), filtered in viz
Map.addLayer(MTBS_FIRES,
             {"where": "year >= 2015", "chartField": "fire_type", "canAreaChart": True}, "Fires since 2015 (feature layer)")

# A map service, one sublayer: FEMA's flood hazard zones (they draw from zoom 14 in)
Map.addLayer(NFHL, {"layers": f"show:{ZONE_LAYER}"}, "Flood hazard (map service)")

# An image service with a reducer: every Landsat scene from summer 2020,
# combined per pixel by the minimum (clouds, the brightest pixels, drop out).
# The reducer is "first", "last", "min", "max", "mean", "sum" or "blend".
Map.addLayer(LANDSAT,
             {"time": ("2020-06-01", "2020-09-30"), "reducer": "min",
              "renderingRule": {"rasterFunction": "Natural Color with DRA"}},
             "Landsat summer 2020, min (image service)", visible=False)

# A time-enabled image service as a time lapse: use addTimeLapse, not addLayer
Map.addTimeLapse(LCMS_CHANGE,
                 {"canAreaChart": True, "areaChartParams": {"line": True, "sankey": True}},
                 "LCMS annual change (time lapse)", visible=False)

# XYZ tiles: Query reads the color under the click. With classLegendDict, it
# names the class whose color is nearest; without it, the color itself.
Map.addLayer(HYDRO_TILES,
             {"classLegendDict": {"Water body": "cbe6ff", "Stream or river": "78b0f0"}, "maxZoom": 16},
             "USGS hydrography (tiles, with a legend)")

# GeoJSON: a URL (loaded by the viewer), text, or a dict
Map.addLayer(QUAKES,
             {"strokeColor": "d62728", "strokeWeight": 4}, "Earthquakes this week (GeoJSON URL)", visible=False)
Map.addLayer({"type": "Feature", "properties": {"name": "Cameron Peak study area"},
              "geometry": {"type": "Polygon", "coordinates": [[[-105.9, 40.5], [-105.5, 40.5], [-105.5, 40.75],
                                                               [-105.9, 40.75], [-105.9, 40.5]]]}},
             {"strokeColor": "ffffff", "strokeWeight": 2}, "Study area (GeoJSON dict)")
Map.addLayer(json.dumps({"type": "Feature", "properties": {"name": "Horsetooth Reservoir"},
                         "geometry": {"type": "Point", "coordinates": [-105.16208, 40.56226]}}),
             {"strokeColor": "1f77b4"}, "A point (GeoJSON text)")

Map.setCenter(-105.4, 40.6, 11)
Map.turnOnInspector()
Map.setTitle("Everything addLayer takes")

if __name__ == "__main__":
    # run as a script, view() keeps the local server up after the script ends
    print(Map.view(), flush=True)
