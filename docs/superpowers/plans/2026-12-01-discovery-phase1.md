# Discovery phase 1, on georest.cloud: catalogs, opening what is found, real example data

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Revised 2026-12-01** after merging Lila Leatherman's `feat/cloud-stac` (merge `ebbad2e`): discovery builds on her `georest.cloud.stac` (DataFrames, `stac.catalogs/collections/search/assets/footprints/sign`, the registry in `cloud/catalogs.py`, the MCP tools). The first version's Tasks 1 to 3 (a separate `georest.stac` package) are superseded; its draft is in the scratchpad (`stac_draft/`) for the pieces ported below, and its recorded fixtures are in `tests/fixtures/stac/`.

**Goal:** Extend `georest.cloud.stac` to static and Portolan catalogs and to many catalogs at once, open what it finds as georest sources and map layers, and replace the made-up example scene with small real clips shown in `cloud_native_examples.ipynb`.

**Architecture:** Discovery stays Lila's: catalog-at-a-time functions returning DataFrames, standard library plus pandas. Static catalogs are walked behind the same functions. `georest.cloud.open` (lazy, needs the `cog` extra) turns a scene row and asset keys into a `COGSource` (with a renewing signer), a `StackSource` (several assets as bands) or, for a set of rows, a `Collection` of `MosaicSource`s per date. The Map accepts scene rows and scene DataFrames.

**Tech Stack:** standard library and pandas (discovery); numpy, rasterio, rio-tiler (opening); nbformat and nbclient (notebook test).

