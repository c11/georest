# Local processing to cloud storage, and reading it back in place

## Intent

The user's words: "for the broader concept of doing local processing and
then bridging that into ee, for georest, I'd like it to build out the
upload to gcs, s3, any restful storage location really and have some
examples that use that. kind of like was built for hrrr, but for more
than just hrrr. think examples that include getting lidar, doing some
local derivative processing, putting cloud ready in the cloud and
showing that in subsequent analysis and mapping."

Then: "just georest using cloud native viewing, querying etc in examples
for gcs, s3, etc. yes ee would be forced to gcs", and "don't make things
optional. this is foundational to what georest does."

Today only HRRR (`weather/hrrr.py`, class `Store`) and lidar (which
reuses it) write outside the machine, and only to `gs://` through
google-cloud-storage; `s3://` raises "not supported yet". This makes
"write it cloud-ready, put it anywhere, read it back in place" one
georest capability that every producer uses.

## Goals

- `georest.storage`, one place for "where outputs go":
  - `Store(out)`: a local folder or a URL prefix in any supported store,
    with `path(name)`, `exists(name)`, `put(local, name)`,
    `fetch(name, local)`, `list(prefix="")`, `url(name)` (the HTTPS URL
    when the object is public), and `gdal_path(name)` (the `/vsigs/`,
    `/vsis3/`, `/vsiaz/` or `/vsicurl/` path GDAL reads in place).
  - `upload(local, dest)` and `download(src, local)` for one file.
  - Stores: local folders, `gs://` (GCS), `s3://` (AWS S3 and
    S3-compatible stores: MinIO, Cloudflare R2, Wasabi, Ceph, through
    `endpoint_url`), `az://`/`abfs://` (Azure Blob), and `https://`
    (read; write by HTTP PUT for WebDAV-style and pre-signed URLs).
  - Credentials are each store's standard ones (gcloud application
    default credentials, AWS profiles and environment variables, Azure
    environment variables or CLI login); `storage_options=` passes
    anything else (an S3 `endpoint_url`, a profile, anonymous access).
- One `out=` everywhere: HRRR, WindNinja, lidar rasters, and the COG and
  vector writers take a `Store` or anything `Store` takes. HRRR's `s3://`
  refusal goes away. The HRRR examples keep working unchanged.
- Cloud-ready outputs:
  - rasters as COGs (exists: `georest.cog`);
  - vectors as GeoParquet (with bbox covering column) and FlatGeobuf;
    optionally PMTiles for large vector layers (writer from the formats
    release);
  - point clouds as COPC when a local LAS/LAZ is the product.
  This lifts the formats spec's non-goal "Writing vector formats".
- Reading back in place: everything written can be given straight to
  `Map.addLayer`, `addTimeLapse`, `open_asset`-style sources and the
  analysis helpers by its store URL (`gs://...`, `s3://...`). The local
  view server reads by range requests through GDAL (rasters) and
  fsspec (GeoParquet, FlatGeobuf, Zarr), using the same credentials the
  writer used. Query and Chart area work on them as on local files.
- Earth Engine: only from `gs://`. geeViz's Map, given a georest
  `gs://` COG, loads it with `ee.Image.loadGeoTIFF`; given an `s3://` or
  other store URL for an Earth Engine layer, it says Earth Engine reads
  only Cloud Storage. georest itself keeps no core Earth Engine
  dependency.
- Examples, in a new `examples/cloud_storage_examples.ipynb` and in the
  lidar notebook:
  - **lidar to the cloud and back**: 3DEP COPC over an area, local
    derivatives (canopy height model, tree crowns as polygons, canopy
    cover by stand), written as a COG and GeoParquet to a store, then
    mapped, queried and charted from the store, and compared over two
    acquisitions;
  - **the same outputs to GCS, S3 and an S3-compatible store**, showing
    that the code changes only in `out=`;
  - **into Earth Engine**: the GCS copy loaded in geeViz and combined with
    an Earth Engine dataset;
  - **HRRR** pointed at S3 as well as GCS.
  The store for each example comes from an environment variable
  (`GEOREST_GCS`, `GEOREST_S3`, ...) with a local folder as the default,
  so the notebook runs anywhere and shows the cloud path when one is set.

## Non-goals

- Managing buckets: creating buckets, setting ACLs or lifecycle rules,
  making objects public. The docs say how; georest does not do it.
- Syncing or versioning; resumable uploads beyond what the libraries do.
- Serving files to the public from the user's machine.
- A browser-only reader for saved pages (a saved page bakes tiles, as
  today).

## Anti-goals

- No half-written objects under the final name (the HRRR rule): local
  writes go through a `.part` file; cloud writes upload whole objects.
- No silent credential surprises: a failed read or write names the store,
  the object, and which credential source was tried, and says how to set
  one. Anonymous access is tried for reads only when no credentials are
  found.
- No new optional extras: the storage libraries are core dependencies
  (the user's decision).
- Never truncate listings or outputs.

## Constraints

- fsspec with gcsfs, s3fs and adlfs (the user chose this over obstore
  and over one library per provider): Zarr, xarray, pyarrow and geopandas
  read fsspec URLs, so the formats work reads from the same stores with
  no second storage layer.
- GDAL reads the same objects in place (`/vsigs/`, `/vsis3/`,
  `/vsiaz/`); the credentials fsspec resolved are handed to GDAL
  (`gdal_env`), so a private bucket draws on the map with the same login
  that wrote to it.
- Existing HRRR and lidar caches keep their layout and names (cache keys
  unchanged), so nothing written before is rewritten.
- Live cloud tests are opt-in by environment variable; offline tests use
  fsspec's memory and local stores and a local S3 stand-in (moto server).
- georest conventions as in the other specs.

## Approaches

1. **fsspec and its store plugins (chosen).** One API for every store;
   the readers in the formats work already speak it.
2. obstore: fast and small, but Zarr and xarray do not read through it,
   so a second layer would be needed for reading.
3. One library per provider (google-cloud-storage, boto3, azure SDK), as
   HRRR does today: three code paths, plus one per new provider.

## Left to the builder

- Whether `Store` stays a class or becomes functions over `fsspec`
  filesystems, as long as HRRR's current `Store` callers keep working.
- How GDAL is given each store's credentials (environment variables per
  read, `rasterio.Env` options, or a short-lived token).
- Which S3-compatible stand-in the offline tests run against.
