# Cloud-native data discovery, and every format it finds

## Intent

The user's words: "build a more robust data search module to wrap stac,
portolan ... whatever makes sense for cloud native data discovery kind of
like the portal search", then "ensure cog, geoparquet, pmtiles etc are all
included and supported. any other supportable formats? what about lidar?"
And for the COG examples: "get some real data, not made up data", with
discovery "in the first part of the cog example".

georest already finds ArcGIS services (`georest.esri.portal.searchPortal`)
and shows them. This adds the same for cloud-native data: search the public
STAC catalogs (APIs and static files, Portolan among them), get rows that go
straight onto the map or into analysis, and open the formats those catalogs
point to: COG, Zarr and other GDAL rasters, GeoParquet, FlatGeobuf, PMTiles
and the other vector formats, and lidar point clouds (COPC). Each format is a
source under the roadmap's interface (`2026-12-01-sources-roadmap-design.md`),
so the map, Query, Chart area and the analysis helpers work on all of them.

This pulls the roadmap's vector sources (part of phase 4) and catalog
sources (part of phase 5) forward, because discovery is only useful if what
it finds can be opened.

## Goals

1. `georest.stac`: discovery shaped like the portal search.
   - `search_catalogs(query)`: STAC Index (152 public catalogs) plus a
     built-in list of well-known catalogs.
   - `search_collections(query, catalogs=None, bbox=None, datetime=None)`:
     one table across catalogs; server free-text search where a catalog
     conforms to collection search (NASA CMR-STAC), otherwise matching of
     titles, descriptions and keywords on the client.
   - `search_items(collection, bbox=None, datetime=None, query=None,
     limit=100)`: STAC API item search and static catalogs alike.
   - Portolan catalogs (static STAC with the Portolan extension) are walked
     like any static catalog; their GeoParquet and PMTiles assets open as
     sources.
   - Every row says which of its assets georest can open, as what.
2. Results go straight onto the map and into analysis:
   `Map.addLayer(item, {"asset": "visual"})`,
   `Map.addTimeLapse(items, {"asset": "red", ...})`,
   `Map.addLayer(collection_row, {"asset": "gemeentegebied"})`,
   `open_asset(item, asset)` returning a source.
3. Formats, each a georest source with describe, render, read, points and
   statistics:
   - Rasters: COG (done); Zarr, NetCDF and HDF5 (a variable is a band, a
     time dimension a Collection); GRIB2; JPEG 2000; any GDAL raster through
     the COG checks.
   - Vectors: GeoParquet, FlatGeobuf, GeoPackage, Shapefile (zip), GeoJSON,
     KML, CSV with coordinates, PMTiles (vector).
   - Tiles: PMTiles (raster), shown as a tile layer.
   - Lidar: COPC (and LAZ/LAS locally), gridded on the fly into elevation,
     height, intensity, classification and point density.
4. Real example data replacing the made-up scene in `cog_examples.ipynb`,
   found through `georest.stac` in the notebook's first section; small
   clips committed with their sources and licenses.
5. A notebook per family: discovery, vectors, lidar; tests run them.

## Non-goals