**Spec:** `docs/superpowers/specs/2026-12-01-discovery-and-formats-design.md` (phase 1 and its decisions; where it names `georest.stac` functions, Lila's names below replace them) and `docs/cloud-stac-plan.md` (her decisions: MCP tools return links only and never signed links; environment-only credentials; commit prefix `cloud:` for her package).

## Global Constraints

- `georest.cloud` stays standard library plus pandas (`CLOUD_EXTRA` in `tests/test_packaging.py`); opening lives in `georest/cloud/open.py`, which imports `georest.cog` and `georest.sources` inside functions only, so `CLOUD_EXTRA` holds.
- Lila's public functions keep their names, arguments and columns; additions are new keyword arguments, new columns or new functions.
- Her MCP tools stay links-only and never return signed links.
- Live tests behind `STAC_LIVE=1` (or `EDW_LIVE=1`); offline tests use `tests/fixtures/stac/` and her `tests/support.py` fakes.
- Example clips under 10 MB with `SOURCES.md`; conventions as before (US English, no em dashes, no numbered sections, no truncation, mutation-checked fixes, explicit `git add`, no push; CHANGELOG lines added to the uncommitted file).

## Review Focus

1. A catalog that does not answer in a cross-catalog search: the others still answer, it is in `attrs["failed"]` and warned (Task 1).
2. Static catalogs with relative links and a child pointing back up: hrefs resolve against their own document, each document fetched once, a page budget stops runaway walks (Task 1).
3. A Planetary Computer signature expiring while a map is open: the next read renews it (Task 2).
4. Scenes of one date from two tiles or orbits: one mosaic frame per date, labels unique, transitions pair the right frames (Task 3).
5. A scene DataFrame from `stac.search` passed straight to `Map.addTimeLapse`: frames in time order whatever `newest_first` was (Task 4).

---

### Task 1: Static and Portolan catalogs, STAC Index, many catalogs at once, what each file opens as

**Files:**
- Create: `src/georest/cloud/_static.py` (walk, from the draft `_walk.py`), `src/georest/cloud/_formats.py` (`opens_as`, from the draft `_assets.py`)
- Modify: `src/georest/cloud/catalogs.py` (a `portolan-nl` entry, static kind; `resolve` accepts static catalog URLs), `src/georest/cloud/stac.py`
- Test: `tests/test_cloud_static.py`, `tests/test_cloud_formats.py` (the draft's opens_as table), additions to `tests/test_stac.py`

**Interfaces:**
- Registry entries gain `kind` ("api" or "static"). `portolan-nl`: `https://data.source.coop/cholmes/portolan-nl/catalog.json`, static, assets "open". `resolve(url)` for an unknown http(s) URL fetches it: a STAC API root (conformance or a `search` link) is "api" as before; any other STAC Catalog or Collection document is "static" instead of the current `ValueError`.
- `collections(catalog, query)` on a static catalog walks it (`_static.walk(url, want="collections", page_budget=200)`, each document once, relative hrefs resolved against their document, a `UserWarning` at the budget); same columns.
- `search(catalog, collections, ...)` on a static catalog walks items under the named collections and filters on the client: `bbox`, `intersects` (bbox of the shape), `datetime`, `max_cloud_cover`, `query` (the same operators the APIs take: `eq, neq, lt, lte, gt, gte, in`); same columns and attrs.
- `assets(catalog, collection, item=None, ...)`: with `item=None`, the collection's own assets (Portolan keeps its GeoParquet and PMTiles there). New column `opens_as` (`"cog", "raster", "zarr", "geoparquet", "flatgeobuf", "pmtiles-vector", "pmtiles-raster", "copc", "vector"` or None).
- `catalogs(query=None, index=False)`: with `index=True` (or a `query`), STAC Index's public catalogs (`https://stacindex.org/api/catalogs`, cached for the process) follow the known ones; `query` matches every word in name, title or notes; new column `kind`.
- `find_collections(query, catalogs=None, max_items=500) -> DataFrame`: `collections()` on each catalog (default every known one) in threads, rows in catalog order; a catalog that fails is in `attrs["failed"]` (`[{"catalog", "error"}]`) and a `UserWarning`, the others are kept.

- [ ] **Step 1: Write the failing tests** (fixtures: `portolan_*.json`, `stacindex_catalogs.json`, `es_collections.json`, `pc_collection_io_lulc.json`): Portolan collections found by walking; collection-level assets with `opens_as` geoparquet and pmtiles-vector; relative links and a cycle visited once; the page budget warning; static item search filtered by bbox, datetime and cloud cover; `catalogs(index=True)` lists the known ones first; `find_collections` keeps answering when one catalog fails; the draft's `opens_as` table; `assets()` of the recorded Sentinel-2 item has `red` cog and `red-jp2` raster.
- [ ] **Step 2: Run** `pytest tests/test_cloud_static.py tests/test_cloud_formats.py tests/test_stac.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement**, porting from `scratchpad/stac_draft/src/_walk.py` and `_assets.py`.
- [ ] **Step 4: Run** the cloud and stac tests, `tests/test_packaging.py` and `tests/test_mcp_server.py`. Expected: PASS. Mutation: drop the visited set; the cycle test fails.
- [ ] **Step 5: Commit** `cloud: static and Portolan catalogs, STAC Index, find_collections, opens_as`.

### Task 2: Signing that keeps maps drawing; credentials

**Files:**
- Modify: `src/georest/cloud/stac.py` (token cache), `src/georest/cog/_source.py` (`COGSource(src, gdal_env=None, signer=None)`)
- Test: `tests/test_stac.py` (token cache), `tests/cog/test_signer.py`

**Interfaces:**
- `_token(collection) -> tuple[str, float]`: Planetary Computer's token and its expiry (`msft:expiry`, epoch seconds), cached until 300 s before expiry; `sign()` uses it (one token request per collection per hour instead of per call).
- `signer_for(catalog, collection, href) -> Callable[[], tuple[str, float | None]] | None` (None when the catalog's `assets` is "open").
- `COGSource(..., signer=None)`: the path comes from the signer; every read re-signs when the cached expiry is within 300 s; the COG check runs on the first signed path.
- `assets == "earthdata"`: opening passes `GDAL_HTTP_HEADERS = "Authorization: Bearer <EARTHDATA_TOKEN>"`; without the variable, `PermissionError` naming it. `"requester-pays"`: `PermissionError` saying the files are in a requester-pays bucket.

- [ ] **Step 1–5:** failing tests (token cached until near expiry; re-sign before a read after expiry with a fake clock; Earthdata and requester-pays messages), run (FAIL), implement, run `pytest tests/test_stac.py tests/cog -q` (PASS; mutation: margin 0 fails the re-sign test), commit `cloud: signing that renews itself; Earthdata and requester-pays messages`.

### Task 3: Opening scenes: one asset, several as bands, mosaics per date

**Files:**
- Create: `src/georest/cloud/open.py`, `src/georest/sources/_stack.py`, `src/georest/sources/_mosaic.py`
- Test: `tests/test_cloud_open.py`, `tests/sources/test_stack.py`, `tests/sources/test_mosaic.py`

**Interfaces:**
- `open_asset(scene, asset=None) -> Source`: `scene` a row of `stac.search` (Series or dict with `catalog`, `collection`, `id`) or of `stac.collections`/`find_collections` (collection-level assets); `asset` a key or a list; default the first `opens_as == "cog"` asset. A later-phase format raises `NotImplementedError` naming it and its phase. Exposed as `georest.cloud.open_asset` (lazy attribute).
- Classes from the collection's `item_assets` (`classification:classes` with `color_hint`, or `file:values` with `summary`) become `describe().classes` when the file has none; colors missing from the metadata come from a known palette, with `io-lulc-annual-v02` using Impact Observatory's (Water `#419bdf`, Trees `#397d49`, Flooded vegetation `#7a87c6`, Crops `#e49635`, Built area `#c4281b`, Bare ground `#a59b8f`, Snow/ice `#a8ebff`, Clouds `#616161`, Rangeland `#e3e2c3`); value 0 ("No Data") is nodata.
- `StackSource(sources: dict[str, Source])`: bands named by the keys, each read on the first's grid; bounds the intersection.
- `MosaicSource(sources: list[Source])`: first valid pixel in list order; union bounds; one grid for reads.
- `to_collection(scenes, asset=None, by="day") -> Collection`: rows grouped by date (`day`, `month`, `year` or exact `time`), each group sorted by `cloud_cover` ascending (missing last), a `MosaicSource` for groups of more than one; groups in time order regardless of the DataFrame's order.

- [ ] **Step 1–5:** failing tests (one asset; a list stacks red 10 m and nir 20 m on the red grid; STAC classes become the legend; later-phase format message; a mosaic fills gaps from the next source; three scenes on two dates make two frames with the two-scene date mosaicked; least cloudy wins; `newest_first=True` input still gives time order; SourceContract for StackSource and MosaicSource), run (FAIL), implement, run `pytest tests/test_cloud_open.py tests/sources tests/cog -q` (PASS), commit `cloud: open_asset, StackSource, MosaicSource, to_collection`.

### Task 4: Scenes on the map (georest and geeViz)

**Files:**
- Modify: `src/georest/view/_inputs.py` (kind "stac"), `src/georest/view/_map.py` (`addLayer`, `addTimeLapse`, `bounds_of`), `C:\RCR\geeVizBuilder\geeViz\geeView.py`
- Test: `tests/view/test_stac_map.py`, geeViz `tests/test_cog_layers.py`

**Interfaces:**
- `classify` returns `("stac", obj)` for a pandas Series or dict with `catalog`, `collection` and `id` (a scene or collection row), a DataFrame with those columns (scenes), and a STAC Item or Collection dict (`type` Feature with `assets`, or Collection with `extent`); checked before the portal-result rule.
- `Map.addLayer(row, {"asset": ..., ...})` -> `open_asset` then `cog_layer`; `Map.addTimeLapse(scenes_df, {"asset": ..., "by": "day", ...})` -> `to_collection` then `cog_layer(timelapse=True)`; `bounds_of` reads a row's `bbox` or a DataFrame's union.
- geeViz's `addLayer` and `addTimeLapse` route "stac" through `_add_cog` the same way.

- [ ] **Step 1–5:** failing tests (a scene row draws as a `cog` layer with STAC classes in its legend; a scenes DataFrame is a `cog.timelapse` labeled by date with mosaics; a portal result still classifies "esri"; centerObject on scenes; geeViz adds a scene row beside an Earth Engine layer), run (FAIL), implement, run `pytest tests/view tests/test_cloud_open.py -q` and geeViz's `test_cog_layers.py test_addlayer_inputs.py` (PASS), commit in georest `cloud: scenes on the map`.

### Task 5: Real example data and sample_data

As the first version's Task 8, with discovery through Lila's API: `stac.search("planetary-computer", "io-lulc-annual-v02", bbox=...)`, `stac.search("earth-search", "sentinel-2-l2a", ..., max_cloud_cover=40)`, `stac.search("earth-search", "cop-dem-glo-30", ...)`, and `open_asset` to read the clips; HRRR wind from geeViz.hrrr's helpers; area `[-105.20, 40.56, -105.06, 40.68]`; `examples/data/raster/`, `SOURCES.md`, `georest.sample_data.paths(dest=None)` (repository files in a development copy, else downloaded once from the release tag with `main` as fallback); total under 10 MB. Commit `docs(examples): real example clips`.

### Task 6: cloud_native_examples.ipynb, and the docs

- `examples/cloud_native_examples.ipynb` replaces `cog_examples.ipynb`: Finding data (live: `stac.catalogs(index=True)`, `find_collections("land cover")`, `stac.search` over the area, `Map.addLayer(scenes.iloc[0], {"asset": "visual"})`, a time lapse of found scenes, a Portolan catalog's collections and `assets(...)` with `opens_as`); then COG sections on `sample_data.paths()` as before, with checks; Remote COGs (live); Save a map as a page.
- `tests/test_cloud_native_examples.py` runs it offline (live cells tagged) and with `STAC_LIVE=1`.
- Docs: `README.md` and `docs/api.md`'s `georest.cloud` text says discovery returns links and `georest.cloud.open_asset` (with the `cog` extra) opens them (her "never reads pixels" was true when written); the MCP tools stay links-only. CHANGELOG lines added (uncommitted file).
- Commit `docs(examples): cloud_native_examples notebook (discovery and COGs on real data)`.
