"""Opening what georest.cloud.stac finds, as georest sources: a scene's file,
several of its files as bands, or a set of scenes as a time series with one
mosaic per date. These sources go on a georest map and into the analysis
helpers like any COG.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import dataclasses
import re
import datetime as _dt
import math
import warnings
from typing import Any

from . import stac

#: formats found in catalogs that georest opens in a later release
LATER = {
}

#: Colors for classed collections whose metadata names classes but not colors.
#: Impact Observatory's own palette for its annual land use and land cover.
PALETTES = {
    "io-lulc-annual-v02": {1: "#419bdf", 2: "#397d49", 4: "#7a87c6", 5: "#e49635", 7: "#c4281b",
                           8: "#a59b8f", 9: "#a8ebff", 10: "#616161", 11: "#e3e2c3"},
    # MTBS's standard burn severity colors (as Earth Engine's MTBS images carry them)
    "mtbs": {1: "#006400", 2: "#7fffd4", 3: "#ffff00", 4: "#ff0000", 5: "#7fff00", 6: "#ffffff"},
}
#: for classes with no color anywhere: distinct, readable on imagery
FALLBACK = ["#1b9e77", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#e6ab02", "#a6761d", "#666666",
            "#1f78b4", "#b2df8a", "#fb9a99", "#cab2d6"]
_NO_DATA = {"no data", "nodata", "no_data", "not classified", "fill"}


def _get(row, key, default=None):
    try:
        v = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return default
    return v


def _where(row):
    """(catalog, collection, item or None) for a scene row, a collection row,
    or a STAC Item/Collection dict."""
    if isinstance(row, dict) and row.get("type") == "Feature":
        return _get(row, "catalog"), row.get("collection"), row.get("id")
    catalog = _get(row, "catalog")
    if catalog is None:
        raise ValueError("Open a row of stac.search, stac.collections or stac.find_collections "
                         "(it names its catalog).")
    collection = _get(row, "collection")
    if collection:
        return catalog, collection, _get(row, "id")
    return catalog, _get(row, "id"), None


def _collection_doc(catalog, collection):
    entry = stac._resolve(catalog)
    if stac._is_static(entry):
        return stac._static_collection(entry, collection)[0]
    import urllib.parse
    return stac.fetch_json(stac._join(entry["url"], "collections", urllib.parse.quote(collection, safe="")))


def _classes(collection, key, asset_raw, coll_doc):
    """{value: (name, color)} from STAC class metadata for this asset."""
    meta = {}
    for source in ((coll_doc.get("item_assets") or {}).get(key) or {}, asset_raw or {}):
        # STAC 1.1 keeps a band's classes in "bands" (1.0: "raster:bands" or the asset itself)
        bands = source.get("bands") or source.get("raster:bands") or []
        first = bands[0] if bands and isinstance(bands[0], dict) else {}
        for k in ("classification:classes", "file:values"):
            found = source.get(k) or first.get(k)
            if found:
                meta[k] = found
    palette = PALETTES.get(collection, {})
    out = {}
    for c in meta.get("classification:classes") or []:
        name = c.get("description") or c.get("name") or str(c.get("value"))
        if c.get("nodata") is True or str(name).strip().lower() in _NO_DATA:
            continue  # the classification extension marks the no-data value
        color = c.get("color_hint")
        out[int(c["value"])] = (name, f"#{color.lstrip('#').lower()}" if color else palette.get(int(c["value"])))
    for c in meta.get("file:values") or []:
        name = c.get("summary") or ""
        if str(name).strip().lower() in _NO_DATA:
            continue
        for v in c.get("values") or []:
            out[int(v)] = (name, palette.get(int(v)))
    for i, v in enumerate(sorted(out)):
        if not out[v][1]:
            out[v] = (out[v][0], FALLBACK[i % len(FALLBACK)])
    return out


def _linear(key, asset_raw, coll_doc):
    """(scale, offset) for a single-band file from its STAC metadata (1.0
    ``raster:bands``, 1.1 ``bands``; the item's own asset first, then the
    collection's item_assets), or (None, None)."""
    for source in (asset_raw or {}, (coll_doc.get("item_assets") or {}).get(key) or {}):
        bands = source.get("raster:bands") or source.get("bands") or []
        first = bands[0] if len(bands) == 1 and isinstance(bands[0], dict) else {}
        scale, offset = first.get("scale"), first.get("offset")
        if scale is not None or offset is not None:
            return scale, offset
    return None, None


def _band_names(key, coll_doc, count):
    """Band names for a multi-band file from its STAC metadata (eo:bands, or
    STAC 1.1 bands): the common name ("red", "nir") where there is one, else
    the name; None unless there is one distinct name per band."""
    meta = (coll_doc.get("item_assets") or {}).get(key) or {}
    listed = meta.get("eo:bands") or meta.get("bands") or []
    names = tuple(str(b.get("common_name") or b.get("eo:common_name") or b.get("name") or "")
                  for b in listed if isinstance(b, dict))
    if len(names) != count or count < 2 or not all(names) or len(set(names)) != count:
        return None
    return names


def _files_of(doc):
    """The assets table of a STAC Item or Collection dict."""
    import pandas as pd

    from ._formats import opens_as
    from ._static import absolute, self_url
    base = self_url(doc, "")
    rows = []
    for key, a in (doc.get("assets") or {}).items():
        href = absolute(a.get("href"), base) if base else a.get("href")
        rows.append({"key": key, "href": href, "type": a.get("type"), "opens_as": opens_as({**a, "href": href})})
    df = pd.DataFrame(rows, columns=["key", "href", "type", "opens_as"])
    df.attrs["assets"] = doc.get("assets") or {}
    df.attrs["properties"] = doc.get("properties") or {}
    return df


#: A file named by a catalog opens only from the web or a cloud bucket, so a
#: catalog cannot make georest read a local file or an internal address. Set
#: True for a catalog of your own that names local files.
ALLOW_LOCAL_FILES = False


def _check_href(key, href):
    """A file named by a catalog opens only from the web or a cloud bucket:
    never a local path, another GDAL /vsi path, or an internal address
    (unless ALLOW_LOCAL_FILES)."""
    from ._static import not_public
    text = str(href or "")
    if text.startswith(("s3://", "gs://")) or ALLOW_LOCAL_FILES:
        return
    why = not_public(text)
    if why:
        raise PermissionError(f"The catalog points {key} at {text}, which georest does not open from a catalog: "
                              f"{why}. Open the file directly (georest.cog.COGSource) if you trust it.")


def _open_one(catalog, collection, files, key, coll_doc):
    from ..cog import COGSource
    match = files[files["key"] == key]
    if not len(match):
        raise KeyError(f"No asset {key!r} here; the assets are {', '.join(map(str, files['key']))}.")
    a = match.iloc[0]
    kind = a["opens_as"]
    if kind in LATER:
        name, when = LATER[kind]
        raise NotImplementedError(f"{name} ({key}) opens in georest's {when}; for now its link is "
                                  f"{a['href']}.")
    href = a["href"]
    from ..multidim._open import is_netcdf_asset
    if kind == "zarr" or (kind == "raster" and is_netcdf_asset(href, a["type"])):
        # read in place by georest.multidim: a Collection when it has a time
        # (or other) dimension beyond x and y
        from ..multidim import open_multidim
        _check_href(key, href)
        return open_multidim(href)
    if kind == "copc":
        from ..lidar import LidarPoints
        _check_href(key, href)
        return LidarPoints(files={str(collection or key): [href]})
    if kind in ("pmtiles-raster", "pmtiles-vector"):
        return _open_pmtiles(catalog, collection, key, href)
    if kind in ("geoparquet", "flatgeobuf", "vector"):
        from ..vector import VectorSource
        _check_href(key, href)
        env = {} if catalog is None else stac.gdal_env_for(catalog, collection, href)
        return VectorSource(_vector_href(href, a["type"], kind), gdal_env=env or None)
    if kind not in ("cog", "raster"):
        raise ValueError(f"Asset {key!r} ({a['type']}) is not a raster georest opens.")
    _check_href(key, href)
    # a file that stores integers (hundredths of a degree) and says how to
    # read them only in the catalog
    scale, offset = _linear(key, (files.attrs.get("assets") or {}).get(key), coll_doc)
    if (files.attrs.get("properties") or {}).get("earthsearch:boa_offset_applied") is True:
        # Earth Search's Sentinel-2 L2A from baseline 04.00 on: the offset its
        # raster:bands lists was already taken off the file's numbers
        offset = None
    if catalog is None:
        src = COGSource(href, scale=scale, offset=offset)
    else:
        src = COGSource(href, gdal_env=stac.gdal_env_for(catalog, collection, href),
                        signer=stac.signer_for(catalog, collection, href), scale=scale, offset=offset)
    info = src.describe()
    names = _band_names(key, coll_doc, len(info.bands))
    if names and all(re.fullmatch(r"b\d+", b) for b in info.bands):
        src._info = info = dataclasses.replace(info, bands=names)
    if not info.classes:
        classes = _classes(collection, key, (files.attrs.get("assets") or {}).get(key), coll_doc)
        if classes:
            src._info = dataclasses.replace(info, classes={info.bands[0]: classes})
    return src


def _open_pmtiles(catalog, collection, key, href):
    """A PMTiles asset: a TileArchive for pictures, a VectorSource for vector
    tiles (what the archive's own header says, whatever the catalog says)."""
    from .. import tilearchive
    _check_href(key, href)
    options, signer, env = {}, None, {}
    if catalog is not None:
        env = stac.gdal_env_for(catalog, collection, href)
        if env.get("AWS_NO_SIGN_REQUEST") == "YES":
            options["anon"] = True
        if env.get("GDAL_HTTP_HEADERS"):
            lines = env["GDAL_HTTP_HEADERS"].splitlines()
            options["headers"] = dict(h.split(": ", 1) for h in lines if ": " in h)
        signer = stac.signer_for(catalog, collection, href)
    archive = tilearchive.PMTilesArchive(href, storage_options=options, signer=signer)
    if archive.info()["kind"] == "vector":
        from ..vector import VectorSource
        path = str(signer()[0]) if signer is not None else href
        return VectorSource(path, storage_options=options, gdal_env=env or None)
    return archive


def _vector_href(href, media_type, kind):
    """A vector asset's href, with the extension georest.vector reads it by
    when its media type, not its name, says what it is."""
    from ..vector import EXTENSIONS, _ext
    if _ext(str(href)) in EXTENSIONS:
        return href
    ext = {"geoparquet": ".parquet", "flatgeobuf": ".fgb"}.get(kind)
    if ext is None:
        t = str(media_type or "").lower()
        ext = ".gpkg" if "geopackage" in t else ".kml" if "kml" in t else ".zip" if "shapefile" in t else ".geojson"
    sep = "&" if "?" in str(href) else "?"
    return f"{href}{sep}georest_format={ext}" if ext else href


def open_asset(scene: Any, asset: Any = None):
    """A georest source for a scene's (or a collection's) file.

    Vector files (GeoParquet, FlatGeobuf, GeoPackage, ...) open as a
    ``georest.vector.VectorSource``; a PMTiles archive as a
    ``georest.tilearchive.PMTilesArchive`` (pictures, a tile layer on the
    map) or, for vector tiles, a ``VectorSource`` of its features; and
    lidar (COPC) as ``georest.lidar.LidarPoints`` (``lidar.rasters(files=...)``
    grids it). Zarr stores and NetCDF or HDF5
    files open with ``georest.multidim.open_multidim``, read in place: a
    Collection (one source per time step) when they have a time dimension.

    ``scene`` is a row of ``stac.search`` (a scene), or of ``stac.collections``
    or ``stac.find_collections`` (a collection's own files, as Portolan keeps
    them). ``asset`` names the file (``"visual"``), or a list of names stacks
    those files as the bands of one source (``["red", "nir"]``), read on the
    first one's grid. Without ``asset``, the first file that is a COG (else
    another raster, else a Zarr store).

    Signed catalogs (Planetary Computer) are signed, and re-signed while the
    source is in use; NASA's files read with ``EARTHDATA_TOKEN``. Class names
    and colors from the collection's STAC metadata become the legend when the
    file carries none.

    Example::

        from georest.cloud import open_asset, stac

        scenes = stac.search("earth-search", "sentinel-2-l2a",
                             bbox=(-105.2, 40.56, -105.06, 40.68), max_items=1)
        open_asset(scenes.iloc[0], ["red", "green", "blue"])
    """
    return _open(scene, asset, {})


def _open(scene, asset, docs):
    """open_asset, with ``docs`` caching collection documents across calls."""
    if isinstance(scene, dict) and scene.get("type") in ("Feature", "Collection") and not scene.get("catalog"):
        # a STAC Item or Collection dict from anywhere: its own links, unsigned
        catalog, collection = None, scene.get("collection") or scene.get("id")
        files = _files_of(scene)
        coll_doc = scene if scene.get("type") == "Collection" else {}
    else:
        catalog, collection, item = _where(scene)
        files = stac.assets(catalog, collection, item)
        key = (catalog, collection)
        if key not in docs:
            docs[key] = _collection_doc(catalog, collection)
        coll_doc = docs[key]
    if asset is None:
        for kind in ("cog", "raster", "zarr", "pmtiles-raster"):
            hit = files[files["opens_as"] == kind]
            if len(hit):
                asset = hit.iloc[0]["key"]
                break
        else:
            raise ValueError(f"No raster file georest opens here; the files are "
                             f"{', '.join(f'{k} ({o})' for k, o in zip(files['key'], files['opens_as']))}.")
    if isinstance(asset, (list, tuple)):
        from ..sources import StackSource
        return StackSource({k: _open_one(catalog, collection, files, k, coll_doc) for k in asset})
    return _open_one(catalog, collection, files, asset, coll_doc)


def _when(text):
    return _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


_FORMATS = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}


