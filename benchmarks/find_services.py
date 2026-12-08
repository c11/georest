"""Find the live tile services the tile benchmarks read, by search (never
typed URLs), and write them to benchmarks/services.json for
bench_tiles.mjs.

    python benchmarks/find_services.py

- a thematic GIBS time lapse (MODIS land cover, yearly), with its legend
- a continuous GIBS time lapse (MODIS NDVI, monthly), with its color ramp
- the NLCD 2021 WMS, found on ArcGIS Online, with the NLCD classes
- the USGS National Map hydrography tile cache, found on ArcGIS Online
"""
import json
import pathlib

from georest import tiles
from georest.esri import portal, services

out = {}

# GIBS: the products found by title among the GIBS layers
layers = tiles.gibs_layers()
land = next(lay for lay in layers if lay["id"].startswith("MODIS_Combined_L3_IGBP_Land_Cover_Type_Annual"))
url, viz = tiles.gibs(land["id"], start="2001-01-01", end="2024-12-31")
times = viz.pop("times")
out["gibs_landcover"] = {"name": land["title"], "template": url, "times": times, "viz": viz}

ndvi = next(lay for lay in layers if lay["id"] == "MODIS_Terra_L3_NDVI_Monthly")
url, viz = tiles.gibs(ndvi["id"], start="2024-01-01", end="2024-12-31")
times = viz.pop("times")
out["gibs_ndvi"] = {"name": ndvi["title"], "template": url, "times": times, "viz": viz}

# NLCD 2021 land cover, a WMS found on ArcGIS Online (as examples/geoview_starter.ipynb)
hits = portal.searchPortal("", portal="agol", raw_q='NLCD 2021 land cover type:"WMS"', data_only=False)
nlcd = next(h["url"] for h in hits if "2021" in h["title"] and "mrlc.gov" in (h["url"] or ""))
url, viz = tiles.wms(nlcd, tiles.wms_layers(nlcd)[0])
out["nlcd_wms"] = {"name": viz["name"], "template": url, "viz": {
    **viz,
    "classLegendDict": {"Open water": "466b9f", "Developed, open space": "dec5c5", "Developed, low intensity": "d99282",
                        "Developed, medium intensity": "eb0000", "Developed, high intensity": "ab0000",
                        "Barren": "b3ac9f", "Deciduous forest": "68ab5f", "Evergreen forest": "1c5f2c",
                        "Mixed forest": "b5c58f", "Shrub/scrub": "ccb879", "Grassland/herbaceous": "dfdfc2",
                        "Pasture/hay": "dcd939", "Cultivated crops": "ab6c28", "Woody wetlands": "b8d9eb",
                        "Emergent herbaceous wetlands": "6c9fb8"}}}

# the USGS National Map's hydrography tile cache (as examples/view_example.py)
hydro = next(h for h in portal.searchPortal("USGS hydro cached", portal="agol")
             if h["type"] == "Map Service" and "Hydro Cached" in h["title"])
out["usgs_hydro"] = {"name": hydro["title"], "template": services.getImageServiceTileUrl(hydro["url"]), "viz": {}}

path = pathlib.Path(__file__).with_name("services.json")
path.write_text(json.dumps(out, indent=2), encoding="utf8")
for k, v in out.items():
    print(k, "-", v["name"], "-", v["template"], "-", len(v.get("times") or []), "frames")
