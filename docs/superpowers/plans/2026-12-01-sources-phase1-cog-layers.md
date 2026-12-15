# Sources phase 1: the source interface, the COG source and COG map layers

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Any Cloud Optimized GeoTIFF, local or remote, is a georest map layer (single, time lapse, wind) with legends, real-value Query and Chart area, through a source interface that phase 2's charts, pictures and reports will reuse.

**Architecture:** `georest.sources` defines the interface (`describe`, `render`, `read`, `sample_points`, `reduce`, and `Collection` with `transitions`). `georest.cog` implements it with rio-tiler and checks files with rio-cogeo. The local view server registers each COG layer under an unguessable id (with its viz) and serves tiles, points, stats and transitions from it; the viewer draws COG layers as tile layers and sends Query and Chart area to the server, falling back to its color methods when the server is out of reach.

**Tech Stack:** Python 3.10+, numpy, pandas, rasterio, rio-tiler, rio-cogeo; geoView vanilla ES modules with `node --test`; geeViz's Playwright tests in `tests/delta`.

**Spec:** `docs/superpowers/specs/2026-12-01-sources-roadmap-design.md` (phase 1, source interface, decisions) and `docs/superpowers/specs/2026-11-30-cog-layers-design.md` (all sections except "HRRR and WindNinja in georest", which is phase 3).

## Global Constraints

