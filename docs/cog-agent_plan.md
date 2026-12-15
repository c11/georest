# Plan: S3 COGs usable by geeViz_Agent

Written 2026-11-20 on branch `feat/cloud-stac`. Status: **plan only, nothing built.** It comes from
reading code in `georest`, `geeViz`, `geeViz_Agent` and `DevSeed/veda-backend`; nothing was run. The
GDAL sandbox risk (section 5) and the eoAPI details are unverified and marked as such.

Read with [cloud-stac-plan.md](cloud-stac-plan.md), which covers the STAC work this builds on.

## 1. Goal and terms

Goal: a person chatting with geeViz_Agent can point at a COG in S3, see it on the map, and ask what
it contains and what its values are over a place.

- **COG (Cloud Optimized GeoTIFF):** a GeoTIFF laid out so a client can fetch just the part it needs
  over HTTP, instead of the whole file.
- **S3:** Amazon's object storage. A COG there has an `s3://bucket/key` address and, if public, an
  HTTPS address too. *Requester-pays* buckets bill the reader, so they need credentials.
- **STAC (SpatioTemporal Asset Catalog):** the standard cloud-hosted imagery catalogs use to list
  scenes (called *items*) and their files (*assets*). georest's `stac` module is a client for it.
- **geeViz_Agent:** the multi-tenant chat agent (FastAPI and Google ADK). A *tenant* is one
  customer configuration, such as askterra, in `tenants/<slug>/tenant.yaml`.
- **MCP (Model Context Protocol):** the standard for offering tools to a model. geeViz runs an MCP
  server; its `run_code` sandbox is where model-written Python runs.
- **XYZ tiles:** a map layer served as small images addressed by zoom, x and y.
- **TiTiler:** Development Seed's open-source server that turns a COG into XYZ tiles and also gives
  metadata, point values and statistics over HTTP. **rio-tiler** is the library inside it.
  **rio-cogeo** validates and creates COGs. These exist already; we don't rebuild them.
- **eoAPI:** Development Seed's server stack: **pgSTAC** (a PostgreSQL schema that stores and
  searches STAC items), **stac-fastapi-pgstac** (a STAC API over it), **titiler-pgstac** (tiles,
  statistics and mosaics from those items), **tipg** (vector data from PostGIS, the PostgreSQL
  spatial extension) and **eoapi-cdk** (AWS deployment). `DevSeed/veda-backend` is a non-forked copy
  of the eoAPI demo.
- **GDAL:** the C library underneath rasterio that does the actual raster reading.

## 2. What exists today

- **georest `cloud`:** a STAC client (`catalogs`, `collections`, `search`, `assets`, `footprints`,
  `sign`) plus three MCP tools. It returns links and metadata only; the earlier decision was "never
  read pixels." It does not translate `s3://` to HTTPS or read credentials.
- **geeViz `Map.addTileLayer(url_template, ...)`** (`geeView.py:1485`) draws any XYZ tile URL, with
  legend support. So a COG on the map only needs a tile URL.
- **The `run_code` sandbox blocks HTTP libraries** (`requests`, `urllib`, `socket` and others) and
  tells the model to use "domain wrappers" such as georest. New capability must arrive as a georest
  function or an MCP tool.
- **geeViz_Agent writes COGs on export** (`exports/postprocess.py`, rasterio) but reads none. It
  deploys to GCP (Cloud Run, Cloud SQL, GCS), so S3 means cross-cloud traffic.
- **Non-Earth-Engine layers:** the tile layer is not an Earth Engine image, so paths that assume
  one (`map_control` at `server.py:5083`, click-to-inspect, session save) need checking.

## 3. Compared with eoAPI

eoAPI is server infrastructure; georest is a client library. They complement each other, and an
eoAPI deployment is just another STAC catalog for georest to query.

| Need | eoAPI / TiTiler already offers | Decision |
|---|---|---|
| COG metadata, point value, statistics over a GeoJSON area | TiTiler `/cog/info`, `/cog/point`, `/cog/statistics` | Don't reimplement. georest is a thin client. |
| Tile URL for a COG | TiTiler `/cog/tilejson.json` | Call it; never hand-build URLs. |
| Map a STAC scene | titiler-pgstac item tiles (eoAPI catalogs); TiTiler `/stac` given an item URL (others) | Replaces a custom STAC-to-COG bridge. Earth Search scenes become mappable. |
| Register your own COGs as STAC items | rio-stac builds an item, pypgstac loads it | Out of scope: ingestion. Document only. |
| Mosaic many scenes | titiler-pgstac `/searches/register` | Needs your own pgSTAC. Skip unless deployed. |
| `s3://` to HTTPS, access mode, plain-language fixes | nothing | **georest adds this.** |
| Agent-sized, flat results with a pixel budget | nothing; TiTiler returns large raw JSON | **georest adds this.** |
| Perimeter-based stats (EDW fire perimeter to stats) | nothing | **georest adds this.** |
| Registry of known catalogs and buckets | VEDA runs a public eoAPI (believed at openveda.cloud; verify) | Add eoAPIs as registry entries. |

## 4. Where the compute should run

Run TiTiler next to the data, in the same AWS region as the buckets (a Lambda via eoapi-cdk, or the
plain `titiler` Docker image).

- Tiles go from AWS straight to the browser and never cross into GCP.
- Statistics run at TiTiler too, so only small JSON crosses clouds. An agent-side read would pull raw
  bytes across clouds and pay egress.
- That server is the only holder of AWS credentials (prefer workload identity federation, which is
  keyless, over stored keys). The browser and the agent never see a credential.
