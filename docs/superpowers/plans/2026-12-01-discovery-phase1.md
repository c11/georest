# Discovery phase 1: georest.stac, opening what it finds, real example data

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Search public STAC catalogs (APIs, static, Portolan) like the portal search, open what they find as georest sources and map layers, and replace the made-up example scene with small real clips shown in `cloud_native_examples.ipynb`.

**Architecture:** `georest.stac` is a standard-library STAC client (HTTP, paging, filters, catalog walking) returning `Results` lists of plain dicts. `open_asset` turns a result's assets into sources: a `COGSource` (with a re-signing hook), a `StackSource` (several assets as bands) or a `MosaicSource` (items sharing a date). The Map accepts result rows through `classify`'s new "stac" kind; geeViz shares it.

**Tech Stack:** Python standard library (`urllib`, `json`) for discovery; numpy, rasterio, rio-tiler (the `cog` extra) for opening; nbformat and nbclient for the notebook test.

**Spec:** `docs/superpowers/specs/2026-12-01-discovery-and-formats-design.md` (phase 1, "Decisions from the builder check"); the source interface in `docs/superpowers/specs/2026-12-01-sources-roadmap-design.md`.

## Global Constraints

- `georest.stac` imports only the standard library, pandas and `georest` (`tests/test_packaging.py` gets a `STAC_EXTRA = {"pandas"}` rule); opening assets imports `georest.cog` lazily.
- User-Agent `georest/<version>` on every request; timeouts 30 s; 429, 500, 502, 503, 504 and dropped connections retried 3 times (1, 2, 4 s).
- Results are `Results` (a `list` subclass) of dicts with `kind`, `id`, `title`, `description`, `catalog`, `url`, `bbox`, `datetime` or `interval`, `license`, `keywords`, `assets`, `_raw`; plus `.failed` (list of `{"catalog", "error"}`) and `.to_frame()` (DataFrame, `attrs["failed"]`).
- `assets[key]` = `{"href", "type", "roles", "title", "opens_as"}`; `opens_as` in `{"cog", "raster", "zarr", "geoparquet", "flatgeobuf", "pmtiles-vector", "pmtiles-raster", "copc", "vector", None}`.
- Live network tests are opt-in: `STAC_LIVE=1` (or `EDW_LIVE=1`); offline tests use recorded responses under `tests/fixtures/stac/`.
- Example clips total under 10 MB; `SOURCES.md` names dataset, catalog item ids and license for each.
- Conventions: US English, no em dashes, never numbered sections, never truncate outputs, mutation-check fixes, explicit `git add` paths, no push, CHANGELOG lines added (the file stays uncommitted with the earlier unreleased entries).

## Review Focus

1. One catalog down or slow: the others still answer, the failure is in `.failed` and a `UserWarning`, and the call returns within the timeout budget (Task 2).
2. Paging: `next` links are followed until `limit`, and a `next` that repeats or loops stops the walk instead of hanging (Task 3).
3. A Planetary Computer signature that expires while a map is open: the next tile re-signs and draws (Task 4).
4. Static catalogs with relative links (`./`, `../`) and a child link that points back up: hrefs resolve against their own document and the walk visits each document once (Task 2).
5. Items for one date from two tiles or orbits: one mosaic frame per date, so labels stay unique and transitions pair the right frames (Task 6).

---

### Task 1: HTTP, results and what each asset opens as

**Files:**
- Create: `src/georest/stac/__init__.py`, `src/georest/stac/_http.py`, `src/georest/stac/_results.py`, `src/georest/stac/_assets.py`
- Modify: `tests/test_packaging.py` (stac rule)
- Test: `tests/stac/__init__.py`, `tests/stac/fakes.py` (a `FakeWeb` that answers `get_json` from a `{url or (url, body): json}` table and records calls), `tests/stac/test_results.py`, `tests/stac/test_assets.py`