- Publishing catalogs (writing Portolan or STAC). Asked about, not chosen.
- CARTO: its catalog needs an account; listed as a later candidate only.
- Requester-pays buckets (USGS LandsatLook's assets): searchable, and
  opening says it needs paying credentials.
- 3D point rendering. Lidar is shown as gridded rasters on the 2D map.
- Writing vector formats.

## Anti-goals

- No new core dependency: discovery is standard library only, like
  `georest.esri`. Formats come in extras.
- No silent wrong answers: a vector Chart area reports area of features
  clipped to the drawn shape, not whole features; a lidar statistic says
  which points it used (classes, returns) and the grid size.
- Nothing downloaded whole that can be read in parts; a format with no
  partial reads follows the COG rule (local converted or read whole, remote
  small with a warning, remote large refused).

## Constraints

- Extras: `georest[cog]` (exists) grows nothing; `georest[vector]`:
  `pyogrio`, `pyarrow`, `shapely`; `georest[lidar]`: `laspy[lazrs]`;
  `georest[multidim]`: nothing beyond `cog` (GDAL in rasterio reads Zarr,
  NetCDF, HDF5, GRIB). PMTiles vector tiles are decoded with
  `mapbox-vector-tile` in `georest[vector]`.
- Verified on 2026-12-01: Earth Search (9 collections, item search),
  Planetary Computer (138 collections, item search, CQL2 filter, anonymous
  SAS tokens at `/api/sas/v1/token/<collection>`), USGS LandsatLook (item
  search, filter), NASA CMR-STAC (collection search with free text), STAC
  Index `/api/catalogs` (152 entries), and the Portolan catalog
  `data.source.coop/cholmes/portolan-nl/catalog.json` (Portolan v0.3.0
  extension; collections with GeoParquet and PMTiles assets).
- Project conventions as in the earlier specs (US English, no em dashes,
  never numbered sections, never truncate outputs, mutation-checked fixes,
  live tests opt-in by environment variable).

## Approaches considered

1. **georest's own STAC client on the standard library (chosen).** Same
   style as `searchPortal`: plain HTTP, dicts and DataFrames, no new core
   dependency; one model for STAC APIs, static catalogs and Portolan;
   Planetary Computer signing built in. Paging and filters are ours to
   write.
2. Wrap `pystac-client`: mature, but a new core dependency, no text search
   of static catalogs, and Portolan still needs our own code.
3. STAC Index only, linking out: cheap, but nothing goes on the map.

The user chose 1.

## Design

### Discovery (georest.stac)

- `CATALOGS`: name -> {url, kind: "api" | "static", signing, notes} for
  earth-search, planetary-computer, landsatlook, cmr, and portolan-nl;
  `search_catalogs` adds STAC Index's list (cached for the process).
- Results are lists of dicts (as `searchPortal`), each with `kind`
  ("catalog", "collection" or "item"), `id`, `title`, `description`,
  `catalog`, `url`, `bbox`, `datetime` or `interval`, `license`,
  `keywords`, `assets` ({key: {href, type, roles, opens_as}}) and `_raw`.
  `to_frame(results)` makes a DataFrame.
- `opens_as` per asset: "cog", "raster" (GDAL, not cloud-optimized),
  "zarr", "geoparquet", "flatgeobuf", "pmtiles-vector", "pmtiles-raster",
  "copc", "vector" (other OGR), or null (thumbnails, metadata). From the
  media type first, the extension second.
- Static catalogs: breadth-first walk of `child` links with a page budget
  and a process cache; item links followed only for `search_items`.
- Item search: STAC API `POST /search` with `collections`, `bbox`,
  `datetime`, `limit`, `query` (or CQL2 `filter` where conformed), following
  `next` links until `limit`; static catalogs filter items on the client.
- Planetary Computer: hrefs signed with the collection's SAS token when
  opened (token cached until 5 minutes before its expiry).
- Errors name the catalog and what failed; a catalog that does not answer
  is reported in the result's `.attrs["failed"]` (DataFrame) or a warning,
  never silently dropped.

### Opening what was found

- `georest.stac.open_asset(item_or_row, asset=None)` returns the source for
  that asset (`COGSource`, `VectorSource`, `PMTilesSource`, `COPCSource`,
  a multidimensional raster Collection), choosing the asset by
  `opens_as` when not named.
- `Map.addLayer` and `addTimeLapse` accept these rows; `viz["asset"]`
  names the asset; a list of items is a time lapse labeled by datetime.

### Vector sources (georest.vector)

- `VectorSource(src, layer=None)`: GeoParquet through pyarrow (row groups
  filtered by bbox when the file has a bbox covering column or GeoParquet
  1.1 bbox), others through pyogrio with a bbox filter; remote files over
  `/vsicurl/` and the object stores.
- Map: a small result (under a feature budget) is a GeoJSON layer as now;
  a larger one is drawn by the view server as tiles (render), and Query asks
  the server for features at the point.
- Chart area: area by a class property (`chartField`), or sums and means of
  numeric fields, over features clipped to the drawn shape.
- PMTiles: raster archives are a tile layer served by the view server;
  vector archives are decoded on the server and drawn as tiles, with Query
  returning the features of the tile under the point.

### Lidar (georest.lidar)

- `COPCSource(src)`: COPC over range requests with laspy; local LAZ/LAS
  read whole (under a point budget).
- Gridded on the fly at a scale picked from the zoom or given: `elevation`
  (max of first returns), `ground` (min of ground class), `height` (the
  two subtracted), `intensity`, `classification` (most common class, with
  the ASPRS class names and colors as a legend), `density` (points per
  square meter).
- `viz["lidar"]` picks the grid; statistics are on that grid and say its
  cell size and the classes used.
- 3DEP: Planetary Computer's `3dep-lidar-copc` items open directly;
  its `3dep-lidar-dsm`, `dtm` and `hag` COGs are the fast path for large
  areas and the notebook says when to use which.

### Real example data

- `scripts/make_example_data.py` finds each dataset with `georest.stac` and
  writes small clips near Fort Collins, Colorado, to `examples/data/`
  (a few MB in all), with `SOURCES.md` naming each dataset, its catalog
  item and its license:
  - land cover: ESA WorldCover 10 m 2020 and 2021;
  - NDVI and RGB: Sentinel-2 L2A from Earth Search (monthly 2024, least
    cloudy scene per month, NDVI computed from red and NIR);
  - elevation: Copernicus DEM 30 m;
  - wind: HRRR hours of the Marshall Fire (2021-12-30), as u and v;
  - vectors: a GeoParquet and a FlatGeobuf clip (county or watershed
    boundaries) and one PMTiles archive;
  - lidar: one small COPC clip from 3DEP.
- `make_test_cogs` stays for tests that need exact known values.
- `cog_examples.ipynb` opens with discovery (search, then map the found
  items), then works on the real clips; `discovery_examples.ipynb`,
  `vector_examples.ipynb` and `lidar_examples.ipynb` cover the rest.
- Tests run the notebooks offline on the committed clips; their search
  cells are live-only.

## Phases

1. Discovery (`georest.stac`) and opening COG assets from results; the
   real example data; the COG notebook's discovery section.
2. Vector sources: GeoParquet, FlatGeobuf and the other OGR formats, on
   the map and in analysis; Portolan's tables.
3. PMTiles (raster and vector).
4. Multidimensional rasters: Zarr, NetCDF, HDF5, GRIB2.
5. Lidar (COPC).

Each phase is its own plan and release; the source and route contracts
from phase 1 of the roadmap run for every new source.

## Left to the builder

- Page budgets, cache lifetimes and feature, point and tile budgets.
- The exact keyword-matching rule for client-side collection search.
- Which county or watershed layer the vector example clips.