- geeViz_Agent stays on Cloud Run; only the tile and statistics service lives in AWS.
- If a searchable catalog of your own COGs is wanted later, run pgSTAC. The agent's Cloud SQL might
  host it if it supports the needed extensions (verify); otherwise deploy the eoAPI stack.

## 5. Security: do this first

rasterio is not in the sandbox's blocked-module list (`geeViz/mcp/server.py`, `_BLOCKED_MODULES`) and
is already in geeViz_Agent's requirements. GDAL does its network reads in C, so it may bypass the
Python audit hook that blocks sockets. **To verify:** whether
`rasterio.open("/vsicurl/http://169.254.169.254/...")` from `run_code` reaches the cloud metadata
service (which serves the runtime's service-account token). If it does, block rasterio and GDAL
path-style opens in the sandbox regardless of this feature.

For the new code: run every href through `public_https_url` (rejects private addresses and non-HTTPS),
refuse redirects to private addresses, and take credentials from the environment only, never from
arguments or tool schemas.

## 6. Dependency policy change

The "zero third-party runtime dependencies" rule is stated in `pyproject.toml`, `CONTRIBUTING.md`
(already stale: pandas is core) and enforced by `tests/test_packaging.py:208`.

**Recommendation: allow dependencies in a new `cloud` extra, not in core.** geeViz declares georest as
a core dependency, so anything in core installs into every geeViz install, and rasterio and GDAL
wheels are heavy. The agent image opts in with `georest[cloud]`, and a missing extra raises a clear
"install georest[cloud]" error. Update the three places above and the packaging test to name the
allowed extras.

| Package | Use | Verdict |
|---|---|---|
| `obstore` | List a bucket, requester-pays, credentials from the environment (`cog.list`) | Yes |
| `rio-cogeo` | `cog.validate(href)` | Yes, small |
| `rio-tiler` | Optional in-process reader for notebook users with no TiTiler | Later, optional |
| `pystac-client` / `pystac` | Typed items for Python users | Optional. **Keep the current search transport**: it handles NASA's 50-item pages, `truncated`, and geometry cleanup, and is tested. |

The TiTiler client needs no new dependency; it uses the existing HTTP helper. Before pinning, check
that versions support Python 3.9 (the repo floor) and widen geeViz's georest bound (`<0.4` today).

Scope note: this reopens the "never read pixels" decision. Proposed narrow form: headers and
budgeted samples only, via a TiTiler, behind the extra.

## 7. What to build

### georest (`georest.cloud.cog`)

1. `cog.locate(href)`: `s3://` or HTTPS in; HTTPS URL, access mode (open, requester-pays,
   credentialed) and a plain-language fix on failure out. A small bucket registry can carry the mode.
2. `cog.info`, `cog.stats`, `cog.point`, `cog.tiles`: clients of a TiTiler (URL from the
   `TITILER_URL` environment variable). Flat, small results; a pixel budget that refuses oversized
   windows; errors that say what to change; `stats` accepts the same EDW perimeter route as
   `stac_search`. `tiles` returns the template, bounds, min/max and a legend.
3. `stac.tiles(item)`: the item's own tile link on an eoAPI, TiTiler `/stac` otherwise.
4. Registry entries for eoAPI deployments.
5. Later: `cog.list` (obstore), `cog.validate` (rio-cogeo).
6. MCP tools `cog_info`, `cog_stats` (includes point lookup), `cog_tiles`: metadata and small tables
   only, never signed links.

### geeViz

1. Wrappers for the three tools in `mcp/server.py`, thin over georest, plus a COG section in
   `mcp/agent-instructions.md` (what to do with an `s3://` link; call `cog_info` first).
2. `Map.addCOG(href, bands=..., name=...)`: calls `cog.tiles`, then `addTileLayer`, sets the legend
   and centers on the bounds.
3. Check what `map_control`, session save and shared maps do with a tile layer; click-to-inspect
   would use `cog.point`.
4. Optional, only if requested: copy to GCS so Earth Engine can ingest it (Earth Engine reads GCS, not
   S3). Cross-cloud and billed for egress.

### geeViz_Agent

1. Deploy TiTiler in AWS next to the data (section 4).
2. Tenant entries: tool names in tiers and the picker, off by default if prompt cost matters.
3. Add the new tool names and result keys to the "Stable surface" list.

## 8. Order of work

1. Sandbox GDAL test (section 5).
2. Decide the TiTiler deployment (section 9).
3. Dependency policy change and the `cloud` extra.
4. `cog.locate`, `info`, `tiles`, `stats` as TiTiler clients, with the pixel budget.
5. `stac.tiles`, then eoAPI registry entries.
6. MCP tools, geeViz wrappers, `Map.addCOG`, tenant entries.
7. `cog.list` and `cog.validate`, if wanted.

Steps 3 to 6 follow the existing order in the STAC plan: finish step 5, merge and release georest,
widen geeViz's bound, then the wrappers and tenant entries.

## 9. Open questions

1. Are the buckets in AWS S3, and in which region? That decides where TiTiler runs. Recommended: AWS,
   same region.
2. A searchable catalog of your own COGs (needs pgSTAC), or direct links only (TiTiler alone)?
3. Is an extra acceptable instead of core? Core would add the GDAL weight to every geeViz install.
4. Which tenant is this for? askterra is worldwide and bbox-based; the forestry tenants suit
   perimeter-based stats.
5. Public or private buckets, and who owns them? Public makes TiTiler simple; private needs the
   credential design in section 4.