**Interfaces:**
- Produces:
  - `_http.get_json(url, *, body=None, headers=None, timeout=30) -> dict` (POST when `body` is given, JSON in and out); raises `STACError(catalog_or_url, message, status=None)`.
  - `Results(list)` with `.failed: list[dict]` and `.to_frame() -> DataFrame` (one row per result, `assets` as a dict column, `attrs["failed"]`).
  - `row_from_item(item: dict, catalog: str, self_url: str) -> dict`, `row_from_collection(coll: dict, catalog: str, self_url: str) -> dict`, `row_from_catalog(cat: dict, catalog: str, self_url: str) -> dict`, all resolving relative hrefs against `self_url`.
  - `opens_as(asset: dict) -> str | None`: media type first (`profile=cloud-optimized` -> "cog"; `image/tiff` -> "raster"; `application/vnd+zarr` or href ending `.zarr` -> "zarr"; `application/vnd.apache.parquet` -> "geoparquet"; `application/vnd.flatgeobuf` -> "flatgeobuf"; `application/vnd.pmtiles` -> "pmtiles-vector" unless roles or `pmtiles:tile_type` say raster; `application/vnd.laszip+copc` or `.copc.laz` -> "copc"; GeoJSON, GeoPackage, KML, zipped Shapefile -> "vector"), extension second, None for thumbnails, metadata and JSON.

- [ ] **Step 1: Record fixtures** (one live run of a small script in the scratchpad, saved under `tests/fixtures/stac/`): Earth Search root, `/collections`, one `sentinel-2-l2a` item; Planetary Computer root, `/collections/io-lulc-annual-v02`, one item; CMR root; STAC Index `/api/catalogs`; portolan-nl `catalog.json`, `kadaster/catalog.json`, `kadaster/bestuurlijke_gebieden/collection.json`.
- [ ] **Step 2: Write the failing tests**:

```python
def test_item_row_has_the_common_fields_and_absolute_hrefs(): ...   # PC io-lulc item: kind "item", datetime, assets["data"]["opens_as"] == "cog"
def test_static_collection_row_resolves_relative_hrefs(): ...      # portolan: "./gemeentegebied.parquet" -> https://data.source.coop/.../gemeentegebied.parquet
def test_opens_as_by_media_type_then_extension(): ...              # a table of (asset dict, expected) covering every value
def test_sentinel_2_jp2_assets_are_rasters_not_cogs(): ...         # "red-jp2" -> "raster", "red" -> "cog"
def test_results_to_frame_carries_failures(): ...
def test_get_json_retries_then_names_the_url(monkeypatch): ...     # 503 x3 -> STACError mentioning the URL; 503 then 200 -> data
```

- [ ] **Step 3: Run** `pytest tests/stac -q`. Expected: FAIL (no module).
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** `pytest tests/stac tests/test_packaging.py -q`. Expected: PASS.
- [ ] **Step 6: Commit** `feat(stac): HTTP, results rows and what each asset opens as`.

### Task 2: Catalogs and collection search

**Files:**
- Create: `src/georest/stac/_catalogs.py`, `src/georest/stac/_walk.py`
- Test: `tests/stac/test_collections.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `CATALOGS: dict[str, dict]` with `earth-search` (`https://earth-search.aws.element84.com/v1`, api), `planetary-computer` (`https://planetarycomputer.microsoft.com/api/stac/v1`, api, signing "planetary-computer"), `landsatlook` (`https://landsatlook.usgs.gov/stac-server`, api, notes "assets are requester pays"), `cmr` (`https://cmr.earthdata.nasa.gov/stac`, api, auth "earthdata"), `portolan-nl` (`https://data.source.coop/cholmes/portolan-nl/catalog.json`, static, portolan).
  - `search_catalogs(query=None) -> Results` (rows of kind "catalog": the built-in list, then STAC Index `https://stacindex.org/api/catalogs`, matched on title, summary and id; cached for the process).
  - `search_collections(query=None, catalogs=None, bbox=None, datetime=None, limit=100) -> Results`: `catalogs` is a name, URL or list of them (default: every built-in); per catalog: server free text (`/collections?q=`) when its conformance lists `collection-search#free-text`, otherwise its `/collections` (paged) or a static walk; then client matching: every query term (case-insensitive) in title, id, description or keywords; `bbox` and `datetime` overlap the collection extent.
  - `walk(url, *, want="collections", page_budget=200) -> Iterator[dict]`: breadth-first over `child` (and `item` when `want="items"`) links, each document fetched once (by absolute URL), stopping at the budget with a `UserWarning` naming it.
  - Catalog failures: caught per catalog, appended to `.failed`, warned; other catalogs continue. Catalogs are queried in threads (one each).

