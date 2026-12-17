# georest

Python clients for geospatial REST APIs (ArcGIS Image, Map and Feature Services, ArcGIS
Portal search, the USFS Enterprise Data Warehouse (EDW), Forest Service FIA estimates and
LCMS summaries, the USGS Water Data OGC API, STAC catalogs), every cloud-native format they
lead to (COG, GeoParquet, FlatGeobuf, PMTiles, COPC lidar and the other vector, raster and tile
formats), cloud storage to write results to and read them back from (Cloud Storage, S3 and
S3-compatible stores, Azure), and an interactive map for all of it.

Everything georest reads and writes comes with `pip install georest`: there are no extras to
choose. The Esri clients use only the standard library. Earth Engine is optional, for
summarizing LCMS over your own polygon.

```bash
pip install georest             # every format, cloud storage, the map, lidar and weather
pip install "georest[ee]"      # adds Earth Engine for usfs.lcms_ee
pip install "georest[mcp]"     # adds georest-mcp, the MCP server for LLM agents (Python 3.10+)
```

Documentation: **[georest.io](https://georest.io)**.

## Quick start

```python
from georest.esri import portal, services
from georest.usfs import edw

# Search the USFS EDW catalog by keyword or theme
hits = edw.search_edw_services("fire")

# Pull features as GeoJSON (layer 63 = "Burned Area Boundaries (All Years)")
geojson = edw.query_features(
    "EDW_MTBS_01", 63,
    where="fire_name LIKE '%CAMERON PEAK%'",
    out_fields="fire_name,acres,year",
)

# Search any ArcGIS Portal - IIPP, ArcGIS Online, USGS, NOAA, USFS, NASA,
# or any ArcGIS Enterprise install
results = portal.searchPortal("naip 2023", portal="agol")

# Generic ArcGIS service operations, on any layer (EDW's queries are these)
imagery = next(h["url"] for h in portal.searchPortal("World Imagery", portal="agol")
               if h["owner"] == "esri" and h["title"] == "World Imagery")
tile_url = services.getImageServiceTileUrl(imagery)
fires = services.queryFeatureService(edw.layer_url("EDW_MTBS_01", 62),
                                     max_features=5000, if_more="page")

# USGS Water Data: find gages in a box, pull a month of daily discharge
from georest.usgs import waterdata

gages = waterdata.search_monitoring_locations(bbox=(-111.7, 36.8, -111.5, 37.0),
                                              site_type_code="ST")
flow = waterdata.get_daily_values("USGS-09380000", "00060",
                                  start="2024-01-01", end="2024-01-31")
flow[["time", "value"]]   # a DataFrame, value as a number

# Forest Service: FIA estimates always come with their sampling error
from georest.usfs import fia, lcms

fia.find_attributes("carbon")                      # what can be estimated
wc = fia.find_evaluations("Oregon")["wc"].iloc[0]  # which inventory
df = fia.estimate(wc, 2, rselected="County code and name")   # se_pct, plots, unreliable
lcms.lcms_summary("Land_Cover", state="Oregon", county="Crook")

# Cloud-native catalogs: find satellite scenes over a place (links only, no pixels)
from georest.cloud import stac

# no catalog named: every catalog with that collection is searched (or query="snow cover")
scenes = stac.search(collections="sentinel-2-l2a", bbox=(-105.9, 40.5, -105.4, 40.8),
                     datetime="2020-08-13/2020-11-11", max_cloud_cover=30)
first = scenes.iloc[0]
stac.assets(first["catalog"], first["collection"], first["id"])   # one row per file, with its link

# The services georest's own modules read, which no catalog lists well: USGS earthquakes,
# FEMA flood hazard, NOAA HRRR and GFS, NASA GIBS, ... (url, module, and the function to call)
from georest import directory

directory.search("flood hazard")
```

## Find data anywhere

`georest.discover.search` asks every source georest reads at once: its own directory of
services, ArcGIS Online and the Imagery portal (IIPP), the Forest Service EDW, the STAC catalogs
georest knows and every catalog [STAC Index](https://stacindex.org/catalogs) lists, Source
Cooperative, and USGS ScienceBase. One table comes back, best matches first, each row saying where
it was found and what to pass next. A source that fails or is slow is named in
`df.attrs["failed"]` instead of raising.

```python
from georest import discover
from georest.cloud import stac

found = discover.search("treemap")
found[["source", "title", "kind", "catalog", "id"]]

# TreeMap on Source Cooperative carries its own STAC catalog; stac.search takes the row,
# and the catalog's one collection is chosen for you
row = found[found["source"] == "sourcecoop"].iloc[0]
stac.search(row, bbox=(-114.2, 46.8, -113.8, 47.1))

# any catalog STAC Index lists works by its slug: here Kentucky From Above's lidar and imagery
kentucky = stac.catalogs("kentucky").iloc[0]
stac.collections(kentucky["name"])
```

The provider modules are also re-exported at the top level, so `from georest import edw`
and `from georest import waterdata` work too. They load lazily, so `import georest` costs
almost nothing.

## Maps

`georest.view` draws ArcGIS services, GeoJSON and XYZ tiles on an interactive
map, with query, legends, time lapses and area charts. `Map.addLayer` works out
what it was given: an ArcGIS feature layer, map service or image service URL, a
tile URL with `{z}`, `{x}` and `{y}`, or GeoJSON (a URL, text or a dict).

```python
import datetime as dt

from georest import directory
from georest.esri import portal, services
from georest.view import Map

# find each service first: no URL is typed in
nfhl = directory.search("national flood hazard layer").iloc[0]          # FEMA, read by georest.fema.nfhl
fires = next(h["url"] for h in portal.searchPortal("WFIGS Interagency Perimeters Current", portal="agol")
             if h["owner"] == "NIFC_Authoritative" and h["title"] == "WFIGS Current Interagency Fire Perimeters")
landsat = next(h["url"] for h in portal.searchPortal("Landsat Multispectral", portal="agol")
               if h["owner"] == "esri_imagery" and h["title"] == "Multispectral Landsat")
hydro = next(h["url"] for h in portal.searchPortal("USGS hydro cached", portal="agol")
             if h["type"] == "Map Service" and "Hydro Cached" in h["title"])
quakes = directory.search("earthquakes").iloc[0]                         # USGS, read by georest.usgs.earthquakes
week_ago = (dt.date.today() - dt.timedelta(days=7)).isoformat()

Map.addLayer(nfhl["url"], {"layers": "show:28"}, "Flood hazard")   # zones draw from about zoom 14 in
Map.addLayer(fires + "/0", {}, "Fire perimeters")
# an image service: every scene in a window, combined per pixel by a reducer
Map.addLayer(landsat, {"time": ("2020-06-01", "2020-09-30"), "reducer": "min"}, "Landsat summer 2020")
# tiles: Query shows the color under the click, named by classLegendDict
Map.addLayer(services.getImageServiceTileUrl(hydro), {"classLegendDict": {"Water body": "cbe6ff"}}, "Hydrography")
# GeoJSON from a URL: the past week's earthquakes
Map.addLayer(f"{quakes['url']}/query.geojson?minmagnitude=2.5&starttime={week_ago}", {}, "Earthquakes")
Map.setCenter(-105.1, 40.6, 9)
Map.turnOnInspector()
Map.view()                       # or Map.export_html("map.html")
```

For a time-enabled image or map service shown as a time lapse, one frame per
time step, use `Map.addTimeLapse(url, viz, name)`. `examples/view_example.py`
shows every kind of input.

### Cloud-native data: find it, map it, summarize it

`georest.cloud.stac` finds data in STAC catalogs (Earth Search, Planetary Computer, USGS LandsatLook,
NASA CMR, any STAC API or static catalog, and Portolan catalogs), and what it finds goes on the map and into analysis like any layer. Any Cloud Optimized GeoTIFF is a map
layer wherever it lives: a local file, `https://`, `s3://`, `gs://` or a GDAL `/vsi` path. The local
view server draws its tiles, and Query and Chart area read the file's real values (a value series over a
time lapse, class areas, the mean, class transitions as a Sankey). The same reads give tables without a
map.

```python
from georest import sample_data
from georest.cloud import stac
from georest.cog import zonal_stats
from georest.view import Map

area = [-105.20, 40.56, -105.06, 40.68]
lulc = stac.search("planetary-computer", "io-lulc-annual-v02", bbox=area)   # signed for you
Map.addTimeLapse(lulc, {"by": "year", "canAreaChart": True}, "Land cover")    # classes from STAC

files = sample_data.paths()                        # small real clips, from the repository or downloaded
Map.addWindTimeLapse(files["wind"], {"units": "mph"}, "HRRR wind")           # u and v as particles
Map.view()

zonal_stats(files["landcover"], area)              # class areas per year
```

A local file that is not a COG is converted once into a cache; a remote one is served with a warning up
to 50 MB and refused above that, naming `georest.cog.to_cog` as the fix. `examples/03_formats.ipynb`
shows all of it.

### Weather: HRRR and WindNinja

NOAA's 3 km HRRR model becomes one COG per hour for any area of the lower 48:
only the fields and area asked for are downloaded, winds are rotated to true north, and files are cached by name.
WindNinja (a separate program) bends HRRR's wind over the terrain at 100 m.

```python
from georest.weather.hrrr import getHRRR
from georest.weather.windninja import getWindNinja
from georest.view import Map

marshall = [-105.40, 39.88, -105.08, 40.06]
hrrr = getHRRR(marshall, "2021-12-30T15:00", "2021-12-30T23:00", "wind")   # {valid time: COG}, plus .table
ninja = getWindNinja(marshall, "2021-12-30T15:00", "2021-12-30T23:00")    # needs WindNinja installed
Map.addWindTimeLapse(hrrr, {"units": "mph"}, "HRRR 3 km")
Map.addWindTimeLapse(ninja, {"units": "mph"}, "WindNinja 100 m")
Map.view()
```

`examples/noaa_weather.ipynb` has a county afternoon with fire weather, Hurricane Helene's rain and gusts, the
Marshall Fire downscaled every way georest knows (MicroMet, shelter, land cover roughness, WindNinja) with a table
of when to use which, GFS beside HRRR, and a regression and a random forest that learn HRRR from GFS. geeViz's `getHRRR` and `getWindNinja` write the same files to a bucket and read them in Earth Engine.

## Layout

| Import path | What it covers |
|---|---|
| `georest.esri.portal` | ArcGIS Portal search and service metadata |
| `georest.report` | One self-contained HTML page of a notebook's findings: text, tables (every row), Plotly charts and georest.view maps with their tiles inline, and the data sources |
| `georest.discover` | One search across every source: georest's directory, ArcGIS Online, IIPP, the EDW, STAC catalogs (georest's and STAC Index's), Source Cooperative and ScienceBase, as one table with what to pass next |
| `georest.directory` | Search the services georest's own modules read (USGS earthquakes and water data, FEMA flood hazard, NOAA HRRR, GFS and the NWS, NASA GIBS, the Forest Service's EDW, FIA and LCMS): each row's URL, the module that reads it and the function to call |
| `georest.esri.services` | Generic Image/Map/Feature Service queries (one request, or paged past the server's limit), window-function analytics, and raster operations |
| `georest.usgs.waterdata` | USGS Water Data OGC API: monitoring locations, daily/continuous values, field measurements, peaks, time-series metadata |
| `georest.usfs` | Forest Service FIA estimates (EVALIDator) with sampling errors, LCMS land cover/use/change summaries, and the two side by side |
| `georest.usfs.edw` | The Forest Service Enterprise Data Warehouse (EDW): catalog search, layer-role tagging, FGDC/ISO metadata, and feature and analytic queries through `georest.esri.services`. It was `georest.esri.edw` until 0.5.2; that name still works, with a deprecation warning |
| `georest.fema.nfhl` | FEMA's National Flood Hazard Layer: the flood zone at a point, when that map took effect, and new maps that are pending or preliminary |
| `georest.fema.openfema` | OpenFEMA disaster declarations: by declared county, or one row per disaster |
| `georest.sources` | One interface for every kind of geo data (describe, render, read, values at points, statistics, class transitions), which the map and the analysis helpers are written against |
| `georest.cog` | Cloud Optimized GeoTIFFs from anywhere as sources: checks, `write_cog`, `to_cog`, `point_values`, `zonal_stats`, and seeded example COGs |
| `georest.cloud.stac` | STAC (SpatioTemporal Asset Catalog) APIs, the standard cloud imagery catalogs use: the catalogs georest knows, their collections, scenes over a place and dates, a scene's file links and footprints, static and Portolan catalogs, several catalogs at once. `georest.cloud.open_asset` opens what it finds: COGs and other rasters, GeoParquet and the other vector formats, PMTiles, COPC lidar |
| `georest.cloud.sourcecoop` | Source Cooperative (source.coop), a host of open datasets with no STAC search API: search its dataset catalog by word and place, and get each dataset's `data.source.coop` folder |
| `georest.weather.hrrr` | NOAA's HRRR (3 km, hourly) as one COG per hour for a region and time window: byte-range downloads of the fields asked for, winds rotated to true north, files cached locally or in any store `georest.storage` writes to |
| `georest.weather.windninja` | HRRR's wind downscaled over the terrain at 100 m by WindNinja, with elevation from USGS 3DEP (WindNinja installed separately) |
| `georest.weather.downscale` | HRRR's wind, temperature, dewpoint and rain sharpened with 3DEP terrain (MicroMet, seconds an hour), or wind by WindNinja |
| `georest.lidar` | USGS 3DEP lidar (COPC), or your own COPC, LAZ and LAS files anywhere, read by area and level of detail into rasters: surface, ground, height above ground (trees and buildings), intensity, density, ground fraction; tree tops and crowns; points on the map |
| `georest.vector` | Vector data in every common format, read in place from anywhere: GeoParquet and GeoArrow (by row group), FlatGeobuf (by its index), GeoPackage, Shapefile, GeoJSON, KML, GPX, CSV, OGC API Features, WFS, vector PMTiles and MBTiles; `write_vector` writes cloud-ready GeoParquet and FlatGeobuf (and the rest) to any store |
| `georest.storage` | Where outputs go: a local folder, `gs://`, `s3://` (and S3-compatible stores), `az://` or `https://`, with each store's own sign-in, and reading back in place (GDAL is given the same credentials) |
| `georest.tiles` | Tile services that describe themselves: `autoViz` reads NASA GIBS colormaps, WMTS colormap links and ArcGIS tile cache legends into the map's legend, Query and Chart area; WMS, WMTS and OGC API Tiles as tile layers |
| `georest.tilearchive` | PMTiles (read by range from anywhere) and MBTiles archives, raster and vector |
| `georest.multidim` | Data cubes read in place: Zarr (v2 and v3, from any store, by chunk), NetCDF, HDF5, Kerchunk references and xarray objects; each variable a band, a time dimension a time lapse |
| `georest.weather.gfs` | NOAA's GFS (0.25 degree, global) as one COG per hour, by byte range like HRRR |
| `georest.weather.learn` | A model of HRRR from GFS (regression or random forest) trained on pairs of the two, scored on held-out dates, that makes HRRR-like files from GFS |
| `georest.noaa` | NWS alerts, forecasts and observations (one unit system per call), NWPS river gauges with flood stages, CO-OPS tides, NHC active storms |

`esri` is the Esri/ArcGIS provider, `usgs` the USGS provider, `usfs` the
USDA Forest Service provider, `fema` the FEMA provider, `noaa` the NOAA
provider, and `cloud` the cloud-native provider. Each sits under
`georest` as a subpackage so providers can be added alongside one another without a
namespace collision, and each is self-contained - its private `_http` (and, for
usgs, `_ogc`) module is its own.

Full per-function reference: **[docs/api.md](docs/api.md)**.
Runnable notebooks: **[examples/](examples/)**. Start with `01_discover`, `02_view` and `03_formats`;
then the notebook for your source (`usfs_fia`, `usgs_water`, `noaa_weather`, ...) or a `guide_*` that
answers one question start to finish. [examples/README.md](examples/README.md) lists them all.

## An MCP server for LLM agents

`georest-mcp` serves georest's data clients as Model Context Protocol tools over stdio:
FIA estimates and LCMS summaries, USGS water data, the river network, elevation,
earthquakes, ScienceBase and water quality, EDW, portal and Feature Service queries,
satellite-scene search (STAC) and Source Cooperative datasets, plus georest's skills. It
has 23 read-only tools and no code execution, and is built on the MCP Python SDK 2, so it
serves both 2026-07-28 clients and those that still open with the initialize handshake.
Register it with your client, e.g. for Claude Code:

```json
{"mcpServers": {"georest": {"command": "georest-mcp"}}}
```

See [docs/api.md](docs/api.md#using-georest-from-an-mcp-server) for what the tools return
and the rules they follow.

## Signing in to ArcGIS Online / Portal

Public services need no sign-in. For secured content, sign in once and every `portal` and
`services` call without an explicit `token=` uses your session, sent only to the portal's
own hosts (never to, say, a public NOAA service).

One-time setup, per AGOL org or Enterprise portal:

1. Content > New item > Developer credentials > **OAuth 2.0 credentials**.
2. Add the redirect URL `http://127.0.0.1:8765/callback`.
3. Note the **client id**. No client secret is needed.

Then pick whichever fits:

```python
from georest.esri import auth

# Notebook or script: browser sign-in; enterprise SSO (SAML/eAuth) works.
auth.login("https://myorg.maps.arcgis.com", client_id="abc123")

# ArcGIS Pro: reuse Pro's session via the arcgis API (run in Pro's Python).
from arcgis.gis import GIS
gis = GIS("Pro")
auth.set_token(gis._con.token, portal=gis.url, refresh=lambda: gis._con.token)

auth.status()   # who you are and until when; never the token
```

For an MCP server or any long-running process, sign in from a terminal once:

```bash
georest-login --portal https://myorg.maps.arcgis.com --client-id abc123
```

That saves a refresh token to `~/.georest/esri_credentials.json`; later processes pick it
up automatically until the refresh token expires (two weeks by default, set by your org),
then run the command again. `georest-login --logout` removes it. `GEOREST_ESRI_PORTAL` and
`GEOREST_ESRI_CLIENT_ID` can stand in for the flags.

## USGS API key

The Water Data API works anonymously, rate-limited to "a few queries per hour". For more,
[get a free key](https://api.waterdata.usgs.gov/signup/) and set `USGS_API_KEY` in the
environment (or call `waterdata.set_api_key(...)` once at startup). The key is sent only as
the `X-Api-Key` header - never in a URL, so it cannot leak through an error message or a
log line. Every result carries the remaining budget when the server reports it
(`fc["rate_limit"]`), and a 429 the server won't let the client wait out raises
`waterdata.RateLimitError` with a `.retry_after` rather than blocking.

## Maintenance tool

```bash
georest-check-themes          # report drift vs. the live EDW catalog
georest-check-themes --emit   # + paste-ready _SERVICE_THEMES entries
```

`georest.usfs.edw._SERVICE_THEMES` is hand-curated and powers theme filtering and description
matching. EDW publishes and retires services without notice, so the table rots
quietly - an untyped service still appears in search results, but as theme
`uncategorized` with no description for keyword matching to reach. Exit status is
0 in sync, 1 drifted, 2 unreachable.

## Migrating from RESTesri

This package was previously a loose `RESTesri/` directory that worked only when the
repository root happened to be on `sys.path`. Update imports:

```python
from RESTesri import edw                    # before
from georest.usfs import edw            # after

from RESTesri._http import fetch_json       # before
from georest.esri._http import fetch_json   # after
```

Then delete any `sys.path.insert(...)` bootstrap - `pip install georest` (or
`pip install -e .` from a clone) makes it unnecessary.

## Development

```bash
git clone https://github.com/redcastle-resources/georest
cd georest
pip install -e ".[dev]"

python -m pytest                              # or: python -m unittest discover -s tests -t .
EDW_LIVE=1 SERVICES_LIVE=1 USGS_LIVE=1 python -m pytest   # include the network tests
```

This is a `src/` layout, so `pip install -e .` is required before the tests can
import the package - that is deliberate. It makes the suite import the installed
artifact rather than the source directory, so a packaging mistake fails loudly
instead of being masked by the working directory.

Live tests skip rather than fail when the servers are unreachable; EDW
intermittently answers 404, 500, `Layer not found`, or 200-with-no-layers for
services that work moments later, and the USGS API rate-limits anonymous callers.
See [tests/README.md](tests/README.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## Requirements

Python 3.9 or newer, and pandas 1.5 or newer. The 3.9 floor is deliberate: ArcGIS Pro
3.0–3.2 ships Python 3.9 (with pandas), and that is squarely this library's audience.

## License

Apache License 2.0 - see [LICENSE](LICENSE).

`portal.py` and `services.py` were ported from
[geeViz](https://github.com/gee-community/geeViz)'s `esriLib.py`, with the
viewer-rendering functions removed; these modules fetch data rather than render it.
