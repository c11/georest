# georest - API reference

Python clients for geospatial REST APIs, one provider subpackage per API family:
`georest.esri` (ArcGIS Image/Map/Feature Services, Portal search),
`georest.usgs` (the USGS Water Data OGC API), `georest.usfs` (Forest Service
FIA estimates, LCMS summaries and the Enterprise Data Warehouse), `georest.fema`, `georest.noaa`,
and `georest.cloud` (STAC catalogs of satellite imagery and gridded data). The full generated reference is at
[georest.io](https://georest.io).

Contribution guidelines live in [CONTRIBUTING.md](../CONTRIBUTING.md); installation and
a quick start are in the [README](../README.md).

- [georest.esri](#georestesri) - `services`, `portal`, `auth`, `_http`
- [georest.usgs](#georestusgs) - `waterdata`, `_ogc`, `_http`
- [georest.usfs](#georestusfs) - `fia`, `vocab`, `lcms`, `lcms_ee`, `align`, `edw`
- [georest.fema](#georestfema) - `nfhl`, `openfema`
- [georest.noaa](#georestnoaa) - `nws`, `nwps`, `coops`, `nhc`
- [georest.cloud](#georestcloud) - `stac`, `catalogs`, `_http`, `_frames`
- [Using georest from an MCP server](#using-georest-from-an-mcp-server)
- [Tests](#tests)

## georest.esri

The generic ArcGIS clients live under `georest.esri`:

```python
from georest.esri import portal, services
from georest import services                 # equivalent top-level re-export
```

Agency clients built on them live with their agency: `georest.usfs.edw`,
`georest.fema.nfhl`, `georest.nifc.perimeters`.

### `services.py` - generic ArcGIS service queries

Tile URLs, feature queries, and Image Service raster operations (export, statistics, pixel identify/sampling, boundary, supported-operations discovery) for any Image/Map/Feature Service.

- `getImageServiceTileUrl(url_or_result, token=None)` - build the `{z}/{y}/{x}` tile URL template for an Image Service or cached Map Service. Pure string construction, so it cannot tell whether the service is actually tiled: an **uncached** service yields a well-formed template whose tiles all answer 404. Check for `tileInfo` in the service's `?f=json` first; render uncached Image Services with `exportImage` instead.
- `queryFeatureServiceCount(url_or_result, where="1=1", geometry=None, ..., timeout=None)` - return the count of features matching a where clause and/or spatial filter.
- `queryFeatureService(url_or_result, where="1=1", geometry=None, max_features=1000, ..., timeout=None, in_sr=None, max_allowable_offset=None, if_more="raise")` - fetch features as GeoJSON. `if_more` says what happens when more than `max_features` match: `"raise"` (the default) runs a pre-flight count and refuses, to avoid huge payloads; `"truncate"` makes one request and keeps what the server returns, working around servers that answer a complex area with zero features by fetching the ids first; `"page"` fetches a page of the layer's own `maxRecordCount` at a time until `max_features` are in hand. `max_allowable_offset` simplifies geometry on the server. Falls back to `f=json` + client-side GeoJSON conversion for services that reject `f=geojson` outright (e.g. an ImageServer's native raster-catalog `/query`). A spatial count is POSTed, since a polygon can be longer than a URL may be.
- `queryAnalytic(url_or_result, out_analytics, partition_by=None, ...)` - SQL window functions (RANK, SUM, LAG/LEAD, NTILE, ...) on the server, with the `queryAnalytic` operation; each value is appended to its feature, and `analytic_where` filters on the computed values.
- `topNPerGroup(url_or_result, field, group_by, n=1, descending=True, ...)` - the top `n` features by a field within each group, through `queryAnalytic`.
- `getLayerInfo(url_or_result, token=None, timeout=None)` - get layer metadata: fields, geometry type, extent, capabilities. Raises a clear error naming the real sub-layers if pointed at a container rather than a queryable layer - either a group layer (`subLayers`) or a MapServer/FeatureServer **service root** (`layers` and no `fields`). An ImageServer root stays a valid target: it carries its mosaic catalog's own fields.
- `getSupportedOperations(url_or_result, token=None, timeout=None)` - **added 2026-08-19.** List every REST operation a service or layer actually exposes, parsed from the HTML browse page - the only place ArcGIS Server publishes the full list (the JSON `capabilities` string is an incomplete substitute; a service can expose e.g. `computeStatisticsHistograms` with no corresponding capability flag at all).
- `exportImage(url_or_result, bbox, size=(512, 512), image_format="tiff", mosaic_rule=None, rendering_rule=None, ..., timeout=None)` - **added 2026-08-19.** Export a rendered image from an ArcGIS Image Service, with support for mosaic/rendering rules, pixel type, NoData, and resampling. Returns raw bytes, or writes to `out_path` if given. Depends on the `fetch_bytes` helper in `_http.py` (see below).
- `computeStatisticsHistograms(url_or_result, geometry, geometry_type="esriGeometryPolygon", mosaic_rule=None, rendering_rule=None, pixel_size=None, ..., timeout=None)` - **added 2026-08-19.** Per-band pixel statistics (min/max/mean/stddev/median/mode/count) and a value histogram over an area of an Image Service, merged into one result per band from a single request. At native resolution, a high-resolution service (e.g. sub-meter imagery) can exceed a server-side size limit over any non-trivial area - pass a coarser `pixel_size` to avoid that.
- `identifyPixelValue(url_or_result, x, y, mosaic_rule=None, rendering_rule=None, return_catalog_items=False, ..., timeout=None)` - **added 2026-08-19.** Identify the pixel value at a single point, plus per-band/per-raster values. Point-only by design - the underlying `identify` operation silently collapses polygon input to its centroid rather than sampling an area; use `computeStatisticsHistograms` for area-wide distribution instead.
- `getSamples(url_or_result, points, mosaic_rule=None, pixel_size=None, ..., timeout=None)` - **added 2026-08-19.** Sample pixel values at multiple points in one batch call, with an automatic per-point fallback to `identifyPixelValue` for any points the batch call can't resolve - verified against a live service, `getSamples` can fail outright (400, sometimes 500) for a point landing on NoData, or even silently drop points from its response, while `identify` handles the identical location cleanly.
- `queryBoundary(url_or_result, mosaic_rule=None, out_sr=4326, ..., timeout=None)` - **added 2026-08-19.** Get an Image Service's true coverage boundary (not just its rectangular `extent`) - useful as a pre-flight check before spending an `exportImage`/`computeStatisticsHistograms` call on an AOI the service doesn't actually cover.

Every function above accepts an optional `timeout` (seconds; default 60, set in `_http.py`). Some Image Services with large or complex mosaic catalogs (hundreds of contributing rasters) can genuinely take 30–45+ seconds to respond even for a simple result - pass a larger value rather than assuming a hang.

**Error contract.** These functions raise `RuntimeError` for transport failures (unreachable host, HTTP error status) and `ValueError` when a service answers 200 with an Esri error object, or with a body that isn't JSON. The Esri error object is raised as `EsriServiceError` (importable from `georest.esri`), which is both a `ValueError` and a `RuntimeError`, so code that caught either keeps working. They do **not** raise `ConnectionError` - earlier docstrings promised it, but `_http` converts `URLError` to `RuntimeError` before it can be caught, so no caller could ever have received one. The single exception to raising at all is `getSamples`, which reports a point it cannot sample in-band via that entry's `source` field so the remaining points still return values.

### `portal.py` - ArcGIS Portal search and service metadata

Search any ArcGIS Portal (IIPP, ArcGIS Online, USGS, NOAA, USFS, NASA, or a custom Enterprise portal) and inspect services.

- `searchPortal(query, portal="iipp", limit=20, data_only=True, raw_q=None, token=None, org_scoped=None, **filters)` - free-text search against `/sharing/rest/search`, with a bundled exclusion list to filter out non-data items (styles, dashboards, web apps, etc.). An empty list means the search genuinely matched nothing: a portal error (notably code 498, an invalid or expired token) raises `ValueError` rather than being swallowed into `[]`.
  - **Organization scoping.** Searching an ArcGIS Online organization URL (`https://<org>.maps.arcgis.com`) searches *all* of ArcGIS Online unless the query names the organization, so by default `searchPortal` adds an `orgid:` clause for those URLs, including the built-in `portal="nasa"`. This costs one `/sharing/rest/portals/self` request per portal and token, cached for the process. If the organization id can't be resolved it raises `RuntimeError` rather than falling back to a global search. `org_scoped=False` turns scoping off; `org_scoped=True` forces it on for Enterprise portals, vanity domains, or `raw_q`, which isn't scoped automatically.
  - When scoping, parentheses and quotes that would break the `orgid:` clause are dropped from a free-text `query`, which is then searched as plain words; a `raw_q` that would break it raises `ValueError` instead.
  - `q`, `num` and `f` are set by `searchPortal` itself and raise `TypeError` if passed in `**filters`; use `raw_q` and `limit` instead.
- `getOwningPortal(url_or_result, token=None)` - the portal a found service belongs to, for `searchPortal(portal=...)`: the portal its server is federated with (from the server's `rest/info`), or for a service hosted on ArcGIS Online, its organization's own address (`https://<org>.maps.arcgis.com`). Raises `ValueError` for a URL without `/rest/` or a standalone ArcGIS Server.
- `getServiceMetadata(url, token=None)` - fetch `?f=json` metadata for any ArcGIS service or sub-layer URL. Raises `ValueError` if the service answers with an Esri error object - which is how ArcGIS reports a missing service, rather than with an HTTP 404.
- `PORTALS` - module-level dict of short portal names to base URLs (extend at runtime by adding keys).

### `auth.py` - signing in as a user

Makes secured AGOL and Portal content reachable as the signed-in user. Once a session exists, any `portal` or `services` call made **without** `token=` sends the session token, but only to hosts the session covers: the portal host, `*.arcgis.com` for ArcGIS Online, the portal's federated servers (read from `/sharing/rest/portals/self/servers` at sign-in), and hosts added with `trust_host`. Tokens are only ever sent over https unless the portal itself is plain http. An explicit `token=` always wins, and `token=""` forces an anonymous request. EDW (`georest.usfs.edw`) is public and unaffected.

- `login(portal=None, client_id=None, *, port=8765, open_browser=True, persist=False, timeout=300)`: OAuth 2.0 authorization code + PKCE. Opens the portal's sign-in page (enterprise SSO such as SAML/eAuth works because the login happens in the browser), receives the redirect on `http://127.0.0.1:<port>/callback`, and exchanges the code for an access token plus a refresh token. `persist=True` saves the refresh token (never the access token) to `~/.georest/esri_credentials.json` with owner-only permissions.
- `set_token(token, portal=None, *, expires=None, referer=None, refresh=None)`: use a token obtained elsewhere, for example `GIS("Pro")._con.token` from the arcgis API. `expires` takes epoch seconds, epoch milliseconds or a `datetime`. `referer` is sent as a `Referer` header for tokens bound to one. `refresh` is a zero-argument callable returning a fresh token (or `(token, expires)`).
- `restore(path=None)`: load a persisted session. Runs automatically on the first request when no session exists.
- `status()`: portal, username, source, expiry, sign-in expiry and covered hosts. Never the token. `None` when signed out.
- `logout()`: drop the session and delete the saved file.
- `trust_host(host)`: also send the token to `host` (a leading dot covers subdomains).
- `credentials_for(url)`: the `(token, headers)` a request to `url` would carry. This is the hook `_http` calls.

Renewal: an access token is refreshed when less than two minutes remain. A request whose session token is rejected (Esri code 498, in the body or as an HTTP status) is refreshed and retried once. If renewal fails, a `UserWarning` is issued and requests continue anonymously; an expired token is never sent, because an expired token makes even public services answer 498.

Environment: `GEOREST_ESRI_PORTAL` and `GEOREST_ESRI_CLIENT_ID` are the defaults for `login`. `GEOREST_ESRI_TOKEN` (with `GEOREST_ESRI_PORTAL`) supplies a raw token when no session exists.

`georest-login` wraps this for the terminal: `--portal`, `--client-id`, `--port`, `--no-browser`, `--no-save`, `--status`, `--logout`.

### `_http.py` - shared HTTP helpers

Stdlib-only (`urllib`) GET/POST/JSON helpers used by all the modules above.

- `fetch_json(url, params=None, timeout=None)` - GET and parse JSON.
- `fetch_text(url, params=None, timeout=None)` - GET and return raw text (for XML/HTML endpoints like EDW's `/metadata` or an ArcGIS Server HTML browse page).
- `fetch_bytes(url, params=None, timeout=None)` - **added 2026-08-19.** GET and return `(raw bytes, content-type)`, for binary endpoints like `exportImage` where a UTF-8 decode would corrupt the response.
- `post_json(url, params, timeout=None)` - POST form-encoded params and parse JSON (used for large query payloads).
- `build_params(base, token)` - merge an optional token into a params dict. `None` leaves the choice to the `auth` session; `""` forces anonymous.
- `format_esri_error(err)` - render an Esri error object (`code`, `message`, `details`) into one diagnostic string. Lives here so `services.py` and `portal.py` can share it without a circular import; `services._format_esri_error` remains as an alias.

Every fetch function resolves credentials the same way (see `auth.py` above), retries once after a rejected session token, and redacts any `token` value from the URLs in its error messages.

Default request timeout is 60 seconds (`_TIMEOUT`) - every fetch function above accepts an optional `timeout` override for services that legitimately need longer.

Errors surface two ways: `RuntimeError` for HTTP and URL failures, and `ValueError` when a response won't parse as JSON - which is what a degraded HTML error page served with status 200 looks like. Callers retrying around a flaky server need to catch both. `services.py` and `portal.py` follow the same contract and add one more case: a service that answers **200 with an Esri error object** (a missing service, a bad `where` clause, an expired token) raises `ValueError` too. None of these modules raise `ConnectionError`, despite what earlier docstrings claimed.

## georest.usgs

The USGS provider. One public module so far, `waterdata`, for the **USGS Water Data OGC
API** (`https://api.waterdata.usgs.gov/ogcapi/v1`) - the modern replacement for the legacy
NWIS Water Services (`/nwis/site`, `/nwis/dv`, `/nwis/iv`, `/nwis/gwlevels`, `/nwis/peak`).

```python
from georest.usgs import waterdata
from georest import waterdata                # equivalent top-level re-export
```

`usgs` is self-contained: its private `_http.py` (transport) and `_ogc.py` (a generic
OGC API - Features client) are its own, not shared with `esri`.

### `waterdata.py` - USGS Water Data OGC API client

The helpers return a pandas DataFrame - one row per **observation** for the time-series
collections (not one per series, as NWIS returned), one per site for
`monitoring-locations` - with every property a column, `value` a float (`NaN` where a
qualifier such as `"Ice"` stands in for a number) and a site's point as `lon`/`lat`.
`df.attrs["truncated"]` and `df.attrs["rate_limit"]` carry what the API said about the fetch.
`get_items` is the raw escape hatch: it returns the GeoJSON `FeatureCollection` as sent.

Facts about the API that shape the module (all verified live, 2026-09-14): it does **not**
sort, so the time-series functions sort their output by `(time_series_id, time)`; it reports
no `numberMatched`, so every fetch is bounded by `max_items` and sets
`df.attrs["truncated"]` when the server had more; pagination is cursor-based via `rel="next"` links; any queryable
property name works as a direct equality filter; CQL2 text goes in `filter`.

Constants: `BASE_URL`, `COLLECTIONS` (the 14 data collections; `list_collections()` is the
live, authoritative list), `PARAMETER_CODES` (`00060` discharge, `00065` gage height,
`00010` water temperature, `00045` precipitation, `72019` depth to water), `STATISTIC_CODES`
(`00001` max, `00002` min, `00003` mean, `00008` median), `DEFAULT_MAX_ITEMS = 10_000`.

- `list_collections(api_key=None, timeout=None)` - the live collection catalog.
- `get_queryables(collection, ...)` - `{property_name: json_schema}`; every key is a valid direct filter for that collection (`daily` alone has ~55, including every site attribute).
- `get_items(collection, bbox=None, start=None, end=None, properties=None, skip_geometry=False, filter=None, max_items=10_000, page_size=1_000, api_key=None, timeout=None, **filters)` - the generic fetch under everything below; use it for a collection without a helper (`channel-measurements`, `time-series-methods`, the code tables) or a filter the helpers don't spell out. `start`/`end` accept strings, `date` or `datetime` objects and may be open on either side; `start` may also be a ready interval (`"2020-01-01/2020-01-31"`, `"../2020-12-31"`) or an ISO 8601 duration meaning "the last …" (`"P7D"`, `"PT6H"`, `"P2W"`). The server rejects durations in every form despite its docs, so they are resolved client-side to `<now minus duration>/..`; years and months raise `ValueError` (no fixed length). `properties` trims the response to exactly those keys (this generic path does **not** add the time-series essentials back - the helpers do). `**filters` are direct equality filters (`state_code="49"`); passing `f`, `limit`, `cursor` or `offset` raises `TypeError`.
- `search_monitoring_locations(bbox=None, state_code=None, county_code=None, site_type_code=None, hydrologic_unit_code=None, monitoring_location_id=None, agency_code=None, ..., max_items=1_000)` - find sites. `site_type_code` (`"ST"` stream, `"LK"` lake, `"GW"` well, …) and `monitoring_location_id` accept a list (becomes a CQL2 `IN`); `hydrologic_unit_code` prefix-matches. Each row's `id` is the `monitoring_location_id`.
- `get_monitoring_location(monitoring_location_id, ...)` - one site as a flat record (a dict): `id`, every site property, `lon` and `lat`. Bare ids (`"09380000"`) get the `USGS-` prefix everywhere; ids with another agency prefix (`"USEPA-…"`) pass through.
- `get_time_series_metadata(monitoring_location_id=None, parameter_code=None, statistic_id=None, bbox=None, ...)` - which series exist at a site (the old `seriesCatalogOutput=true`), with begin/end dates and `time_series_id`; check this before pulling values.
- `get_daily_values(monitoring_location_id, parameter_code="00060", statistic_id="00003", start=None, end=None, *, skip_geometry=True, max_items=10_000, ...)` - daily statistics (old `/nwis/dv`), sorted. `time` is `YYYY-MM-DD`. 10 000 rows ≈ 27 years of one daily series.
- `get_continuous_values(monitoring_location_id, parameter_code="00060", start=None, end=None, ...)` - sensor readings, typically every 15 minutes (old `/nwis/iv`), sorted. **Volume warning:** ~35 000 rows per year per parameter, so the default `max_items` covers roughly 100 days; narrow the window, or pass `max_items=None` with an API key. `start="P7D"` is the last week.
- `get_latest_values(monitoring_location_id=None, parameter_code=None, *, source="daily", bbox=None, skip_geometry=False, ...)` - the most recent observation per series from `latest-daily` or `latest-continuous`. No site is required: `bbox` + `parameter_code="00060"` is "current discharge at every gage in this area", which is why geometry is kept by default here. Any other `source` raises `ValueError`.
- `get_field_measurements(monitoring_location_id=None, parameter_code=None, start=None, end=None, *, bbox=None, ...)` - manual site-visit readings (old `/nwis/gwlevels` and `/measurements`): groundwater levels, gage height and discharge measurements. Sorted by `(monitoring_location_id, time)`.
- `get_peaks(monitoring_location_id, start=None, end=None, ...)` - annual peak streamflow (old `/nwis/peak`): one row per water year with `value`, `time`, `water_year` and a `qualifier` list. The `peaks` collection rejects the `datetime` parameter, so `start`/`end` are sent as a CQL2 `time` filter (ANDed with any `filter` you pass). Beware the same on `get_items("peaks", start=...)` or `get_items("time-series-metadata", start=...)`: those collections answer 400 "datetime query not supported" - use `filter` instead.
- `to_rows(fc, numeric=("value",))` - flatten a FeatureCollection from `get_items` into one plain dict per Feature: the Feature's `properties`, plus its `id` when the properties carry none, with every key in `numeric` converted by `float()` (`None` when missing or non-numeric - a qualifier such as `"Ice"` can stand in for a number). Sorted like the series functions. A flat row list feeds `csv.DictWriter`, `pandas.DataFrame(rows)` and plotting directly; group by `time_series_id` with `itertools.groupby` for a per-series shape.
- `set_api_key(key)` - set the process-wide API key (e.g. from a secret store at server start); `None` clears it.
- `RateLimitError` - re-exported from `_http` (below) so callers can catch it by name.

**What the API said about a fetch.** A helper's DataFrame carries `df.attrs["truncated"]` (`True` when the fetch stopped at `max_items` while the server still had more - the API reports no total, so this is the only signal) and, when the server sent `X-RateLimit-*` headers, `df.attrs["rate_limit"]` (`{"limit": n, "remaining": m}`). `get_items` returns the same two as plain members of its FeatureCollection; GeoJSON consumers ignore them.

**API key resolution**, per call: an explicit `api_key=` argument wins (`""` forces anonymous); else the value given to `set_api_key`; else the first non-empty of `USGS_API_KEY` / `USGS_WATERDATA_API_KEY` in the environment; else anonymous. Anonymous use works, rate-limited to "a few queries per hour" - get a key at <https://api.waterdata.usgs.gov/signup/>. The key is sent only as the `X-Api-Key` header, never as a query parameter, so it cannot appear in a URL, an error message, or a server log. Reading a `.env` file is the application's job, not the library's.

**Error contract.** Same as esri - `RuntimeError` for transport failures, `ValueError` for a non-JSON body - with two refinements. A `RuntimeError` message includes the first 400 characters of the response body, which for this API is a JSON object whose `description` says what was actually wrong (`"Unknown string format: not-a-date"`). And a 429 the client won't wait out raises `RateLimitError`, a `RuntimeError` subclass with `.retry_after` (seconds the server asked for, or `None`). `TypeError` for a reserved query parameter and `ValueError` for a bad `bbox`/`page_size`/`max_items` are raised before any request.

### `_ogc.py` - generic OGC API - Features client (private)

Nothing in it knows about USGS; `waterdata` is a thin layer over it, and another OGC endpoint could reuse it. `list_collections`, `get_collection`, `get_queryables`, `get_item`; `build_item_params(bbox, datetime, properties, skip_geometry, filter, filter_lang, limit, **filters)`; `bbox_param`, `datetime_param(start, end)`, `api_key_headers`; `iter_items(...)` (a generator over pages) and `get_items(...)` (merged FeatureCollection with the `truncated`/`rate_limit` members). Paging follows `rel="next"` hrefs verbatim - the server preserves every original parameter in them - and stops on a missing link, an empty page, `max_items`, or a link that points back at a URL already fetched. `MAX_LIMIT = 50_000` (the OpenAPI schema says 10 000, but 50 000 is accepted live; the live suite guards it), `DEFAULT_PAGE_SIZE = 10_000`. Binds `fetch_json_with_headers` from `_http` at import time, which is the test suite's patch point for the whole provider.

### `_http.py` - usgs transport (private)

A copy of the esri transport (`fetch_json`, `fetch_text`, `post_json`, the `georest/<version>` User-Agent, the same RuntimeError/ValueError contract) with what the USGS API needs: a keyword-only `headers=` on every fetcher; `fetch_json_with_headers` returning `(json, response_headers)`; `post_json_body` for a JSON-bodied POST (CQL2-JSON); the error-body excerpt in `RuntimeError` messages; and a retry policy tuned for a tool call inside an agent rather than a batch job - `502/503/504` are retried with a 1 s then 2 s backoff (3 attempts total; `retries=1` disables it), a `429` is retried only when the server's integer `Retry-After` is ≤ 5 s and otherwise raises `RateLimitError` immediately, and every other status (including 500, which from these APIs means "your query failed") raises at once. Worst-case added latency is 3 s. The duplication with `esri._http` is deliberate for now; the two are candidates for a future shared core.

## georest.usfs

USDA Forest Service data, in five modules: `fia` (estimates, and the searches that find
what to estimate), `lcms`, `lcms_ee` (needs `georest[ee]`), `align` and `vocab` (the
cached FIA catalogs). Import the module you need, `from georest.usfs import fia`, and
call through it, `fia.estimate(...)`. Tabular results are pandas DataFrames.

| Function | What it does |
|---|---|
| `fia.find_attributes(query)` | Search the 752 FIA estimate attributes (`snum`) |
| `fia.find_evaluations(state)` | FIA evaluations (`wc`); `growth_only=True` for growth, removals and mortality |
| `fia.find_groupings(query)`, `fia.describe_grouping(label)` | Row/column/page groupings, matched character for character |
| `fia.estimate(wc, snum, ...)` | An FIA estimate with `se_pct`, `plots` and `unreliable` on every cell; `wc` may be a list for one combined estimate; API warnings in `df.attrs["warnings"]` |
| `fia.validate(wc, snum)`, `fia.reliable(df)` | Pre-flight check; drop flagged cells |
| `lcms.lcms_summary(product, state=, county=, ...)` | LCMS class areas for a precomputed area, or for `geometry=` through Earth Engine |
| `lcms.lcms_releases()`, `lcms.latest_release(product)`, `lcms.lcms_classes(product)`, `lcms.lcms_vis_params(product)` | Releases, class tables and palettes from the API |
| `lcms_ee.lcms_ee_collection(product)` | The LCMS product as an `ee.ImageCollection` (needs `georest[ee]`) |
| `align.compare_area(...)`, `align.summarize_comparison(result)` | LCMS treed area beside FIA forest-land area, with `align.COMPARISON_CAVEATS` |
| `vocab.refresh_all()`, `vocab.cache_dir()` | Refresh the cached FIA vocabularies (`~/.georest/usfs`) |

Errors derive from `USFSError`: `UpstreamError` when an API refused the request (including
LCMS's in-body `ParameterError` and FIADB-API's HTML error pages under HTTP 200),
`UpstreamUnavailable` when it could not be reached, and `FIAValidationError` for a request
caught locally before it was sent (`fia.FIAValidationError`).

### `edw.py` - the Enterprise Data Warehouse (EDW)

The Forest Service's catalog of ArcGIS map services at `https://apps.fs.usda.gov/arcx/rest/services/EDW`, and only that catalog: it is a single flat catalog, not a portal - for portal search (IIPP, ArcGIS Online, etc.) see `georest.esri.portal`. Standard library only, like `georest.esri`.

What is EDW's own is here: the catalog search with its theme table and keyword aliases, layer roles, and the FGDC/ISO metadata documents. The rest is `georest.esri` pointed at an EDW layer under EDW's short service names: the queries are `services.queryFeatureService` (`if_more="truncate"`, or `"page"` for pagination), `services.queryAnalytic` and `services.topNPerGroup`; `get_layer_info` is `services.getLayerInfo`; `get_service_info` reads `portal.getServiceMetadata`. Their errors read "EDW query error: ...", "EDW layer error: ..." and so on, and are `EsriServiceError`, a `RuntimeError` and a `ValueError`.

This module was `georest.esri.edw` until 0.5.2. That name, and the 0.4 `georest.restesri.edw`, still import this same module, with a `DeprecationWarning`.

- `service_url(service_name)`, `layer_url(service_name, layer_id)` - the full URL of an EDW service or layer, for any `georest.esri` call.

- `search_edw_services(query="", theme="")` - search the EDW catalog (and only the EDW catalog) by keyword and/or theme (biota, boundaries, environment, geoscientific, inland_waters, planning_cadastre, structure, transportation), using substring, theme, and keyword-alias matching (e.g. "riparian" → inland waters services). To search IIPP or another portal instead, use `portal.searchPortal(query, portal="iipp")`.
- `get_service_info(service_name)` - metadata for an EDW MapServer service: description, spatial reference, layer list.
- `get_layer_roles(service_name)` - every layer tagged with its cartographic `role`: `group` (a container, not queryable), `detail` (full resolution), `coarse` (a small-scale duplicate superseded by a `detail` sibling), or `standalone`. Many EDW services publish a theme at several resolutions; querying the coarse one can silently return generalized geometry. Nothing is dropped, and `groupKey` shows why two layers were treated as versions of each other.
- `get_detail_layers(service_name)` - convenience filter over `get_layer_roles`: just the `detail` and `standalone` layers, i.e. the ones you normally want to query.
- `get_layer_info(service_name, layer_id)` - layer metadata: fields, geometry type, extent, capabilities (`services.getLayerInfo`; a group layer raises `ValueError` naming its sub-layers).
- `get_layer_metadata(service_name, layer_id, include_domains=False)` - parse a layer's FGDC/ISO metadata XML for abstract, purpose, keywords, and per-field definitions (and coded-value/range domains if requested).
- `query_features(service_name, layer_id, geometry=None, where="1=1", max_features=1000, ...)` - query features as GeoJSON (`services.queryFeatureService(..., if_more="truncate")`), with an automatic object-ID fallback for layers that silently drop features on complex spatial queries.
- `query_features_analytic(service_name, layer_id, out_analytics, partition_by=None, ...)` - run SQL window-function analytics (RANK, SUM, LAG/LEAD, etc.) via the `queryAnalytic` operation.
- `top_n_per_group(service_name, layer_id, field, group_by, n=1, ...)` - convenience wrapper over `query_features_analytic` to get the top N features by a field within each group.
- `query_features_with_pagination(service_name, layer_id, max_features=5000, ...)` - like `query_features` but pages past the server's per-request cap, using the layer's own `maxRecordCount` as the page size (`if_more="page"`).

## georest.fema

FEMA data. `nfhl` uses only the standard library; `openfema` returns pandas
DataFrames. Import the module, `from georest.fema import nfhl`, and call through it.
Points are `lon, lat` in decimal degrees.

| Function | What it does |
|---|---|
| `nfhl.flood_zone(lon, lat)` | The flood zone at a point from the effective map: `zone`, `subtype`, `sfha` (in the 1%-annual-chance floodplain), `static_bfe`, `depth`, `units`, `datum`, `dfirm_id`; `mapped=False` where FEMA has no digital map (not "no hazard"); `zones` lists every zone when the point sits on a boundary |
| `openfema.declarations(state=, fips=, incident_type=, declaration_type=, since=, until=, number=)` | Disaster declarations, one row per declared county (or tribal area) - FEMA's own rows, so a disaster covering 53 counties is 53 rows; complete (pages past OpenFEMA's 10,000-row limit) |
| `openfema.disasters(...)` | The same, one row per disaster, with `areas`: the distinct declared areas that matched |
| `nfhl.map_dates(lon, lat)` | When that map took effect: `panel`, `effective`, `revised` (the latest Letter of Map Revision after the panel), `pending_effective` (adopted new maps), `preliminary_issued` (proposed maps); `unchecked` names any lookup that failed, so a `None` there means "could not check", not "none" |

A flood zone is a regulatory designation, not a forecast, and an effective map is not
necessarily a recent one: many panels are decades old, and new maps may be pending
(Miami-Dade's take effect on 19 February 2027).

### `_http.py` - fema transport (private)

`fetch_json` only. FEMA's servers reset connections at random, so a reset (unlike a
refused connection) is retried, as are `502/503/504`: 4 attempts with a 1, 2, 4 s
backoff. An ArcGIS error object under HTTP 200 raises `RuntimeError`, so a failed query
is never read as "no zone here".

## georest.noaa

NOAA data, as pandas DataFrames. Import the module, `from georest.noaa import nws`, and
call through it. Points are `lon, lat`; boxes `(xmin, ymin, xmax, ymax)`.

| Function | What it does |
|---|---|
| `nws.alerts(point=None, area=None, event=, severity=)` | Active watches, warnings and advisories; with `point`, every row is in effect there (the NWS matched it), whatever its `area` text says. `has_polygon` and `zones` flag alerts issued for forecast zones with no polygon of their own |
| `nws.alerts_geojson(...)` | The same as the NWS's GeoJSON FeatureCollection |
| `nws.forecast(lon, lat, units="us", hourly=False)` | One row per period; `temperature_f`/`_c`, `wind_max_mph`/`_kmh` (upper end of the NWS's range) with the original `wind_text`; `NotCovered` outside the NWS |
| `nws.stations(lon, lat)` | Observation stations for the point's grid, nearest first, with `distance_km` |
| `nws.latest_observation(station, units="us")` | One station's latest reading, converted from the NWS's SI units; `qc` names unvalidated readings and unrecognized units (left `None`, never mislabelled) |
| `nws.observations(lon, lat, n=3, units="us", max_age_minutes=90)` | Latest readings at the nearest stations with a current one; `df.attrs` names stations `dropped_stale` and `failed` |
| `nwps.gauges(bbox, flooding_only=False)` | River forecast gauges: `stage`, `flood_category`, and the `forecast_*` crest (`None` when not current); `-999` sentinels become `None`; `df.attrs["flooding_now"]` |
| `nwps.gauge(lid)` | One gauge in full, with `flood_stages` (action, minor, moderate, major) |
| `coops.stations(kind)`, `coops.nearest(lon, lat, n=3, max_km=100)` | Tide stations, and the nearest ones with `distance_km` |
| `coops.water_levels(station, hours=24, datum="MLLW", units="english")` | Measured water levels, oldest first, with `quality` (`p`/`v`); the datum and unit travel in `df.attrs` and the column name |
| `coops.predictions(station, begin, end, interval="hilo")` | Tide predictions; `type` H/L for high and low |
| `coops.water_temperature(station, begin, end, interval="h", units="metric")` | Measured water temperature, hourly (or `"6"`, every 6 minutes), in `water_temp_c` (or `_f`), with CO-OPS's quality `flags`; long spans are asked for in pieces |
| `nhc.active_storms()` | Tropical cyclones the NHC is advising on: class, `wind_kt`, `pressure_mb`, position, motion, advisory and cone links |

Errors are `NOAAError` (a `RuntimeError`) with the HTTP `status` where there is one; a
CO-OPS error under HTTP 200 is raised as one too.

### `_http.py` - noaa transport (private)

`fetch_json` with an `Accept` header (the NWS API answers GeoJSON). Retries 500, 502,
503 and 504 - the NWS API answers those for requests that succeed a moment later - and
dropped connections: 3 attempts, 1 then 2 s. The problem-detail of an NWS error is kept
in the message.

## georest.sources and georest.cog

`georest.sources` is the interface every kind of geo data implements, so the map and the
analysis helpers work the same on each: `describe()` (bands, classes, extent), `render()`
(an RGBA image of an area, styled by a geeViz viz dict), `read()` (pixels in an area, on the
file's own grid), `sample_points()` and `reduce()` (statistics: `histogram`, `mean`,
`median`, `min`, `max`, `sum`, `stdDev`, `count`; one row set per feature with `label=`).
A `Collection` is a series of sources, with `transitions()` for class changes between items.
Areas are GeoJSON, anything with `__geo_interface__`, or a `[w, s, e, n]` box.

`georest.cog` (the `cog` extra) implements it for Cloud Optimized GeoTIFFs: local paths,
`https://`, `s3://`, `gs://` and GDAL `/vsi` paths (GDAL settings per file with `gdal_env`).

| Function | What it does |
|---|---|
| `COGSource(src, gdal_env=None)` | A COG as a source; the file is checked once (below) |
| `open_cog(cogs)` | A `COGSource`, or a `Collection` for a list (labeled by file name) or `{label: cog}` |
| `point_values(cogs, lon, lat)` | Band values at points (NaN where there is no data); a `label` column per COG |
| `zonal_stats(cogs, geometry, thematic=None, stat=None, label=None)` | Class areas for classed bands, else the mean; `scale_m` says the pixel size read |
| `write_cog(array, path, transform, crs, band_names=None, nodata=None, classes=None)` | A DEFLATE COG with overviews; `classes` as Earth Engine images carry them |
| `to_cog(src, dst)` | Any raster GDAL reads, as a COG |
| `checked_path(src, gdal_env=None)` | The check every source runs: a valid COG is read as is; a local file that is not a COG is converted once into a cache; a remote one is served with a warning up to `REMOTE_NON_COG_MAX_BYTES` (50 MB) and refused above it or when its size is unknown |
| `make_test_cogs(out_dir)` | Seeded example COGs (land cover, NDVI, RGB, wind), no download |

On the map (`georest.view`), `Map.addLayer`, `addTimeLapse`, `addWindLayer` and
`addWindTimeLapse` take COGs. The local view server registers each under an unguessable id
and serves `/cog/<id>/<z>/<x>/<y>.png`, `/cog/point`, `/cog/stats` and `/cog/transitions` to
any origin; Query and Chart area read the files' values from there. Anyone who can reach the
server's port and holds a map's ids can read those layers; it binds 127.0.0.1.

The viz key `resample` sets how a layer is drawn between cells, with Earth Engine's names:
`"nearest"` (the default, the cells as they are), `"bilinear"`, or `"bicubic"` (`"cubic"` too).
Use it for smooth fields such as temperature or elevation; bicubic can overshoot (negative rain,
humidity over 100%) where bilinear cannot. Class layers refuse anything but nearest. It is for
display only: tiles, rendered pictures and exported pages; Query and Chart area read the cells'
own values. `maskBelow` (a number) leaves values below it undrawn, as Earth Engine's
`updateMask(image.gte(x))` would, also for display only: hourly rain under 0.5 mm/hr, say.
`georest.palettes` has ramps to color them: Gena's ee-palettes and the weather ramps.

## georest.cloud

The cloud-native provider. Its one public module so far, `stac`, searches **STAC** (SpatioTemporal
Asset Catalog) APIs, the standard that cloud-hosted imagery catalogs use to list their data. A
catalog holds **collections** (one kind of data, such as Sentinel-2 surface reflectance); a
collection holds **items**, called **scenes** here (one image of one place on one day); a scene
holds **assets** (its files, such as one per color band). `stac` finds scenes and returns their
links, as pandas DataFrames, and needs nothing beyond georest. It also walks static catalogs
(Portolan's among them), lists every catalog STAC Index lists alongside its own (`catalogs()`), and searches
every catalog at once (`search` with no catalog, `find_collections`); every file row says what georest opens it as
(`opens_as`).

Opening what it finds needs the `cog` extra: `georest.cloud.open_asset(row, asset)` returns a georest
source (a COG, several files stacked as bands, signed and re-signed for Planetary Computer, read with
`EARTHDATA_TOKEN` for NASA), and `georest.cloud.to_collection(scenes, by="day")` a time series with
one mosaic per date. `stac.coverage(scenes, area)` says how much of an area each date's scenes cover,
from their footprints (nothing is read), and `to_collection(..., cover=area)` keeps only the dates
that cover all of it. `Map.addLayer` and `Map.addTimeLapse` take the rows directly. GeoParquet,
FlatGeobuf, PMTiles, Zarr and COPC are found and listed now and open in later releases. The MCP tools
return links only, never signed links.

```python
from georest.cloud import stac
from georest import stac                     # equivalent top-level re-export
```

`cloud` is self-contained: its private `_http.py` (transport) and `_frames.py` (DataFrame
helpers) are its own. The catalogs georest knows, with the forest and land collections that matter
in each, are a curated registry in `catalogs.py`; any other STAC API works by passing its root URL
where a catalog name goes.

| Function | What it does |
|---|---|
| `stac.catalogs(query="", index=True)` | Every catalog georest can search: the ones built into georest first (Earth Search, Planetary Computer, USGS LandsatLook, two NASA CMR-STAC endpoints, Portolan NL) and how each one's files are read: `open` (plain https), `sign` (needs a short-lived token, see `stac.sign`), `earthdata` (needs a NASA Earthdata login), `requester-pays` (the reader pays the storage provider), `login` (STAC Index lists it as protected or private), `unknown`. Then every catalog STAC Index lists, named by its STAC Index slug, which every function here takes as a catalog name; `index=False` lists only the built-in ones, with no request. The list is kept on disk for a day (`$GEOREST_CACHE/stac`), and an older copy is used when STAC Index is down |
| `stac.collections(catalog, query="")` | A catalog's collections, optionally filtered by a word, with the forest and land ones first and `featured` marked; `df.attrs["truncated"]` says if the listing was cut |
| `stac.search(catalog=None, collections=None, bbox=, intersects=, datetime=, max_cloud_cover=, query=, max_items=100, timeout=60, workers=16, verbose=None)` | Scenes over a bounding box or a GeoJSON shape (such as an EDW fire perimeter) and a date range, one row per scene, newest first. With no `catalog`, every catalog is searched: the collections whose words match `query` (or whose id is in `collections`) and that cover the place and time, each collection once, scenes merged; `df.attrs["failed"]` lists those that failed or passed `timeout`; `workers` caps the requests at once (catalogs read, then collections searched), and `verbose` shows a status bar of both (default: in a notebook only). `catalog` may be a row of `discover.search`, `stac.collections`, `stac.catalogs` or `sourcecoop.search` (or a one-row table): the catalog, and the collection when the row names one, come from it. `collections` may be left out when the catalog has one collection, or when `query` is words that pick one ("sentinel-2 l2a"); otherwise the error lists them. A dict `query` is a property filter as before. `df.attrs["truncated"]` is `True` when `max_items` stopped the fetch and `df.attrs["matched"]` is how many the server found. A projected or over-detailed shape (more than 10,000 vertices) is refused with the fix |
| `stac.assets(catalog, collection, item, sign=False)` | One scene's files, one row per file: `key`, `type`, `roles`, `access` and `href`. `s3://` links are returned as given, since they need an S3 reader |
| `stac.footprints(scenes)` | The scenes' outlines as a GeoJSON FeatureCollection, for a map or the Esri tools |
| `stac.sign(href, collection)` | Adds Planetary Computer's read token to a file link. The link carries a live token that expires, so do not save it |

Catalogs differ, and `stac` absorbs what the catalogs STAC Index lists do differently (the sweep in
`scripts/stac_index_sweep.py` tries every one): static catalogs are walked depth first, items before
children, within a budget of documents; STAC before 1.0 (no `type`) is read; a catalog that holds
items under no collection is searched as one; `rel="items"` pages are followed; a root URL with a
query string keeps it; a server that refuses `sortby` is asked again without it; a server with no
POST `/search` is asked with GET, then each collection's `/items`; an API root whose `/collections`
fails is walked by its links. TLS trusts certifi's roots as well as the system's.

`sourcecoop.stac_catalog(dataset)` gives a Source Cooperative dataset's own STAC catalog (from STAC
Index, or a `catalog.json` or `collection.json` at the top of its folder), or None, remembered on disk
for a week. The dataset catalog itself is kept on disk for a day.

Transport: a 502, 503 or 504 is retried with a short backoff; a 429 (too many requests) is
retried only if the server asks for 5 seconds or less, otherwise it is raised with `retry_after`
set; the start of an error body is kept in the message. Searches fetch 50 scenes a page, because
NASA's CMR-STAC answers 502 at 100. Failures raise `CloudError` (a `RuntimeError`).

georest sends no credentials. Links in an `earthdata` catalog need a NASA Earthdata login token,
which you give to the library that downloads the file; georest does not read or pass it. A runnable
example is in [examples/guide_fire_imagery.ipynb](../examples/guide_fire_imagery.ipynb).

The MCP tools `stac_collections`, `stac_search` and `stac_assets` wrap the same functions and
return links and metadata only: they never return a signed link, so `stac.sign` and
`assets(sign=True)` are not exposed. `stac_collections` with a blank catalog lists the catalogs.
`stac_search` takes a `bbox`, or the EDW service, layer and filter of a fire perimeter, which it
fetches and simplifies itself so no shape passes through the model (not both; a filter matching
none, or 20 or more, features is refused). It returns `count`, `rows`, `truncated`, `matched`
and `catalog`, clamps `max_items` to 500, and fails as `{"error": ..., "hint": ...}`.

## georest.discover

One search across every source georest reads, at once, with per-source timeouts.

| Function | What it does |
|---|---|
| `discover.search(query="", bbox=None, datetime=None, sources=None, limit=10, timeout=30, workers=12, verbose=None)` | Rows from `directory`, `stac`, `sourcecoop`, `edw`, `agol`, `iipp` and `sciencebase` (`discover.SOURCES`), at most `limit` from each, best match first. Columns (`discover.COLUMNS`): `source`, `title`, `kind`, `summary`, `url`, `catalog`, `collection`, `id` (what to pass next: catalog and collection for `stac.search`, which also takes the row; the portal item id; the Source Cooperative dataset id; the ScienceBase item id), `reader` (the georest function that reads it) and `score`. Every word must match the start of a word in the title, summary or keywords, ignoring case and plurals; title words count most. What georest can open ranks up (a STAC collection, a service, a Source Cooperative dataset with a STAC catalog or files georest reads; not an Icechunk repository, which `georest.multidim` does not read) and what it cannot ranks down (a ScienceBase folder or item with no files, an ArcGIS web map or app, anything marked deprecated); each further row from the same source costs 0.3, so close scores mix sources at the top. `bbox` and `datetime` filter where the source records a place or time. `df.attrs["failed"]` lists `{"source", "error"}` for a source that failed or timed out, `df.attrs["seconds"]` each source's time, `df.attrs["partial"]` the STAC catalogs not yet read. The sources run together; `workers` caps the STAC catalogs read at once, and `verbose` shows a status bar of which sources are still working and which catalogs are being read (`None`, the default, in a notebook only; `True` everywhere) |

STAC Index has no search of collections, so `discover` reads each catalog's list of collections
(georest's catalogs and STAC Index's public ones; one request per page, or at most 40 documents of a
static catalog, 20 seconds a request, 12 catalogs at a time), keeps each on disk for a week, and
retries a catalog that did not answer after a day. A first search uses the catalogs that answer in
time; the rest finish in the background. Source Cooperative rows whose dataset has its own STAC
catalog say so (`kind` "dataset with a STAC catalog", `catalog` its STAC Index slug or URL).

```python
from georest import discover
from georest.cloud import stac

found = discover.search("treemap")
row = found[found["source"] == "sourcecoop"].iloc[0]
stac.search(row, bbox=(-114.2, 46.8, -113.8, 47.1))   # the 2023 TreeMap item
```

[examples/guide_radar.ipynb](../examples/guide_radar.ipynb) starts from `discover.search` for both
kinds of radar data (Sentinel-1 imaging radar and MRMS weather radar) and narrows each row with
`stac.search`.

## georest.report

`report.Report(title, subtitle="")` builds one self-contained HTML page in the order things are
added: `heading(text)`, `text(markdown)` (paragraphs, headings, lists, bold, italic, code, links),
`table(df, caption)` (every row; numbers with thousands separators, right-aligned), `chart(fig,
caption)` (a Plotly figure; Plotly loads once from its CDN), `map(Map, caption, tile_budget=None)`
(the viewer's page in a frame, with its tiles and this georest's viewer inline, so it draws
whichever release is on the CDN; lower `tile_budget` when a fine raster makes the page too
large), `source(title, url, note)` (listed at the end), then `save(path)`. In a notebook, ending
a cell with the report shows it in a frame, as saved. A map draws on Google Maps, which allows
named sites only: open a saved report from a web server, not a file.
[examples/06_reports.ipynb](../examples/06_reports.ipynb) walks through every method;
[examples/guide_forest_structure.ipynb](../examples/guide_forest_structure.ipynb) and
[examples/guide_radar.ipynb](../examples/guide_radar.ipynb) close with one.

## georest.directory

The services georest's own modules read, found by search like everything else. ArcGIS portals,
STAC catalogs and Source Cooperative list most data; some services they list poorly or not at all
(the USGS earthquake catalog and Water Data API, FEMA's National Flood Hazard Layer, NOAA's HRRR
and GFS buckets and the NWS API, NASA GIBS, the Forest Service's EDW, FIA and LCMS APIs).

| Function | What it does |
|---|---|
| `directory.search(query="")` | Rows matching every word of `query` (id, title, kind, description), titles holding the whole query first: `id`, `title`, `kind`, `url`, `module` (the georest module that reads it), `reader` (the function to call), `description`, `source` (the module constant the URL is read from, so the two never disagree). An empty query lists them all |

```python
from georest import directory

quakes = directory.search("earthquakes").iloc[0]
quakes["url"], quakes["reader"]   # the USGS FDSN event service, "georest.usgs.earthquakes.search"
```

A test fails when a module gains a public service URL constant the directory does not list.

## georest.weather: hrrr, gfs, windninja, downscale and learn

Weather as COGs (WindNinja, for `getWindNinja`, is a separate program installed on its own).

`georest.weather.hrrr.getHRRR(region, start, end, variables=None, out=None, hourStep=1, now=None,
max_hours=72, workers=8, verbose=True)` writes one COG per hour of NOAA's HRRR for a region
(`[west, south, east, north]` or a GeoJSON polygon) and a window `[start, end)`. Past hours are
each hour's own analysis; hours ahead come from one forecast run (out to 48 hours). Only the
fields asked for are downloaded, by byte range; winds are rotated from HRRR's grid to true north;
each hour is resampled onto HRRR's Lambert grid on WGS84 at 3 km. Files go to `out`, a folder or
`gs://bucket/prefix` (default `$GEOREST_CACHE/hrrr`), named by run, forecast hour, fields and
region, so asking again reads them. It returns `HRRRFiles`: `{valid time: file}` (what
`Map.addTimeLapse`, `Map.addWindTimeLapse`, `point_values` and `zonal_stats` take), with `table`
(each hour's `valid_time`, `run_time`, `lead_hours`, `source`, `file`), `units` and `bands`.

`georest.weather.gfs.getGFS(region, start, end, variables=None, out=None, hourStep=1, ...)` does the
same for NOAA's GFS (0.25 degree, global, from 2021-01-01): analyses at 00/06/12/18, the run's
forecast hours between and ahead (hourly to 5 days, 3-hourly to 16), kept on GFS's own grid in
-180 to 180 longitudes. Winds are earth-relative already; `surface_height` is the model's terrain.
No precipitation (GFS has none at analysis time).

`georest.weather.windninja.getWindNinja(region, start, end, resolution=100, vegetation="grass", height=10,
out=None, ...)` runs WindNinja (installed separately; `WINDNINJA_CLI` names it) once per hour from
HRRR's wind over 3DEP elevation, and returns the `u`/`v` COGs the same way, with the settings in
`table`. Domains are limited to `MAX_CELLS` mesh cells.

`georest.weather.downscale` sharpens HRRR with the terrain it cannot see, as `geeViz.weather` does
in Earth Engine, writing one COG per hour on a grid of `resolution` meters (default 100) over 3DEP
elevation. The MicroMet methods (Liston & Elder 2006) take seconds an hour and need nothing
installed; they move HRRR's own values around within its cells, measured from each cell's mean
height (not sea level):

- `downscaleWind(region, start, end, method="micromet", ...)`: speed by the slope in the wind's
  direction and by curvature (within half to one and a half times HRRR's), direction turned up to
  14 degrees along the terrain; `curvature_radius`, `slope_weight`, `curvature_weight`,
  `normalize_percentile`, `z0` (roughness: meters, a raster, or `"landcover"` for Esri's 10 m land
  cover from Planetary Computer through a log wind profile) and `z_ref`; `shelter_weight` adds
  Winstral's shelter index (slower behind ridges upwind). `method="windninja"` runs `getWindNinja`
  with its settings instead.
- `downscaleTemperature(region, start, end, lapse_rate=-0.0065, solar_weight=0, ...)` and
  `downscaleDewpoint(..., lapse_rate=-0.0020)`: a lapse rate on height above the cell's mean;
  `solar_weight` (C) warms slopes facing the sun by day (`solar_position`, `illumination`).
- `downscalePrecipitation(region, start, end, chi=3e-4, max_ratio=5, ...)`: orographic enhancement,
  clamped so it never goes negative.

The array forms (`micromet_wind`, `lapse`, `orographic`, `slope_aspect`, `curvature`,
`shelter_index`, `landcover_z0`, `solar_position`, `illumination`, `solar_warming`) work on any
numpy grids.

`georest.weather.learn.trainDownscaler(region, start, end, variable="temperature_2m",
method="random_forest", test_fraction=0.2, ...)` learns HRRR from GFS: it pairs GFS's analyses
(00/06/12/18 UTC) with HRRR's at the same hours over the region, describes each HRRR cell by GFS's
values (bilinear) and the terrain (height above GFS's own terrain, slope, aspect, curvature) and the
hour (and the day of year, for windows of 300 days or more), fits `"regression"` (numpy least
squares; `.coefficients`) or `"random_forest"` (scikit-learn; `.importance`), and scores it on the
latest hours, held out by date, against GFS interpolated (`.skill`: RMSE, bias, R^2).
`.predict(start, end)` writes HRRR-like COGs on that HRRR grid from any GFS hours.
`training_pairs` returns the table it learns from.

geeViz's `getHRRR` and `getWindNinja` call these with `out=gs://...` and return Earth Engine
collections reading the files.

## georest.lidar

USGS 3DEP lidar as rasters. `lidar.find(region, start=None, end=None)` lists the Cloud Optimized
Point Cloud (COPC) tiles over an area from Planetary Computer, each with its USGS project
(`collection_label`). `lidar.rasters(region, resolution=1.0, ...)` reads only that area, at a level of
detail fit for the cell size (points about half a cell apart), and writes one COG per collection
(project and year) on a UTM grid, with bands `surface` (highest return), `ground` (ground returns,
small gaps filled), `height_above_ground` (trees and buildings alike), `intensity` (first returns), `density` (returns per m²) and
`ground_fraction`. Noise (classes 7 and 18) is left out, heights are meters, and a collection whose
ground is more than 50 m from 3DEP's elevation is left out with a warning (the catalog places some
data wrongly). The result, `{collection: COG}` with a `table`, goes to `Map.addLayer` and
`Map.addTimeLapse` like any COG. `lidar.grid_points(points, transform, shape)` grids any points.

## Using georest from an MCP server

georest ships its own MCP server, `georest.mcp` (`pip install "georest[mcp]"`, then run
`georest-mcp`; it speaks MCP over stdio). Register it with a client the usual way, e.g. for
Claude Code:

```json
{"mcpServers": {"georest": {"command": "georest-mcp"}}}
```

It needs Python 3.10 or newer (the MCP Python SDK 2) and has 23 read-only tools, and no code
execution:

| Provider | Tools |
|---|---|
| Forest Service | `search_fia`, `describe_fia_grouping`, `fia_estimate`, `lcms_summary` |
| USGS | `water_sites`, `water_series`, `water_values`, `river_sites`, `elevation`, `earthquakes`, `sciencebase_search`, `sciencebase_files`, `water_quality` |
| ArcGIS | `edw_search`, `edw_layers`, `edw_query`, `portal_search`, `feature_service_query` |
| Cloud | `stac_collections`, `stac_search`, `stac_assets`, `source_coop_search` |
| Skills | `load_skill` (each skill is also a resource, `skill://<name>/SKILL.md`) |

Every tool returns every row it got, as JSON text (one copy: no tool declares an output
schema, so a result is not repeated as structured content). Where an API can return a great
deal, its own limit is a tool parameter and the result says when it stopped the fetch early;
`earthquakes` counts first and refuses a search larger than `max_events`. Failures come back
as results with `isError` set and `{"error": ..., "hint": ...}` as their text, so the model
reads what to change. Tools that take a URL accept only https addresses that
resolve to public IP addresses. The server's instructions carry the FIA rules: never an
estimate without its sampling error, never a row flagged `unreliable`, and totals from FIA,
not from adding rows.

To wrap georest in a server of your own, the library side of the contract:

- **Set the key once, at startup, and keep `api_key` out of every tool schema.** Read it
  from the server's secret store into `USGS_API_KEY` (or call `waterdata.set_api_key`) the
  way geeViz's server loads its `.env`. A tool parameter named `api_key` invites the model
  to ask users for keys and paste them into the conversation.
- **Bound results at the source, then return them whole.** Leave `max_items` finite and
  use `properties=` and `skip_geometry=True` (the series functions default to it), and relay
  `df.attrs["truncated"]` and `df.attrs["rate_limit"]` to the model verbatim so it can
  narrow a query or back off. `georest.mcp.server.records()` turns a DataFrame into
  JSON-safe rows (missing values as `null`).
- **Relay rate limits instead of waiting them out.** Catch `waterdata.RateLimitError` and
  surface `.retry_after`; the library never sleeps more than a few seconds inside a call.
- **Error messages are safe to return to the model.** A `RuntimeError` carries the request
  URL and the API's own `description` - never the key, which travels only as a header.
  esri tokens do travel in the query string, so `_http` replaces them with `REDACTED`
  in every error message.
- **Sign users in out-of-band, never through a tool.** Run `georest-login` once in a
  terminal (a browser SSO sign-in that saves a refresh token); the server picks the session
  up on its first request, or call `auth.restore()` at startup. Keep `token` out of every
  tool schema and never trigger `auth.login()` from inside a tool call. An error mentioning
  code 498/499 tells the user to run `georest-login` again. `auth.status()` is safe to
  expose; it never contains the token.

## Tests

`pip install -e ".[dev]"` first - this is a `src/` layout, so the package is not importable from the repository root without it. Then `python -m pytest`, or `python -m unittest discover -s tests -t .` for the stdlib runner; the tests are `unittest.TestCase` classes either way. Offline and deterministic by default; set `EDW_LIVE=1` to include tests that hit the real EDW server, `SERVICES_LIVE=1` for the `services.py` tests that hit public ArcGIS hosts, `USGS_LIVE=1` for the `waterdata` tests against api.waterdata.usgs.gov, and `STAC_LIVE=1` for the `cloud` tests against the STAC catalogs. See [tests/README.md](../tests/README.md).

`georest-check-themes` reports drift between the live catalog and the hand-curated `_SERVICE_THEMES` table in `usfs/edw.py` (`--emit` prints paste-ready entries).