- [ ] **Step 1: Write the failing tests** (FakeWeb from the fixtures):

```python
def test_collections_across_catalogs_match_terms(): ...             # "sentinel 2" finds sentinel-2-l2a on earth-search
def test_cmr_uses_server_free_text(): ...                           # the request carries q=...
def test_portolan_collections_found_by_walking(): ...               # "gebieden" finds bestuurlijke_gebieden; assets opens_as geoparquet and pmtiles-vector
def test_a_failed_catalog_is_listed_and_warned_not_fatal(): ...     # Review Focus 1
def test_static_walk_visits_each_document_once_and_resolves_relative_links(): ...  # Review Focus 4 (a fixture whose child points back to its parent)
def test_walk_stops_at_the_page_budget_with_a_warning(): ...
def test_search_catalogs_includes_builtins_and_stac_index(): ...
def test_bbox_and_datetime_filter_collections_by_extent(): ...
```

- [ ] **Step 2: Run** `pytest tests/stac/test_collections.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/stac -q`. Expected: PASS. Mutation check: drop the visited-set in `walk`; the cycle test must fail (time out guarded by the budget); restore.
- [ ] **Step 5: Commit** `feat(stac): catalogs, collection search and static catalog walking`.

### Task 3: Item search

**Files:**
- Create: `src/georest/stac/_items.py`, `src/georest/stac/_filters.py`
- Test: `tests/stac/test_items.py`, `tests/stac/test_filters.py`

**Interfaces:**
- Produces:
  - `search_items(collection, catalog=None, bbox=None, datetime=None, query=None, filter=None, limit=100, sortby=None) -> Results`; `collection` is an id (with `catalog`), a collection row, or a static collection URL.
  - API: `POST {root}/search` with `collections`, `bbox`, `datetime`, `limit` (page size min(limit, 100)), then `next` links (POST bodies as the link says, or GET) until `limit` results; a `next` whose href and body equal a previous one stops the loop.
  - `query`: `{prop: {op: value}}`, ops `eq, neq, lt, lte, gt, gte, in`. Sent as the query extension when the root conforms to `item-search#query`, as CQL2 JSON (`filter-lang: cql2-json`) when it conforms to `item-search#filter` only, and evaluated locally for static catalogs (`_filters.matches(item, query) -> bool`); any other op raises `ValueError` listing the ops.
  - `filter`: CQL2 JSON passed through on conforming APIs; `ValueError` for static catalogs naming `query` as the portable form.
  - `datetime` accepts a string interval (`"2024-06-01/2024-08-31"`), a date, or a pair; `bbox` is validated (west < east, south < north) with the message from `georest.sources.geometry_of`.

- [ ] **Step 1: Write the failing tests**:

```python
def test_api_search_posts_and_follows_next_until_limit(): ...       # 2 pages of 100 from fixtures, limit 150 -> 150 rows
def test_a_repeating_next_link_stops(): ...                         # Review Focus 2
def test_query_goes_as_query_extension_or_cql2_by_conformance(): ...
def test_static_items_filtered_locally_by_query_bbox_and_datetime(): ...
def test_unknown_operator_names_the_supported_ones(): ...
def test_raw_filter_on_a_static_catalog_says_use_query(): ...
def test_no_matches_is_an_empty_results_not_an_error(): ...
```