#: The share of an area a date must cover to count as all of it with cover=
#: (the footprint grid resolves about 1/200 of the area's width).
FULL_COVER = 0.999

#: Files to_collection opens at once.
OPEN_WORKERS = 8


def to_collection(scenes: Any, asset: Any = None, by: str = "day", *, cover: Any = None):
    """A time series of the scenes, as a georest ``Collection`` (a time lapse
    on the map, a series in the analysis helpers): scenes grouped by ``by``
    ("day", "month", "year", or "time" for each scene's own time), the
    groups in time order whatever order the scenes came in, and the scenes
    of one group mosaicked, least cloudy first.

    With ``cover`` (a ``[west, south, east, north]`` box or a GeoJSON polygon,
    Feature or FeatureCollection),
    only the groups whose scenes cover all of it are kept, judged from their
    footprints (see ``stac.coverage``); the others are dropped with a warning.

    Example::

        from georest.cloud import stac, to_collection

        scenes = stac.search("planetary-computer", "io-lulc-annual-v02",
                             bbox=(-105.2, 40.56, -105.06, 40.68))
        to_collection(scenes, by="year")
    """
    from ..sources import Collection, MosaicSource
    rows = [r for _, r in scenes.iterrows()] if hasattr(scenes, "iterrows") else list(scenes)
    if not rows:
        raise ValueError("No scenes to make a time series of.")
    from ._coverage import coverage, label_of
    groups: dict = {}
    for r in rows:
        t = _when(_get(r, "datetime"))
        groups.setdefault(label_of(_get(r, "datetime"), by), []).append((t, r))
    if cover is not None:
        cov = coverage(rows, cover, by)
        short = [f"{lb} ({100 * c:.0f}%)" for lb, c in cov.items() if c < FULL_COVER]
        if short:
            warnings.warn(f"Left out {len(short)} of {len(cov)} dates whose scenes do not cover the area: "
                          f"{', '.join(short)}.", UserWarning, stacklevel=2)
        groups = {lb: g for lb, g in groups.items() if cov[lb] >= FULL_COVER}
        if not groups:
            raise ValueError("No date's scenes cover the whole area; see stac.coverage for how much each covers.")
    order = []
    for label in sorted(groups, key=lambda lb: min(t for t, _ in groups[lb])):
        members = sorted(groups[label], key=lambda tr: (_get(tr[1], "cloud_cover") is None,
                                                         _get(tr[1], "cloud_cover") or 0.0))
        order.append((label, [r for _, r in members]))
    # each file is a few web requests: open them side by side, the collection
    # document fetched once (first, so the threads share it)
    from concurrent.futures import ThreadPoolExecutor
    docs: dict = {}
    first = order[0][1][0]
    if not (isinstance(first, dict) and first.get("type") in ("Feature", "Collection") and not first.get("catalog")):
        catalog, collection, _item = _where(first)
        docs[(catalog, collection)] = _collection_doc(catalog, collection)
    with ThreadPoolExecutor(max_workers=OPEN_WORKERS) as pool:
        opened = [(label, [pool.submit(_open, r, asset, docs) for r in rows]) for label, rows in order]
        out = []
        for label, futures in opened:
            sources = [f.result() for f in futures]
            out.append((label, sources[0] if len(sources) == 1 else MosaicSource(sources)))
    return Collection(out)
