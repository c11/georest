# Plan: search the Portolan registry from georest.cloud

Written 2026-11-20 on branch `feat/cloud-stac`. Nothing in this plan is implemented yet.

## Context

**Portolan** is an open specification for publishing geospatial data as plain files in a
storage bucket the publisher owns, with no server or database. A Portolan catalog is a static
**STAC** (SpatioTemporal Asset Catalog, the standard for describing geospatial data) catalog:
a tree of JSON files (`catalog.json`, then one `collection.json` per dataset) that point at
data files such as GeoParquet tables (columnar vector data) and COGs (Cloud Optimized
GeoTIFFs, rasters that can be read in pieces over https).

The **Portolan registry** (github.com/portolan-sdi/portolan-registry) is the public list of
such catalogs, so people can find them in one place.

`georest.cloud` already has `stac` (searches live STAC APIs) and `sourcecoop` (searches
Source Cooperative's dataset catalog, added earlier in this branch; see
`src/georest/cloud/sourcecoop.py`). This plan adds the same kind of search for the Portolan
registry.

## What the registry publishes (checked live, 2026-11-20)

- `https://registry.portolan-sdi.org/v0.1/catalogs.json`: a STAC catalog, 255 KB, 98 `child`
  links, one per registered catalog. Plain JSON, so no new dependency. Each link has `title`,
  `href` (the catalog's root `catalog.json`), `bbox` (west, south, east, north in degrees),
  and `portolan_registry:*` fields: `id`, `status` (valid, stale or removed), `api_type`
  ("static"), `kind` (for example mirror), `producers`, `host`, `licenses`,
  `collection_count`, `feature_count`, `total_size_bytes`, `temporal_extent`, `stac_valid`,
  `deprecated`, `superseded_by`, `coverage`.
- `v0.1/collections.parquet` (9.6 MB, experimental): one row per collection across all
  catalogs. Reading it needs pyarrow, and the registry README says its layout may change.
  Out of scope for the first version.
- Files live under a versioned directory (`v0.1/`). A breaking release makes every URL under
  the old directory return 404, so the module names the line in one constant and its error
  message says so.
- A catalog's root `catalog.json` links to its collections with `rel: "child"` and relative
  hrefs (for example `./indirizzi/collection.json`), checked on the `anncsu` catalog.

## Key design fact

Portolan catalogs are static STAC (`api_type: static`): files, with no `/search` endpoint.
`stac.search` and `stac.collections` call `<root>/collections` on a STAC API, so they cannot
use these catalogs. The registry therefore does **not** go in `catalogs.py` (the registry of
STAC APIs); it gets its own module, parallel to `sourcecoop.py`.

## Changes

1. **`src/georest/cloud/portolan.py`** (Apache header, `from __future__ import annotations`;
   reuse `_http._request` / `fetch_json` and `_frames.frame` / `check_bbox`):
   - `search(query="", *, bbox=None, include_unhealthy=False, max_items=50, refresh=False)`:
     downloads `catalogs.json` once per session (module-level cache, as in
     `sourcecoop._load`), keeps the `child` links, drops `deprecated` ones, and drops
     `stale` / `removed` ones unless `include_unhealthy`. Every word of `query` must appear in
     the title, id, producers, host or licence. `bbox` keeps catalogs whose box overlaps.
     Returns a DataFrame: `id, title, kind, producers, host, licenses, collections, features,
     size_mb, start, end, west, south, east, north, status, stac_valid, catalog_url`, with
     `df.attrs["total"]`.
   - `collections(catalog, query="", max_items=200)`: second step. `catalog` is a registry id
     or a root `catalog.json` URL. Fetch that file, follow its `child` links one level to each
     collection JSON, and return `id, title, summary, license, start, end, west, south, east,
     north, assets_href`. This lets a user go from "which catalog" to "which dataset" without
     the parquet file. Only public https links are followed.
   - Docstrings define Portolan, the registry, static STAC, GeoParquet and COG on first use,
     and each public function has an `Example::` section.
2. **`src/georest/cloud/__init__.py`**: import and export `portolan`, add a Modules entry.
3. **`src/georest/mcp/server.py`** (the MCP server, which exposes georest functions as tools
   an AI agent can call): add `portolan_search(query, bbox, max_items)` and
   `portolan_collections(catalog, query, max_items)`. The second guards its URL argument with
   the existing `public_https_url`, as `_stac_catalog` does. Add two sentences to
   `INSTRUCTIONS` saying these return catalogs and datasets with links, and that `stac_search`
   does not apply to them. Update `EXPECTED` in `tests/test_mcp_server.py` and extend the
   URL-guard test.
4. **Tests**
   - `tests/test_portolan.py`, offline (patch `_request` / `fetch_json`): word and bbox
     filtering; status and deprecated filtering; one download per session; a 404 on a retired
     `vN.M` line gives a message naming the constant; `collections` follows child links and
     respects `max_items`; non-https hrefs are refused.
   - A live test in the style of `tests/test_live_stac.py`, behind `STAC_LIVE`: the registry
     URL still returns a Catalog with children.
5. **Docs**: CHANGELOG entry under Unreleased (no version bump), README module-table row,
   `docs/api.md` entry.
6. **Optional one-liner**: in `stac.catalogs()` docs, note that Source Cooperative and
   Portolan are searched with their own modules because neither is a STAC API.

## Open choices (defaults in bold)

- Collection-level search: **walk the static `catalog.json` files (standard library only,
  slower per catalog)** versus `collections.parquet` through an optional pyarrow extra (one
  query, but an experimental layout and a 9.6 MB download). The parquet path can be added
  later.
- Registry line: **pin `v0.1`**; do not read `next/` (unreleased, can break at any time).
- Bounding-box overlap test: **move it from `sourcecoop.py` into `_frames.py`** so both
  modules share it.

## Verification

- Create the test virtual environment outside the repo and install the `mcp` extra (otherwise
  the MCP tests skip and look like a pass), then `python -m pytest tests -q`. Expected
  failures that exist before this work: the `guide_fire_imagery.ipynb` notebook-guide checks,
  and `test_every_module_has_a_consistent_header` for `stac.py` (its copyright line was
  changed outside this plan).
- `ruff check .`
- Live check: `portolan.search("parcels")`, `portolan.search("", bbox=<Montana>)`, then
  `portolan.collections("anncsu")`; confirm the MCP server lists the two new tools.
- Commit only when asked; commit message prefix `cloud:`.

## Traps already found

- A STAC Browser link (`https://browser.portolan-sdi.org/#/external/...`) contains `#`, and a
  server never receives the part after it. Use the catalog's own `catalog.json` URL.
- `portolan_registry:stac_valid` can be `false` for a catalog that is still listed `valid`;
  surface both columns rather than filtering on `stac_valid`.

## Later work: piping Portolan metadata into other tools

Not part of the first version. These are hand-offs that the registry's published files make
possible, noted so a later session can pick them up. Items marked (checked) were read from
the live registry on 2026-11-20; the rest are ideas to confirm first.

- **Coverage files** (checked): each catalog row has `portolan_registry:coverage`, a URL such
  as `https://registry.portolan-sdi.org/v0.1/coverage/anncsu.json`, listing the bounding boxes
  of that catalog's collections. `coverage/index.json` indexes them all. A catalog's single
  `bbox` can be a large rectangle over mostly empty land; the coverage boxes give a tighter
  place filter. Idea: `search(..., bbox=)` uses the coverage boxes (one extra download, cached)
  when `precise=True`.
- **`catalogs.parquet`** (README says it exists, GeoParquet 1.1, one row per catalog, geometry
  holds the collection boxes): the same data as `catalogs.json`, for readers that already use
  pyarrow or DuckDB. Not needed while `catalogs.json` is 255 KB.
- **`collections.parquet`** (checked: 9.6 MB, experimental): one row per catalog and per
  collection, with the extra column `portolan_registry:id` for joining back to a catalog.
  Would replace the child-link walk in `collections()` with one query. Needs pyarrow as an
  optional extra, and its layout may change, so read the catalog JSON when it is missing.
- **Footprints for mapping**: `stac.footprints(scenes)` turns scene rows into GeoJSON. A
  matching `portolan.footprints(df)` could turn search rows (or coverage boxes) into GeoJSON,
  so `examples/stac_to_geeviz_map.py` style maps can show where registered catalogs have data.
- **Hand-off to readers**: a `collections()` row's `assets_href` points at GeoParquet or COG
  files over plain https. Reading them stays with the caller's own pyarrow, DuckDB or
  rasterio, as with the rest of `georest.cloud`; add a short guide showing the hand-off.
- **Overlap with Source Cooperative**: some Portolan catalogs are hosted on Source
  Cooperative (the Dutch government catalog at `source.coop/cholmes/portolan-nl` is one). A
  `sourcecoop.search` hit may therefore also be a Portolan catalog, and a registry row's
  `href` may sit on `data.source.coop`. Idea: add a `portolan_id` column to
  `sourcecoop.search` results when a hit's `data_url` matches a registry `catalog_url`, and
  de-duplicate in any combined search.
- **Staleness signals to pass on**: `portolan_registry:last_validated`, `stale_since`,
  `failure_reason`, `superseded_by` and `deprecated_reason` are in each row. Idea: expose
  `last_validated` and `superseded_by` as columns so an agent can prefer the current catalog.
- **A combined `find_data(query, bbox)`**: one call that searches STAC catalogs'
  collections, Source Cooperative and the Portolan registry and returns one table with a
  `source` column. Only worth building once all three modules exist and their columns line up.
- **MCP**: if a combined search is built, expose it as one tool rather than three, to keep the
  tool list short for the agent.