- [ ] **Step 2: Run** the new tests. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/stac -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(stac): item search (APIs and static catalogs, portable query, CQL2)`.

### Task 4: Signing and credentials

**Files:**
- Create: `src/georest/stac/_sign.py`
- Modify: `src/georest/cog/_source.py` (`COGSource(src, gdal_env=None, signer=None)`)
- Test: `tests/stac/test_sign.py`, `tests/cog/test_signer.py`

**Interfaces:**
- Produces:
  - `sign(href, catalog) -> tuple[str, float | None]` (the href to read and its expiry as epoch seconds): Planetary Computer through `{root without /stac/v1}/sas/v1/token/{collection}` (token cached per collection until 5 minutes before `msft:expiry`); others unchanged.
  - `signer_for(href, catalog, collection) -> Callable[[], tuple[str, float | None]] | None`.
  - `COGSource(..., signer=None)`: when given, the path comes from the signer; any read (tile, render, read, sample_points, describe) re-signs when the cached expiry is within 300 s; the COG check runs once on the first signed path.
  - Earthdata (catalog `auth == "earthdata"`): `gdal_env["GDAL_HTTP_HEADERS"] = "Authorization: Bearer <EARTHDATA_TOKEN>"`; without the variable, opening raises `PermissionError("... set EARTHDATA_TOKEN ...")`. Requester-pays (`landsatlook` notes or `storage:requester_pays`): `PermissionError` naming it.

- [ ] **Step 1: Write the failing tests**:

```python
def test_planetary_computer_token_is_cached_until_near_expiry(): ...
def test_cog_source_re_signs_before_a_read_after_expiry(): ...     # Review Focus 3: a fake signer with a clock; second tile uses the new href
def test_earthdata_without_a_token_says_what_to_set(): ...
def test_requester_pays_is_refused_with_a_message(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/stac tests/cog -q`. Expected: PASS. Mutation: make the re-sign margin 0 and the clock just past expiry; the re-sign test fails; restore.
- [ ] **Step 5: Commit** `feat(stac): signing that keeps maps drawing; Earthdata and requester-pays messages`.

### Task 5: Opening assets, one or several as bands

**Files:**
- Create: `src/georest/stac/_open.py`, `src/georest/sources/_stack.py`
- Test: `tests/stac/test_open.py`, `tests/sources/test_stack.py`

**Interfaces:**
- Produces:
  - `open_asset(row_or_item, asset=None) -> Source`: `asset` a key or a list of keys; default the first asset with `opens_as` "cog" (then "raster"). A key whose `opens_as` is a later phase raises `NotImplementedError` naming the format and the phase ("GeoParquet opens in the next georest release (vector sources)").
  - Classes from STAC: `classification:classes` (`value`, `description` or `name`, `color_hint`) or `file:values` (`values`, `summary`) become the source's `describe().classes` when the file carries none; missing colors come from a stable palette, and `io-lulc-annual-v02` uses Impact Observatory's: Water `#419bdf`, Trees `#397d49`, Flooded vegetation `#7a87c6`, Crops `#e49635`, Built area `#c4281b`, Bare ground `#a59b8f`, Snow/ice `#a8ebff`, Clouds `#616161`, Rangeland `#e3e2c3`; value 0 ("No Data") is nodata.
  - `StackSource(sources: dict[str, Source])` (in `georest.sources`): bands named by the keys, each read on the first source's grid (`read(crs=, bounds=, shape=)`), `render`/`tile` stacking the same way; `describe()` bounds are the intersection.
- Item rows passed to the Map carry their catalog and collection so `open_asset` can sign.

- [ ] **Step 1: Write the failing tests** (local COGs written with `write_cog` stand in for asset hrefs):

```python
def test_open_one_cog_asset(): ...
def test_open_a_list_stacks_bands_named_by_asset(): ...           # red (10 m) + nir (20 m) -> 2 bands on the red grid
def test_stac_classes_become_the_legend(): ...                     # file:values with summaries + the IO palette
def test_a_later_phase_format_says_when(): ...
def test_stack_points_and_statistics_name_the_assets(): ...
```

- [ ] **Step 2–5:** run (FAIL), implement, run `pytest tests/stac tests/sources tests/cog -q` (PASS), commit `feat(stac): open_asset and StackSource (several assets as bands)`.

### Task 6: Mosaics and time series from items

**Files:**
- Create: `src/georest/sources/_mosaic.py`, `src/georest/stac/_series.py`
- Test: `tests/sources/test_mosaic.py`, `tests/stac/test_series.py`

**Interfaces:**
- Produces:
  - `MosaicSource(sources: list[Source])`: first valid pixel in list order for `tile`, `render` and `read` (all read on one grid: `read` of the first in the union of bounds, the others with `crs=, bounds=, shape=`); `sample_points` takes the first non-NaN; `describe()` bounds are the union; classes from the first.
  - `items_collection(items, asset=None, by="day") -> Collection`: items grouped by date (`by="day"`, or "month", "year", or "time" for exact datetimes), each group sorted by `eo:cloud_cover` ascending (missing last) and made a `MosaicSource` when it has more than one item; labels `YYYY-MM-DD` (or `YYYY-MM`, `YYYY`, ISO time); groups in time order.

- [ ] **Step 1: Write the failing tests**:

```python
def test_mosaic_fills_from_the_next_source_where_the_first_has_no_data(): ...
def test_items_on_one_date_become_one_frame(): ...                # Review Focus 5: 3 items, 2 dates -> 2 labels, the 2-item date is a MosaicSource
def test_least_cloudy_item_wins(): ...
def test_group_by_month_labels(): ...
def test_mosaic_passes_the_source_contract(): ...                  # SourceContract with two half-covering COGs
```

- [ ] **Step 2–5:** run (FAIL), implement, run `pytest tests/sources tests/stac -q` (PASS), commit `feat(sources): MosaicSource; time series from STAC items`.

### Task 7: STAC rows on the map (georest and geeViz)

**Files:**
- Modify: `src/georest/view/_inputs.py` (kind "stac"), `src/georest/view/_map.py` (`addLayer`, `addTimeLapse`, `centerObject` via `bounds_of`), `C:\RCR\geeVizBuilder\geeViz\geeView.py` (`addLayer`, `addTimeLapse` route "stac" to `_add_cog`)
- Test: `tests/view/test_stac_map.py`, `C:\RCR\geeVizBuilder\geeViz\tests\test_cog_layers.py` (new cases)

**Interfaces:**
- `classify(obj)` returns `("stac", obj)` for: a dict with `"type": "Feature"` and `"assets"`; a dict with `"type": "Collection"` and `"extent"`; a georest result row (`kind` in item, collection); a `Results` of items. Checked before the portal-result rule.
- `Map.addLayer(row, {"asset": ..., ...viz})`: `open_asset(row, viz.pop("asset", None))` then `cog_layer`; `Map.addTimeLapse(items_or_results, {"asset": ..., "by": "day"})`: `items_collection` then `cog_layer(timelapse=True)`; a collection row's assets (not items) for `addLayer`.
- `bounds_of` accepts rows (their `bbox`).

- [ ] **Step 1: Write the failing tests**: an item row draws as a `cog` layer with its STAC classes as legend; a list of items is a `cog.timelapse` with date labels and mosaics per date; a collection row with a later-phase asset raises the phase message; a portal result dict still classifies "esri"; geeViz adds an item row next to an Earth Engine layer.
- [ ] **Step 2–5:** run (FAIL), implement, run `pytest tests/view tests/stac -q` and `venv\Scripts\python.exe -m pytest geeViz/tests/test_cog_layers.py geeViz/tests/test_addlayer_inputs.py -q` from `C:\RCR\geeVizBuilder` (PASS), commit in georest (`feat(view): STAC results on the map`); geeViz stays uncommitted with its other changes.

### Task 8: Real example data and sample_data

**Files:**
- Create: `scripts/make_example_data.py`, `examples/data/raster/*.tif`, `examples/data/SOURCES.md`, `src/georest/sample_data.py`
- Modify: `scripts/make_test_cogs.py` (writes only test data under `tests/fixtures/cogs/`), `tests/cog/test_test_cogs.py` (points there)
- Test: `tests/test_sample_data.py`

**Interfaces:**
- Area: `[-105.20, 40.56, -105.06, 40.68]` (west of Fort Collins, Horsetooth Reservoir and the foothills), EPSG:5070 output.
- Clips (all through `georest.stac` except HRRR):
  - `landcover_{2017..2023}.tif`: `io-lulc-annual-v02` (Planetary Computer), 10 m, uint8, classes and the IO palette in the tags.
  - `ndvi_2024_{01..12}.tif`: Earth Search `sentinel-2-l2a`, least cloudy item per month (`query={"eo:cloud_cover": {"lt": 40}}`), `(nir - red) / (nir + red)` at 30 m, float32 rounded to 0.001, nodata -9999 where SCL is cloud, shadow or no data.
  - `true_color_2024_07.tif`: the July item's `visual` asset at 10 m.
  - `elevation.tif`: Earth Search `cop-dem-glo-30`, 30 m.
  - `wind_2021-12-30T{18..23}.tif`: HRRR u/v 10 m wind for the Marshall Fire, read with `geeViz.hrrr` helpers (`grib_url`, `parse_idx`, `find_field`, byte-range `_get`, `rotate_to_earth`, `to_output_grid`, as `_prepare_hour` does), bands `u`, `v`, EPSG:4326 at 0.01 degrees over `[-105.40, 39.88, -105.08, 40.06]`.
- `SOURCES.md`: per file, the dataset, catalog, item ids, license (IO: CC BY 4.0; Sentinel-2: Copernicus Sentinel data terms; Copernicus DEM: its license; HRRR: NOAA, public domain), and "fetched directly" for HRRR.
- `georest.sample_data.paths(dest=None) -> dict` (same shape as `make_test_cogs` returns: `landcover`, `ndvi`, `true_color`, `elevation`, `wind`): the repository's `examples/data/raster` when georest is a development copy (`view_assets()` logic), else files downloaded once from `https://raw.githubusercontent.com/redcastle-resources/georest/v{__version__}/examples/data/...` into `dest` (default `georest_example_data/`), falling back to `main` when the tag has no such file, with a printed note.

- [ ] **Step 1: Write the failing tests**: committed files validate as COGs; total under 10 MB; `SOURCES.md` lists every file; land cover classes read back with the IO palette; `paths()` in a development copy returns repository paths; `paths()` with a fake installed copy downloads from the tag URL and falls back to `main` on 404 (a local HTTP server stands in).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Write the script and `sample_data.py`; run the script once (network) to make the clips.** Check by eye: open each clip on a map in the browser.
- [ ] **Step 4: Run** `pytest tests/test_sample_data.py tests/cog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `docs(examples): real example clips (land cover, NDVI, true color, elevation, HRRR wind)`.

### Task 9: cloud_native_examples.ipynb

**Files:**
- Create: `examples/cloud_native_examples.ipynb` (replaces `examples/cog_examples.ipynb`, removed with `git rm`)
- Modify: `tests/test_cog_examples.py` -> `tests/test_cloud_native_examples.py`, `README.md`, `docs/api.md` (stac section), `CHANGELOG.md` (uncommitted)

**Interfaces:**
- Sections (headings not numbered): Finding data (live cells: `search_collections("land cover")`, `search_items` for Sentinel-2 over the area in July 2024, mapping a found item and a time lapse of found items, a Portolan catalog's collections and what they open as); The example data (`sample_data.paths()`); COG layers, legends from class metadata, true color, time lapses with Query and Chart area, Sankey, elevation, wind; Numbers without a map with checks; A file that is not a COG (the plain file comes from `make_test_cogs`); Remote COGs (live); Save a map as a page.
- Checks in analysis cells assert on the real clips (land cover areas add to the same total every year; Built area grows from 2017 to 2023 or the cell says what changed; June or another month has fewer valid NDVI pixels when its scene was cloudier, read from `SOURCES.md`'s cloud cover).
- Live cells tagged "live"; the test runs the rest offline.

- [ ] **Step 1: Write the failing test** (`test_the_cloud_native_examples_notebook_runs`, as the COG one, plus the links and numbering checks).
- [ ] **Step 2: Run.** Expected: FAIL (no notebook).
- [ ] **Step 3: Build the notebook; remove `cog_examples.ipynb`.**
- [ ] **Step 4: Run** the notebook test offline and with `STAC_LIVE=1 COG_LIVE=1`; then the full georest suite and JS tests. Expected: PASS.
- [ ] **Step 5: Commit** `docs(examples): cloud_native_examples notebook (discovery and COGs on real data)`.
