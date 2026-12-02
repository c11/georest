"""Writing COGs, with class metadata stored the way Earth Engine images carry
it, so a file draws with its legend automatically.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import json

import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rio_cogeo.cogeo import cog_translate
from rio_cogeo.profiles import cog_profiles

BLOCKSIZE = 256


def _profile(**extra):
    p = dict(cog_profiles.get("deflate"))
    p.update(blockxsize=BLOCKSIZE, blockysize=BLOCKSIZE)
    p.update(extra)
    return p


def _class_tags(classes) -> dict:
    tags = {}
    for band, cls in (classes or {}).items():
        values = sorted(int(v) for v in cls)
        tags[f"{band}_class_values"] = json.dumps(values)
        tags[f"{band}_class_names"] = json.dumps([cls[v][0] for v in values])
        tags[f"{band}_class_palette"] = json.dumps([str(cls[v][1]).lstrip("#").lower() for v in values])
    return tags


def write_cog(array, path, transform, crs, band_names=None, nodata=None, classes=None) -> str:
    """Write ``array`` (bands, rows, cols; or rows, cols) as a COG at ``path``.

    DEFLATE, 256 px internal tiles and overviews (nearest for integer data,
    average for floats). ``band_names`` become the band descriptions
    (default b1, b2, ...). ``classes`` is ``{band: {value: (name, "#hex")}}``,
    written as the tags ``<band>_class_values``, ``_class_names`` and
    ``_class_palette`` (JSON lists), as Earth Engine images carry them.

        >>> write_cog(landcover, "lc.tif", transform, "EPSG:5070", band_names=["landcover"], nodata=0,
        ...           classes={"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}})
        'lc.tif'
    """
    arr = np.asarray(array)
    if arr.ndim == 2:
        arr = arr[None]
    count = arr.shape[0]
    names = list(band_names) if band_names is not None else [f"b{i + 1}" for i in range(count)]
    if len(names) != count:
        raise ValueError(f"band_names has {len(names)} names for {count} bands.")
    profile = {"driver": "GTiff", "dtype": arr.dtype.name, "count": count, "height": arr.shape[1],
               "width": arr.shape[2], "crs": crs, "transform": transform, "nodata": nodata,
               # bands are data: GDAL would otherwise take 3 or 4 byte bands as RGB(A), and a 4th as alpha
               "photometric": "MINISBLACK"}
    resampling = "nearest" if np.issubdtype(arr.dtype, np.integer) or classes else "average"
    with MemoryFile() as mem:
        with mem.open(**profile) as ds:
            ds.write(arr)
            ds.colorinterp = [rasterio.enums.ColorInterp.gray] + [rasterio.enums.ColorInterp.undefined] * (count - 1)
            for i, n in enumerate(names, start=1):
                ds.set_band_description(i, n)
            ds.update_tags(**_class_tags(classes))
        with mem.open() as src:
            cog_translate(src, str(path), _profile(), quiet=True, overview_resampling=resampling,
                          in_memory=True)
    return str(path)


def read_classes(dataset) -> dict:
    """``{band: {value: (name, "#hex")}}`` from a dataset's class tags."""
    tags = dataset.tags()
    out = {}
    names = [d or f"b{i + 1}" for i, d in enumerate(dataset.descriptions)]
    for band in names:
        raw = tags.get(f"{band}_class_values")
        if not raw:
            continue
        values = json.loads(raw)
        labels = json.loads(tags.get(f"{band}_class_names") or "[]")
        palette = json.loads(tags.get(f"{band}_class_palette") or "[]")
        out[band] = {int(v): (labels[i] if i < len(labels) else str(v),
                              "#" + str(palette[i]).lstrip("#").lower() if i < len(palette) else "#808080")
                     for i, v in enumerate(values)}
    return out


def to_cog(src, dst, **profile) -> str:
    """Convert any raster GDAL reads (local or remote) to a COG at ``dst``,
    keeping its tags and band descriptions. ``profile`` overrides the
    creation options (DEFLATE, 256 px tiles)."""
    with rasterio.open(str(src)) as ds:
        integer = np.issubdtype(np.dtype(ds.dtypes[0]), np.integer)
        cog_translate(ds, str(dst), _profile(**profile), quiet=True,
                      overview_resampling="nearest" if integer else "average")
    return str(dst)