- Optional extra `georest[cog]`: `rasterio>=1.3`, `rio-tiler>=7.0`, `rio-cogeo>=5.0`, `numpy>=1.24`. Core install stays pandas-only; `georest.sources` imports only numpy and pandas; `georest.esri` stays stdlib-only (`tests/test_packaging.py` holds both).
- Commands: Python tests with the workspace venv from `C:\RCR\georest`: `C:\RCR\geeVizBuilder\venv\Scripts\python.exe -m pytest <paths> -q`. JS: `node --test tests/view/js/*.test.mjs` from `C:\RCR\georest`. geeViz from `C:\RCR\geeVizBuilder`: `venv\Scripts\python.exe -m pytest geeViz/tests/ -q`.
- Installing `rio-tiler` and `rio-cogeo` into `C:\RCR\geeVizBuilder\venv` is a download from PyPI: ask the user before Task 1 (name both packages and their size).
- Work in place on georest `main` and geeViz `master` (the user's practice); commit per task with explicit paths, never `git add -A` / `git add .`; do not push or publish.
- US English; no em dashes; no decorative emoji; never number sections in docs or notebooks; never truncate outputs (no `[:N]` caps on results); tests that guard fixes are mutation-checked.
- Every COG georest writes is a valid COG (`rio_cogeo.cog_validate` passes).
- No answer from colors when the data can be read; any result read from colors says so.
- Existing tile, ArcGIS, GeoJSON and Earth Engine layers behave exactly as before; the existing Python and JS suites stay green.
- Copy rule for errors and warnings: name the file, say what is wrong, give the fix.

## Test matrix: every source kind, on the map and off it

The user asked that tests cover map and non-map analysis for every way a
source can be reached. So the tests are written once and run per source
kind:

- `tests/sources/contract.py` holds `SourceContract`, the tests every
  `Source` must pass (describe, render, read, sample_points, reduce,
  Collection sample/reduce/transitions), driven by a `make_source` fixture.
  `tests/view/route_contract.py` holds `RouteContract`, the same questions
  asked through the map server (tile, point, stats, transitions) for a
  registered source.
- Phase 1 runs both for the fake source (Task 1) and for COGs reached each
  way (Tasks 4 and 6), offline, all through one local HTTP file server:
  - local path;
  - `https://` (local server with Range support);
  - `/vsicurl/` URL;
  - `s3://` (GDAL pointed at the local server: `AWS_S3_ENDPOINT`,
    `AWS_HTTPS=NO`, `AWS_VIRTUAL_HOSTING=FALSE`, `AWS_NO_SIGN_REQUEST=YES`,
    passed per source through `gdal_env`);
  - `gs://` (`CPL_GS_ENDPOINT` at the local server,
    `GS_NO_SIGN_REQUEST=YES`).
  The COG checks (valid, small non-COG warning, large non-COG refusal,
  unknown size) run for every remote kind, not only https.
- Tests and examples share their data and, where possible, their code
  (the user's request): the test COGs from Task 10's script are the
  fixtures the offline tests use (generated into the test's temp folder by
  the same `make_test_cogs` function until Task 10 commits them), and
  `cog_examples.ipynb` is itself a test. `tests/test_cog_examples.py`
  executes it with nbclient; the offline cells run in every suite run and
  the remote cells only with `-m live`. The notebook's analysis cells end in
  short checks a reader can also read as documentation (a class total that
  must equal the drawn area, a transition count that must match the
  Sankey's), so a broken example fails the suite. Every new public
  function's docstring example runs in `tests/cog/test_docstring_examples.py`
  (extracted from the source, as `tests/test_live_examples.py` does for
  edw).
- Live tests (`@pytest.mark.live`, `tests/cog/test_live_remote.py`) repeat
  the analysis and route checks against real public objects: one HTTPS COG,
  one `s3://` COG with no signing (the Copernicus DEM bucket), one `gs://`
  COG. Each object is verified to exist and answer range requests before it
  is written into the test.
- ArcGIS sources (ImageServer, MapServer by endpoint, FeatureServer) and
  vector sources are phase 4. They will join the same two contracts, so
  phase 4 inherits the whole matrix rather than writing new tests per kind.

## Review Focus

1. A tile request outside a COG's extent, or across the antimeridian, gets a transparent 256 px PNG (200), never a 500, so the viewer's tile retry loop does not hammer the server. (Task 6)
2. Nodata and masked pixels are transparent in tiles, excluded from statistics, and a point on nodata returns `null`, not the nodata number. (Tasks 3, 4)
3. A COG in a geographic CRS (EPSG:4326) reports areas from each row's true ground area (within 1% of the projected answer), not degrees squared. (Task 4)
4. A local `.tif` path with a typo gets "no file at <path>", not "looks like an Earth Engine asset id", in georest; in geeViz a non-existent path that matches the asset pattern behaves as today. (Task 7, Task 11)
5. Time lapse frames on different grids: point series still read each frame at the point, and transitions read every frame on the first frame's grid. (Task 4)

---

### Task 1: The source interface and geometry input

**Files:**
- Create: `src/georest/sources/__init__.py`, `src/georest/sources/_base.py`, `src/georest/sources/_geom.py`, `tests/sources/contract.py` (`SourceContract`, run here on `FakeSource`)
- Modify: `pyproject.toml` (add the `cog` extra), `tests/test_packaging.py` (sources imports only numpy, pandas, stdlib)
- Test: `tests/sources/__init__.py`, `tests/sources/test_base.py`, `tests/sources/test_geom.py`

**Interfaces:**
- Produces:
  - `SourceInfo` (frozen dataclass): `bands: tuple[str, ...]`, `dtype: str`, `nodata: float | None`, `classes: dict[str, dict[int, tuple[str, str]]]` (band -> value -> (name, "#rrggbb")), `bounds_4326: tuple[float, float, float, float]`, `crs: str`, `resolution: float` (CRS units), `kind: str` ("raster" | "vector").
  - `Window` (dataclass): `data: numpy.ma.MaskedArray` (bands, rows, cols; masked = nodata or outside the shape), `transform`, `crs: str`, `pixel_area_m2: numpy.ndarray` (rows, 1) or (rows, cols), `scale_m: float`.
  - `class Source(abc.ABC)`: `describe() -> SourceInfo`; `render(bounds, crs, width, height, viz, *, geometry=None, clip=False, outline=None, scale=None, transform=None) -> numpy.ndarray` (uint8, shape (4, height, width)); `read(geometry, *, crs=None, bounds=None, shape=None, scale=None) -> Window`; `sample_points(lon, lat) -> pandas.DataFrame` (column `point` then one column per band; `NaN` on nodata); `reduce(geometry, stat="mean", *, scale=None, label=None, **options) -> pandas.DataFrame`.
  - `STATS = ("histogram", "mean", "median", "min", "max", "sum", "stdDev", "count")`.
  - `reduce` frames: histogram columns `[label?, band, value, name, pixels, area_m2, percent, scale_m]`; other stats `[label?, band, <stat>, count, scale_m]`. `label` is present only when the input had features with labels.
  - `Source.reduce`'s default implementation: `read` then numpy statistics weighted by `pixel_area_m2` for histogram area; subclasses override only to do it faster.
  - `check_options(options: dict, known: set[str], source_name: str) -> None`: raises `TypeError("<source_name> does not understand <opt>; it takes <known>")`.
  - `class Collection`: `Collection(items)` where items is a `dict[label, Source]` or a sequence of `(label, Source)`; `labels: list[str]`; `__len__`, `__iter__` over `(label, Source)`; `describe()` (first item's info); `sample_points(lon, lat) -> DataFrame` (adds `label` first column, one row per item and point); `reduce(geometry, stat, **kw) -> DataFrame` (adds `label`); `render_frames(bounds, crs, width, height, viz, **kw) -> list[numpy.ndarray]`; `transitions(geometry, pairs=None, *, scale=None, **options) -> DataFrame` columns `[from_label, to_label, from_value, to_value, pixels, area_m2, scale_m]`; `pairs` defaults to consecutive items; `max_workers: int = 8` (threaded, results in item order).
  - `Collection.transitions` default: `read` the first item of each pair, then `read` the second with `crs`, `bounds` and `shape` of the first (same grid), count value pairs where both are unmasked.
  - `geometry_of(obj) -> dict` (a GeoJSON geometry from a geometry dict, Feature, FeatureCollection (unioned as a GeometryCollection of its geometries), `__geo_interface__`, or a `[w, s, e, n]` box); `features_of(obj, label=None) -> list[tuple[str | None, dict]]` (one entry per feature, label from the named property).

- [ ] **Step 1: Write the failing tests** with an in-memory fake source defined in `tests/sources/test_base.py` (`FakeSource(values: numpy 2-D array, label)` whose `read` returns a fixed `Window` with `pixel_area_m2` all 900).

```python
def test_histogram_counts_and_areas():
    df = FakeSource(np.array([[1, 1], [2, 0]]), nodata=0).reduce(BOX, "histogram")
    assert df[["value", "pixels", "area_m2"]].values.tolist() == [[1, 2, 1800], [2, 1, 900]]
    assert df["percent"].tolist() == pytest.approx([66.667, 33.333], abs=1e-3)

def test_mean_ignores_masked_pixels(): ...          # [[2, 4], [nodata, 6]] -> mean 4, count 3
def test_unknown_stat_names_the_stats(): ...        # ValueError listing STATS
def test_collection_keeps_item_order_with_threads(): ...  # 20 items with random sleeps -> labels in order
def test_collection_sample_points_has_label_column(): ...
def test_transitions_count_pairs_on_the_first_grid(): ...  # 2010 [[1,1],[2,2]] -> 2020 [[1,2],[2,2]] -> (1,1):1,(1,2):1,(2,2):2
def test_transitions_default_pairs_are_consecutive(): ...  # 3 items -> pairs (a,b),(b,c)
def test_unknown_option_is_refused(): ...           # check_options({"tile_scale": 4}, set(), "COG") -> TypeError naming tile_scale
```

`tests/sources/test_geom.py`: `geometry_of` on each input kind including a `[w, s, e, n]` list and an object with `__geo_interface__`; `features_of(fc, label="NAME")` returns names in order; a non-geometry raises `TypeError` naming what it accepts.

- [ ] **Step 2: Run** `pytest tests/sources -q`. Expected: FAIL (ModuleNotFoundError georest.sources).
- [ ] **Step 3: Implement** `_base.py` and `_geom.py` to the Interfaces above; add the `cog` extra to `pyproject.toml`; extend `tests/test_packaging.py` so importing `georest.sources` pulls in no rasterio.
- [ ] **Step 4: Run** `pytest tests/sources tests/test_packaging.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sources): the source interface, Collection and geometry input`.

### Task 2: Viz to pixels

**Files:**
- Create: `src/georest/sources/_viz.py`
- Test: `tests/sources/test_viz.py`

**Interfaces:**
- Consumes: `SourceInfo` (Task 1).
- Produces:
  - `RenderPlan` (dataclass): `mode` ("palette" | "classes" | "rgb" | "wind"), `bands: list[str]`, `mins: list[float]`, `maxs: list[float]`, `gamma: list[float]`, `palette: list[tuple[int,int,int]]`, `class_colors: dict[int, tuple[int,int,int]]`.
  - `plan_for(viz: dict | None, info: SourceInfo) -> RenderPlan`:
    - `bands` default: `["u", "v"]` when `viz.get("windParticles")`, else the first band (or the first three when `len(viz["bands"]) == 3`).
    - `classes`: `classLegendDict` with `cogClassValues` ({name: value}), or `autoViz=True` (or no `min`/`max`/`palette` given) with `info.classes[band]` present.
    - `palette`: one band with `min`/`max` (default min 0, max 1 when absent and no classes: refuse with `ValueError` naming `min`/`max`), palette default `["000000", "ffffff"]`; palette accepts a list or a comma string, with or without `#`.
    - `rgb`: three bands; `min`/`max`/`gamma` a number or a list of three.
    - `wind`: two bands, fixed `WIND_TILE_MIN_MS = -40.0`, `WIND_TILE_MAX_MS = 40.0` (the values geeViz's `weather.windTiles` uses).
  - `colorize(data: numpy.ma.MaskedArray, plan: RenderPlan) -> numpy.ndarray` uint8 (4, rows, cols); masked -> alpha 0; classes not in `class_colors` -> alpha 0; palette ramps linearly between palette stops (as Earth Engine's `visualize`); wind: red = u, green = v, blue = 0, each `round((x - min) / (max - min) * 255)` clipped.
  - `legend_viz(plan, info) -> dict`: the viz the document carries for the legend (`classLegendDict` {name: "rrggbb"} and `cogClassValues` {name: value} for classes; `palette`, `min`, `max` for palette).

- [ ] **Step 1: Write the failing tests**:

```python
def test_palette_ramp_endpoints_and_middle():
    rgba = colorize(ma([[0.0, 0.5, 1.0]]), plan_for({"min": 0, "max": 1, "palette": "000000,ff0000"}, INFO1))
    assert rgba[:3, 0, :].T.tolist() == [[0, 0, 0], [128, 0, 0], [255, 0, 0]]

def test_masked_pixels_are_transparent(): ...
def test_classes_from_file_metadata_with_autoviz(): ...   # INFO with classes {1: ("Forest", "#228b22")}
def test_value_outside_the_classes_is_transparent(): ...
def test_rgb_min_max_per_band_and_gamma(): ...
def test_wind_encoding_matches_geeviz(): ...  # u=-40 -> 0, u=0 -> 128, u=40 -> 255; v likewise on green
def test_missing_min_max_for_a_continuous_band_says_what_to_add(): ...
def test_palette_accepts_hash_and_comma_string(): ...
```

- [ ] **Step 2: Run** `pytest tests/sources/test_viz.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `_viz.py` (numpy only).
- [ ] **Step 4: Run** `pytest tests/sources -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(sources): viz to pixels (palette, classes, RGB, wind)`.

### Task 3: Writing and checking COGs

**Files:**
- Create: `src/georest/cog/__init__.py`, `src/georest/cog/_write.py`, `src/georest/cog/_check.py`
- Test: `tests/cog/__init__.py`, `tests/cog/conftest.py` (a fixture `http_files(tmp_path)` serving a folder over a local `http.server` thread with `Content-Length` and Range support; a flag to drop `Content-Length`), `tests/cog/test_write.py`, `tests/cog/test_check.py`

**Interfaces:**
- Produces:
  - `write_cog(array, path, transform, crs, band_names=None, nodata=None, classes=None) -> str`: DEFLATE, 512 px internal tiles, overviews, band descriptions = `band_names`; `classes` is `{band: {value: (name, "#hex")}}` written as tags `<band>_class_values`, `<band>_class_names`, `<band>_class_palette` (JSON lists; palette without `#`, as Earth Engine images carry them). Returns `path`.
  - `read_classes(dataset) -> dict` (the inverse, used by `describe`).
  - `to_cog(src, dst, **profile) -> str`: any GDAL-readable raster (local or remote) to a COG with `rio_cogeo.cog_translate`, keeping tags and band descriptions.
  - `REMOTE_NON_COG_MAX_BYTES = 50 * 1024 * 1024`.
  - `cache_dir() -> pathlib.Path`: `GEOREST_CACHE` env var, else `platformdirs`-free `~/.cache/georest/cog` (created on use).
  - `checked_path(src: str, gdal_env: dict | None = None) -> str`: the path to read. Rules, verbatim from the spec:
    - no CRS: `ValueError("<src> has no coordinate system, so it cannot be placed on a map. ...")`;
    - valid COG: `src`;
    - local non-COG: converted once to `cache_dir()/<sha1 of abspath, size, mtime>.tif`, printing `Converted <src> to a COG at <copy> (it was not one).`; returns the copy;
    - remote non-COG `<=` limit: `UserWarning` naming the file, that it is not a COG so each view reads more of it, and the fix `georest.cog.to_cog(src, dst)`; returns `src`;
    - remote non-COG over the limit, or size unknown: `ValueError` naming the file, its size (or "unknown size"), the limit, and the fix.
  - The COG check tests run for https, `s3://` and `gs://` (the local file server behind GDAL's endpoint settings), not only https.
  - Remote = `http(s)://`, `s3://`, `gs://`, `/vsicurl/`, `/vsis3/`, `/vsigs/`; `s3://` and `gs://` map to `/vsis3/` and `/vsigs/` for GDAL. Size of remote files: HTTP `HEAD` `Content-Length` for http(s); `rasterio`'s `/vsi` stat for s3/gs.

- [ ] **Step 1: Write the failing tests**:

```python
def test_write_cog_is_a_valid_cog_with_class_tags(tmp_path):
    p = write_cog(LANDCOVER, tmp_path / "lc.tif", TRANSFORM, "EPSG:5070", band_names=["landcover"],
                  nodata=0, classes={"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}})
    assert cog_validate(p)[0]
    with rasterio.open(p) as ds:
        assert ds.descriptions == ("landcover",)
        assert read_classes(ds) == {"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}}

def test_local_plain_tiff_converts_once_and_reuses_the_copy(plain_tif, capsys): ...
def test_editing_the_local_file_converts_again(plain_tif): ...
def test_small_remote_non_cog_warns_and_serves(http_files): ...      # limit monkeypatched to 1 MB
def test_large_remote_non_cog_is_refused_with_the_fix(http_files): ...  # message contains "to_cog"
def test_remote_size_unknown_is_treated_as_over_the_limit(http_files): ...
def test_remote_cog_is_served_without_warning(http_files, recwarn): ...
def test_no_crs_is_refused_naming_the_file(tmp_path): ...
def test_to_cog_output_validates(tmp_path, plain_tif): ...
```

- [ ] **Step 2: Run** `pytest tests/cog -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `_write.py`, `_check.py`; `georest.cog.__init__` imports lazily so `import georest.cog` without the extra raises `ImportError("COG support needs the cog extra: pip install georest[cog]")`.
- [ ] **Step 4: Run** `pytest tests/cog -q`. Expected: PASS. Mutation check: make `checked_path` skip the size check; `test_large_remote_non_cog_is_refused_with_the_fix` must fail; restore.
- [ ] **Step 5: Commit** `feat(cog): write_cog, to_cog and the COG checks`.

### Task 4: COGSource

**Files:**
- Create: `src/georest/cog/_source.py`
- Modify: `src/georest/cog/__init__.py` (export `COGSource`, `open_cog`, `point_values`, `zonal_stats`)
- Test: `tests/cog/test_source.py`, `tests/cog/test_contract_schemes.py` (`SourceContract` for local, https, `/vsicurl/`, `s3://`, `gs://`), `tests/cog/test_live_remote.py` (live)

**Interfaces:**
- Consumes: Task 1 interface, Task 2 `plan_for`/`colorize`, Task 3 `checked_path`, `read_classes`.
- Produces:
  - `COGSource(src, gdal_env=None)`: runs `checked_path` once at construction; `self.path` (what is read), `self.src` (what was given). Opens a rio-tiler `Reader` per call (thread safe under the threading server), inside `rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", **gdal_env)`.
  - `describe()`: from the dataset; `classes` from `read_classes`; `bands` from descriptions or `b1..bn`.
  - `tile(z, x, y, plan) -> bytes`: a 256 px PNG; outside the extent: `TRANSPARENT_PNG` (a module constant, 256 x 256 fully transparent).
  - `render(...)`: rio-tiler `part` in the requested CRS and size, then `colorize`; `clip=True` with `geometry` masks outside it; `outline` draws the geometry's boundary in that color (1 px).
  - `read(...)`: rio-tiler `feature` (or `part` for a box) in the file's CRS at native resolution, unless the pixel count would exceed `MAX_READ_PIXELS = 4_000_000`, in which case the scale coarsens (by an overview when one matches) until it fits; `scale_m` reports what was used. `pixel_area_m2`: from the transform for projected CRSs; for geographic CRSs, per row from the row's latitude on the WGS84 ellipsoid.
  - `sample_points(lon, lat)`: rio-tiler `point`, nodata -> `NaN`; points outside the extent -> `NaN` row.
  - `open_cog(src_or_list_or_dict, gdal_env=None) -> COGSource | Collection` (a dict keeps its labels; a list gets labels from file names without extension).
  - `point_values(cogs, lon, lat) -> DataFrame` and `zonal_stats(cogs, geometry, thematic=None, stat=None, label=None) -> DataFrame`: `open_cog` then `sample_points` / `reduce`; `thematic=None` decides from `describe().classes` (histogram when the band has classes, else mean).

- [ ] **Step 1: Write the failing tests** on COGs written in fixtures with `write_cog` (a 5070 thematic pair 2019/2020 on the same grid, a 2020 copy on a grid shifted by half a pixel and in EPSG:4326, a float NDVI with nodata, a u/v pair):

```python
def test_tile_inside_is_png_and_outside_is_transparent(lc2019): ...
def test_antimeridian_tile_is_transparent_not_an_error(lc2019): ...      # Review Focus 1
def test_point_on_nodata_is_nan(ndvi): ...                               # Review Focus 2
def test_histogram_areas_from_native_pixels(lc2019): ...                 # 30 m pixels -> 900 m2 each
def test_geographic_cog_areas_match_projected_within_one_percent(lc2019, lc2019_4326): ...  # Review Focus 3
def test_large_area_coarsens_and_reports_the_scale(big_cog): ...         # MAX_READ_PIXELS monkeypatched to 10_000
def test_classes_come_from_the_file(lc2019): ...
def test_transitions_across_grids_use_the_first_grid(lc2019, lc2020_shifted): ...  # Review Focus 5
def test_point_series_reads_each_frame_on_its_own_grid(lc2019, lc2020_shifted): ...  # Review Focus 5
def test_render_clip_masks_outside_the_geometry(ndvi): ...
def test_zonal_stats_picks_histogram_for_classed_bands(lc2019): ...
def test_reduce_per_feature_has_label_column(lc2019): ...
```

- [ ] **Step 2: Run** `pytest tests/cog/test_source.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `_source.py`.
- [ ] **Step 4: Run** `pytest tests/sources tests/cog -q`. Expected: PASS. Mutation check: compute geographic pixel area as constant degrees-based area; Review Focus 3's test must fail; restore.
- [ ] **Step 5: Commit** `feat(cog): COGSource (tiles, render, read, points, statistics, transitions)`.

### Task 5: Wind viz shared from georest

**Files:**
- Create: `src/georest/view/_wind.py` (moved from geeViz `weather.py`: `_wind_vizzes` and the Earth Engine-free part of `_merged_viz`, plus `_speed_units`, `_clamp01`, `DEFAULT_MAX_SPEED`, `WIND_TILE_MIN_MS`, `WIND_TILE_MAX_MS`, `SPEED_FACTORS` from m/s)
- Test: `tests/view/test_wind.py`

**Interfaces:**
- Produces: `wind_vizzes(viz) -> tuple[dict, dict]` (exactly geeViz's `_wind_vizzes` output), `merged_wind_viz(viz, speed_viz, particle_viz, date_format=None) -> dict` (geeViz's `_merged_viz` without `windQueryItem`, which the Earth Engine caller adds), `speed_direction(u, v, units) -> tuple` (speed in `units`, direction the wind comes from, degrees 0..360).
- geeViz switches to these in Task 11; until then the code is copied, and Task 11 deletes geeViz's copy.

- [ ] **Step 1: Write the failing tests**: golden outputs for three viz inputs captured from geeViz's current `_wind_vizzes` and `_merged_viz` (run them once and paste the dicts into the test as literals), and `speed_direction` cases `(10, 0, "m/s") -> (10, 270)`, `(0, -10, "km/hr") -> (36, 0)`.
- [ ] **Step 2: Run** `pytest tests/view/test_wind.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** by moving the code verbatim (docstrings and comments kept), then removing only the Earth Engine lines.
- [ ] **Step 4: Run** `pytest tests/view -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(view): wind viz builders shared with geeViz`.

### Task 6: Server routes

**Files:**
- Modify: `src/georest/view/_server.py`
- Create: `src/georest/view/_cogroutes.py` (route bodies; `_server.py` only dispatches)
- Test: `tests/view/test_cog_routes.py`, `tests/view/route_contract.py` (`RouteContract`), `tests/view/test_cog_route_schemes.py` (`RouteContract` for every scheme)

**Interfaces:**
- Consumes: `COGSource`, `Collection`, `plan_for`, `legend_viz`, `speed_direction`, `TRANSPARENT_PNG`.
- Produces:
  - `ViewServer.register(source, viz, label=None, wind_units=None) -> str`: id `secrets.token_urlsafe(16)`; keeps `(source, plan_for(viz, source.describe()), label, wind_units)`. The registry is module-level (`REGISTRY`), so ids can be issued before the server starts.
  - `GET /cog/{id}/{z}/{x}/{y}.png` -> PNG (`Cache-Control: max-age=3600`).
  - `GET /cog/point?ids=a,b&lon=&lat=` -> `{"bands": [...], "rows": [{"id", "label", "values": {band: number | null}}]}`; for a wind id the row also has `speed`, `direction`, `units`.
  - `POST /cog/stats` body `{"ids": [...], "geometry": GeoJSON, "stat": "histogram" | "mean"}` -> `{"rows": [...reduce rows as dicts, with "id" and "label"], "scale_m": number}`.
  - `POST /cog/transitions` body `{"ids": [...], "geometry": GeoJSON}` -> `{"rows": [...], "scale_m": number}`.
  - All `/cog` responses: `Access-Control-Allow-Origin: *`; `OPTIONS /cog/...` answers the preflight (`Access-Control-Allow-Methods: GET, POST, OPTIONS`, `Access-Control-Allow-Headers: Content-Type`). Unknown id: `404` body `not found`. Bad input: `400` with the reason. A read error: `502` with `The file could not be read: <reason>`. `/proxy` is unchanged.

- [ ] **Step 1: Write the failing tests** against a started `ViewServer` on port 0, using `urllib`:

```python
def test_tile_route_serves_png_with_cors(srv, lc_id): ...
def test_unknown_id_is_404_with_no_detail(srv): ...
def test_preflight_allows_any_origin(srv): ...
def test_point_route_returns_values_for_several_ids_in_order(srv, frame_ids): ...
def test_point_on_nodata_is_null(srv, ndvi_id): ...
def test_wind_point_has_speed_and_direction_in_its_units(srv, wind_id): ...
def test_stats_route_histogram_rows(srv, lc_id): ...
def test_transitions_route_rows(srv, frame_ids): ...
def test_proxy_still_refuses_foreign_origins(srv): ...    # the existing rule, unchanged
def test_outside_extent_tile_is_200_transparent(srv, lc_id): ...  # Review Focus 1
```

- [ ] **Step 2: Run** `pytest tests/view/test_cog_routes.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/view -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(view): COG tile, point, stats and transitions routes`.

### Task 7: Map API and the document

**Files:**
- Modify: `src/georest/view/_inputs.py` (kind `"cog"`), `src/georest/view/_document.py` (layer types `"cog"`, `"cog.timelapse"`; document key `"cog"`), `src/georest/view/_map.py`
- Test: `tests/view/test_inputs.py`, `tests/view/test_document.py`, `tests/view/test_map.py` (new tests appended)

**Interfaces:**
- Consumes: Tasks 3 to 6.
- Produces:
  - `classify(obj)` returns `("cog", value)` for: an existing local file ending `.tif`/`.tiff`; an `http(s)` URL whose path ends `.tif`/`.tiff`; `s3://`, `gs://`, `/vsi...` strings; a `COGSource`. Checked before the asset pattern. A string ending `.tif`/`.tiff` that is not an existing file and not a URL: `ValueError("No file at <path>. ...")` in georest (Review Focus 4). A helper `cog_kind(obj) -> bool` is exported for geeViz.
  - Document: layer `{"type": "cog", "source": {"id", "bounds": [w, s, e, n], "maxZoom": int}}`, `{"type": "cog.timelapse", "source": {"frames": [{"label", "id"}], "bounds", "maxZoom"}}`; top-level `"cog": {"base": str | None}` (`None` until `view()` or after baking). `maxZoom` = the zoom whose 256 px tile pixel is finer than the file's resolution, plus one.
  - `cog_layer(doc, obj, viz, name, visible, opacity, *, timelapse=False, wind=False) -> dict`: the one function both georest's and geeViz's Map call; registers sources, writes `legend_viz` into the layer viz, and for wind writes `merged_wind_viz` plus `windSpeedRaster: True`.
  - `mapper.addLayer(cog, viz)`; `viz={"layerType": "cog"}` forces a URL to COG; `viz["gdal"]` (a dict) is passed to `COGSource(gdal_env=...)` for that source and never reaches the document.
  - The `addLayer` docstring and the view docs say: anyone who can reach the server's port and holds a map's ids can read those layers' tiles and values; the server binds 127.0.0.1.
  - `mapper.addTimeLapse(cogs, viz)`: a list, a `{label: cog}` dict, or a `Collection`.
  - `mapper.addWindLayer(cog, viz=None, name="Wind", visible=True)` and `addWindTimeLapse(cogs, viz=None, name="Wind", visible=True)`: COG input only in georest; anything else keeps the "needs Earth Engine" message.
  - `view()`: a map with COG layers is never framed inline from the CDN; it frames from the local server. In Colab (`google.colab` importable), `doc["cog"]["base"]` and the frame URL come from `google.colab.kernel.proxyPort(srv.port)`; elsewhere `srv.base`.

- [ ] **Step 1: Write the failing tests**: classify cases (existing tif, tif URL, `s3://`, `/vsicurl/`, missing local `.tif` -> "No file at", `projects/x/assets/y` still `asset`); `validate` accepts the new types and the `cog` key and rejects a `cog` layer with no `id`; `addLayer(path)` adds a `cog` layer whose viz has the file's `classLegendDict`; `addTimeLapse({"2019": a, "2020": b})` keeps labels; `addWindLayer(uv)` sets `windParticles` and `windTileMin == -40`; `view(open_browser=False, open_iframe=True)` in a faked notebook with a COG layer displays an IFrame to the server, not an `srcdoc`; with a fake `google.colab.kernel.proxyPort` the base is the proxied URL.
- [ ] **Step 2: Run** `pytest tests/view -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Docstrings on each new or changed Map method list the COG inputs, the viz keys, and the COG checks.
- [ ] **Step 4: Run** `pytest tests/view tests/test_packaging.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(view): COG layers, time lapses and wind in Map`.

### Task 8: The viewer

**Files:**
- Modify: `src/georest/view/static/js/document.js` (`cog`, `cog.timelapse`), `src/georest/view/static/js/plugins/tiles.js` (branch to COG Query and Chart area), `src/georest/view/static/js/engine/tilechart.js` (export the counts-to-results step it already has as `chartFromCounts`; behavior unchanged)
- Create: `src/georest/view/static/js/engine/cog.js`
- Test: `tests/view/js/cog.test.mjs`, `tests/view/js/document.test.mjs` (new cases)

**Interfaces:**
- Consumes: Task 6 routes; Task 7 document shapes.
- Produces:
  - `document.js`: `cog` -> `api.addLayer(urlFor, {...viz, layerType: "tileMapService", maxZoom, cog: {base, ids: [id], labels: [name]}})`; `cog.timelapse` -> `api.addTileTimeLapse(frames as {label, url}, {...viz, maxZoom, cog: {base, ids, labels}})`; `urlFor` is `${base}/cog/${id}/{z}/{x}/{y}.png`, or the baked source (Task 9) when present.
  - `engine/cog.js`: `cogQuery(target, layer, point, qctx, deps) -> Promise<cards>` (one value card for a single layer, the existing series card via `seriesResult` for a time lapse, speed and direction for wind); `cogChart(layer, area, cctx, deps) -> Promise<{results}>` (histogram -> class areas by `cogClassValues`; mean -> line; Sankey with `areaChartParams.sankey` from `/cog/transitions`), built with `chartFromCounts`.
  - `plugins/tiles.js`: when `viz.cog && viz.cog.base`, Query and Chart area use `engine/cog.js`; on a network failure, or when `base` is null, they use the color methods and the card carries the note `Read from tile colors: the data server is not reachable.`

- [ ] **Step 1: Write the failing tests** with a fake `fetch` (the pattern in `tests/view/js/esrifake.mjs`): point card values; nodata -> "No data"; time lapse series uses labels; wind card shows speed with units and direction; histogram -> class areas in legend order; Sankey rows from transitions; server unreachable -> color method called and the note present; `document.js` turns each new type into the expected `api` call.
- [ ] **Step 2: Run** `node --test tests/view/js/cog.test.mjs tests/view/js/document.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `node --test tests/view/js/*.test.mjs`. Expected: all pass (the tilechart suites unchanged guard the refactor).
- [ ] **Step 5: Commit** `feat(view): COG layers in the viewer (real-value Query and Chart area)`.

### Task 9: export_html with COG layers

**Files:**
- Modify: `src/georest/view/_map.py` (`export_html`), `src/georest/view/static/js/document.js` (baked sources)
- Create: `src/georest/view/_bake.py`
- Test: `tests/view/test_bake.py`, `tests/view/js/document.test.mjs` (baked cases)

**Interfaces:**
- Produces:
  - `export_html(filename=None, asset_base=None, title=None, inline=False, tile_budget=COG_TILE_BUDGET)`; `COG_TILE_BUDGET = 4000`; `INLINE_MAX_BYTES = 25 * 1024 * 1024`.
  - Baking: for each COG layer (and each frame), zooms from the extent zoom (the highest zoom at which the bounds fit in 4 tiles) upward while the running total of tiles over all COG layers stays within `tile_budget`; prints `Baked zooms <z0>-<z1> for <layer> (<n> tiles).`. Fully transparent tiles are skipped.
  - With a filename and `inline=False`: tiles written under `<stem>_tiles/<layer id>/<frame>/<z>/<x>/<y>.png`; the layer source gains `"baked": {"url": "<stem>_tiles/...{z}/{x}/{y}.png", "maxZoom": z1}`.
  - With `inline=True` or no filename: `"baked": {"tiles": {"z/x/y": "data:image/png;base64,..."}, "maxZoom": z1}`; over `INLINE_MAX_BYTES`: `ValueError` naming the size, the limit, and the fix (`export_html(filename)` or a smaller `tile_budget`).
  - The exported document has `"cog": {"base": None}`, so Query and Chart area use colors with the note.
  - `document.js`: a baked source uses its `url` (overzoomed past `maxZoom`, `engine/tileframes.js` `overzoom`) or its `tiles` dict (missing key -> no tile).

- [ ] **Step 1: Write the failing tests**: folder layout and count within budget; transparent tiles skipped; inline data URIs; inline over the limit refused with the fix; exported HTML has no `/cog/` URL; JS reads both baked forms.
- [ ] **Step 2: Run** `pytest tests/view/test_bake.py -q` and `node --test tests/view/js/document.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/view -q` and `node --test tests/view/js/*.test.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(view): export_html bakes COG tiles (folder or inline)`.

### Task 10: Test COGs and the example notebook

**Files:**
- Create: `scripts/make_test_cogs.py`, `examples/data/cogs/*.tif`, `examples/cog_examples.ipynb`
- Modify: `tests/test_example_notebook_links.py` (if it lists notebooks), `README.md` (one line in the examples list)
- Test: `tests/cog/test_test_cogs.py`

**Interfaces:**
- Consumes: `write_cog`, the Map API.
- Produces (seeded, `numpy.random.default_rng(2026)`, all 300 x 300, EPSG:5070, 30 m, centered near Fort Collins, Colorado, unless noted):
  - `landcover_2019.tif` .. `landcover_2023.tif`: one band `landcover`, classes 1 Forest `#1b7837`, 2 Grassland `#d9f0a3`, 3 Developed `#e31a1c`, 4 Water `#2c7fb8`, 5 Burned `#636363`, nodata 0; a fire scar appears in 2021 and regrows to Grassland by 2023; development grows each year.
  - `ndvi_2024_01.tif` .. `ndvi_2024_12.tif`: float32 band `ndvi` with a seasonal cycle, nodata `-9999`.
  - `rgb.tif`: three uint8 bands `red`, `green`, `blue`.
  - `wind_2024-01-01T00.tif` .. `T05.tif`: bands `u`, `v` m/s, EPSG:4326 at 0.01 degrees over the same area, a front turning from west to northwest.
  - `plain_landcover.tif`: a stripped, non-COG copy of `landcover_2019.tif`.
  - Total under 3 MB.
- Notebook sections (headings not numbered; Colab and GitHub links; installs `georest[cog]` when missing): single layer with a palette; legend from file metadata; RGB; time lapse; Query on a time lapse (series); Chart area thematic and continuous; Sankey; wind particles; `point_values` and `zonal_stats` tables; the local plain GeoTIFF conversion message; two verified public remote COGs (one HTTPS, one `s3://` with `AWS_NO_SIGN_REQUEST=YES`), each verified to exist and to answer range requests before it goes in; `export_html` of one map.

- [ ] **Step 1: Write the failing test** `test_test_cogs.py`: every committed COG validates; the class tags read back; the plain file is not a COG; total size under 3 MB; rerunning the script reproduces identical bytes for one file.
- [ ] **Step 2: Run** `pytest tests/cog/test_test_cogs.py -q`. Expected: FAIL.
- [ ] **Step 3: Write the script, generate the files, write the notebook.**
- [ ] **Step 4: Run** the test (PASS) and execute the notebook: `venv\Scripts\python.exe -m jupyter nbconvert --to notebook --execute examples/cog_examples.ipynb --output <scratch copy>`. Expected: no errors. Then open one map from the notebook's code in Chrome through the local server and check by eye: palette layer, legend, time lapse plays, Query series, Chart area thematic, Sankey, wind particles.
- [ ] **Step 5: Commit** `docs(examples): test COGs and cog_examples notebook`.

### Task 11: geeViz shows COGs

**Files (geeViz repo):**
- Modify: `geeViz/geeView.py` (`addLayer`, `addTimeLapse`, `addWindLayer`/`addWindTimeLapse` hand COGs to `georest.view._map.cog_layer`; the document and server paths carry `cog`), `geeViz/weather.py` (use `georest.view._wind.wind_vizzes` / `merged_wind_viz`; delete its own copies), `geeViz/release-notes.md`
- Modify (geeVizBuilder root): `setup.py` (`georest>=0.7,<0.8`)
- Test: `geeViz/tests/test_cog_layers.py`, `geeViz/tests/delta/test_cog_layer.py` (Playwright)

**Interfaces:**
- Consumes: `cog_kind`, `cog_layer`, `wind_vizzes`, `merged_wind_viz` from georest.
- Behavior: in geeViz, a string is a COG only when `cog_kind` says so, checked before the Earth Engine asset pattern; a non-existent path matching the asset pattern stays an asset id (Review Focus 4). The original skin raises `ValueError("COG layers need the geoView skin: Map.setSkin(\"geoview\").")`.

- [ ] **Step 1: Write the failing tests**: `addLayer("examples/.../landcover_2019.tif")` adds a `cog` layer next to an Earth Engine layer in the document; `"projects/x/assets/y.tif"` (not a file) still goes the Earth Engine way; weather's wind viz equals the golden dicts from Task 5; Playwright: a map with an Earth Engine layer and a COG layer draws both and Query on the COG returns a real value (needs the 8889 proxy).
- [ ] **Step 2: Run** `venv\Scripts\python.exe -m pytest geeViz/tests/test_cog_layers.py geeViz/tests/test_weather*.py -q` from `C:\RCR\geeVizBuilder`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full geeViz suite from the workspace root and the delta test. Expected: PASS (the transient ArcGIS external failure noted before may need one rerun).
- [ ] **Step 5: Commit** in geeViz (`feat: COG layers through georest`) and in geeVizBuilder (`setup.py: georest>=0.7,<0.8`), explicit paths only.

### Task 12: Release prep

**Files:**
- Modify: `src/georest/__init__.py` (`__version__ = "0.7.0"`), `CHANGELOG.md` (Unreleased -> `[0.7.0]` with Added: source interface, COG source and checks, COG map layers, export baking, test COGs and notebook; Changed: wind viz shared with geeViz), `docs/` pages that list Map inputs (add COG)

- [ ] **Step 1: Run** the full georest suite (`pytest tests -q`, `node --test tests/view/js/*.test.mjs`) and geeViz's. Expected: PASS.
- [ ] **Step 2: Commit** `release: 0.7.0 (COG layers)`. Do not tag, push or publish; report to the user that it is ready.
