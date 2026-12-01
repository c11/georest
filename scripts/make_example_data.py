"""Write the real example clips to examples/data/raster, with SOURCES.md and
manifest.json beside them. A maintainer's script: it reads public data over
the network (Planetary Computer, Earth Search, NOAA's HRRR on AWS).

Each dataset is found with georest.cloud.stac and opened with
georest.cloud.open_asset, except HRRR, which no STAC catalog lists: it is
fetched directly and decoded with geeViz.hrrr (geeViz must be importable).

    python scripts/make_example_data.py

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
import calendar
import datetime as dt
import json
import math
import os
import pathlib
import shutil
import tempfile

import numpy as np
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from georest.cloud import open_asset, stac
from georest.cog import write_cog
from georest.sources import MosaicSource

OUT = pathlib.Path(__file__).resolve().parents[1] / "examples" / "data" / "raster"
#: west of Fort Collins, Colorado: the foothills, Horsetooth Reservoir and the town's edge
BOX = (-105.20, 40.56, -105.06, 40.68)
CRS = "EPSG:5070"
#: the Front Range around the Marshall Fire, for HRRR's 3 km wind
WIND_BOX = (-105.80, 39.60, -104.80, 40.40)
WIND_HOURS = ("2021-12-30T18:00", "2021-12-31T00:00")
SCL_BAD = (0, 1, 3, 8, 9, 10)  # no data, saturated, cloud shadow, cloud medium/high, cirrus


def grid(res):
    """(bounds, width, height) in EPSG:5070 snapped to 30 m, at ``res`` m."""
    w, s, e, n = transform_bounds("EPSG:4326", CRS, *BOX, densify_pts=21)
    w, s = math.floor(w / 30) * 30, math.floor(s / 30) * 30
    e, n = math.ceil(e / 30) * 30, math.ceil(n / 30) * 30
    return (w, s, e, n), int((e - w) / res), int((n - s) / res)


def read(src, res, bands=None):
    b, width, height = grid(res)
    data = src.read_part(b, CRS, width, height, bands)
    return data, from_origin(b[0], b[3], res, res)


def mosaic(rows, asset):
    """The scenes of one date, least cloudy first, as one source."""
    rows = sorted(rows, key=lambda r: r["cloud_cover"] if r["cloud_cover"] == r["cloud_cover"] else 999)
    srcs = [open_asset(r, asset) for r in rows]
    return srcs[0] if len(srcs) == 1 else MosaicSource(srcs)


def landcover(sources):
    df = stac.search("planetary-computer", "io-lulc-annual-v02", bbox=BOX, newest_first=False)
    files = {}
    for _, r in df.iterrows():
        year = r["datetime"][:4]
        src = open_asset(r)
        data, t = read(src, 10)
        band = src.describe().bands[0]
        classes = {"landcover": src.describe().classes[band]}
        a = np.where(np.ma.getmaskarray(data[0]), 0, np.asarray(data[0].data)).astype("uint8")
        p = OUT / f"landcover_{year}.tif"
        write_cog(a[None], p, t, CRS, band_names=["landcover"], nodata=0, classes=classes)
        files[year] = p.name
        sources.append(("landcover", p.name, "Planetary Computer", "io-lulc-annual-v02", r["id"], r["datetime"], None))
    return files


def best_date(month):
    last = calendar.monthrange(2024, month)[1]
    when = f"2024-{month:02d}-01/2024-{month:02d}-{last}"
    for cloud in (40, 80):
        df = stac.search("earth-search", "sentinel-2-l2a", bbox=BOX, datetime=when, max_cloud_cover=cloud,
                         max_items=200)
        if len(df):
            break
    # The date whose scenes' footprints (Earth Search's item geometry is the
    # outline of valid data) cover the most of the box, then the least cloudy:
    # the box can sit at a swath's edge, where a scene holds a sliver of it.
    from shapely.geometry import box, shape
    from shapely.ops import unary_union
    area = box(*BOX)
    df["day"] = df["datetime"].str[:10]
    best = None
    for day, group in df.groupby("day"):
        cover = unary_union([shape(g) for g in group["geometry"]]).intersection(area).area / area.area
        key = (round(cover, 2), -float(group["cloud_cover"].max()))
        if best is None or key > best[0]:
            best = (key, day)
    (cover, _), day = best
    if cover < 0.99:
        print(f"2024-{month:02d}: the best date, {day}, covers {cover:.0%} of the box")
    return [r for _, r in df[df["day"] == day].iterrows()], day


def ndvi_and_color(sources):
    ndvi_files, color = {}, None
    for month in range(1, 13):
        rows, day = best_date(month)
        src = mosaic(rows, ["red", "nir", "scl"])
        data, t = read(src, 30)
        # NDVI is a ratio, so the 0.0001 scale cancels. Earth Search's metadata
        # gives an offset of -0.1, but these files hold no +1000 offset (clear
        # water reads about 300 in red, 0.03 reflectance), so none is applied.
        red = np.asarray(data[0].data, "float64")
        nir = np.asarray(data[1].data, "float64")
        bad = np.ma.getmaskarray(data[0]) | np.ma.getmaskarray(data[1]) | np.isin(np.asarray(data[2].data), SCL_BAD)
        bad |= (red <= 0) | (nir <= 0)
        with np.errstate(divide="ignore", invalid="ignore"):
            v = (nir - red) / (nir + red)
        v = np.where(bad | ~np.isfinite(v), -9999, np.round(v, 3)).astype("float32")
        p = OUT / f"ndvi_2024_{month:02d}.tif"
        write_cog(v[None], p, t, CRS, band_names=["ndvi"], nodata=-9999)
        ndvi_files[f"2024-{month:02d}"] = p.name
        clouds = ", ".join(f"{r['id']} ({r['cloud_cover']:.1f}% cloud)" for r in rows)
        valid = 100.0 * float((~bad).mean())
        sources.append(("ndvi", p.name, "Earth Search", "sentinel-2-l2a", clouds, day, f"{valid:.0f}% of pixels valid"))
        if month == 7:
            vis = mosaic(rows, "visual")
            rgb, t20 = read(vis, 20)
            rgb = rgb[:3]
            a = np.where(np.ma.getmaskarray(rgb), 0, np.asarray(rgb.data)).astype("uint8")
            p = OUT / "true_color_2024_07.tif"
            write_cog(a, p, t20, CRS, band_names=["red", "green", "blue"], nodata=0)
            color = p.name
            sources.append(("true color", p.name, "Earth Search", "sentinel-2-l2a (visual)", clouds, day, None))
    return ndvi_files, color


def elevation(sources):
    df = stac.search("earth-search", "cop-dem-glo-30", bbox=BOX)
    src = mosaic([r for _, r in df.iterrows()], "data")
    data, t = read(src, 30)
    a = np.where(np.ma.getmaskarray(data[0]), -9999, np.asarray(data[0].data)).astype("float32")
    p = OUT / "elevation.tif"
    write_cog(a[None], p, t, CRS, band_names=["elevation"], nodata=-9999)
    sources.append(("elevation", p.name, "Earth Search", "cop-dem-glo-30", ", ".join(df["id"]), None, None))
    return p.name


class _LocalBucket:
    """Stands in for a Cloud Storage bucket in geeViz.hrrr: 'uploading' copies."""

    def __init__(self, folder):
        self.folder = folder

    def blob(self, name):
        bucket = self

        class _Blob:
            def upload_from_filename(self, path):
                shutil.copy(path, os.path.join(bucket.folder, name))

        return _Blob()


class _Quiet:
    def enter(self, stage):
        pass

    def leave(self, stage):
        pass


def wind(sources):
    from geeViz import hrrr
    hours = hrrr.valid_hours(*WIND_HOURS)
    # geeViz.hrrr works in naive UTC
    steps = hrrr.plan(hours, hrrr.latest_run(dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)))
    files = {}
    with tempfile.TemporaryDirectory() as tmp:
        cache = {}
        for step in steps:
            label = step["valid"].strftime("%Y-%m-%dT%H")
            hrrr._prepare_hour(step, ["u", "v"], hrrr._bounds(list(WIND_BOX)), _LocalBucket(tmp), f"{label}.tif",
                               cache, _Quiet())
            p = OUT / f"wind_{label}.tif"
            shutil.copy(os.path.join(tmp, f"{label}.tif"), p)
            files[label] = p.name
            sources.append(("wind", p.name, "NOAA HRRR (fetched directly)", "hrrr", hrrr.grib_url(step["run"], step["fhour"]),
                            label, None))
    return files


LICENSES = {
    "landcover": "Impact Observatory, Microsoft and Esri, 10m Annual Land Use Land Cover (9-class) V2: CC BY 4.0",
    "ndvi": "Contains modified Copernicus Sentinel data 2024 (Copernicus Sentinel data terms). NDVI is "
            "(nir - red) / (nir + red) of the stored values; Earth Search's metadata gives an offset of -0.1, "
            "but these files hold no +1000 offset (clear water reads about 300 in red), so none is applied. "
            "Cloud, cloud shadow, cirrus, saturated and no-data pixels (the scene classification) are no data",
    "true color": "Contains modified Copernicus Sentinel data 2024 (Copernicus Sentinel data terms)",
    "elevation": "Copernicus DEM GLO-30, produced using Copernicus WorldDEM-30 (c) DLR e.V. 2010-2014 and "
                 "(c) Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union "
                 "and ESA; all rights reserved (free use under the Copernicus DEM licence)",
    "wind": "NOAA High-Resolution Rapid Refresh (HRRR), public domain (fetched from NOAA's open data on AWS)",
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    sources = []
    manifest = {"landcover": landcover(sources)}
    manifest["ndvi"], manifest["true_color"] = ndvi_and_color(sources)
    manifest["elevation"] = elevation(sources)
    manifest["wind"] = wind(sources)
    for f in OUT.glob("*.tif"):  # anything left from an earlier run that is no longer made
        if f.name not in json.dumps(manifest):
            f.unlink()
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# Example data sources", "",
             f"Real data, clipped to [{', '.join(map(str, BOX))}] (west of Fort Collins, Colorado) in EPSG:5070, "
             f"except wind (the Front Range, [{', '.join(map(str, WIND_BOX))}], on HRRR's 3 km grid). "
             "Written by `scripts/make_example_data.py`; found with `georest.cloud.stac` except where marked "
             "fetched directly.", ""]
    for kind in LICENSES:
        lines += [f"## {kind.capitalize()}", "", f"License: {LICENSES[kind]}.", "",
                  "| File | Catalog | Collection | Items | Date | Note |", "|---|---|---|---|---|---|"]
        for k, name, catalog, coll, items, when, note in sources:
            if k == kind:
                lines.append(f"| {name} | {catalog} | {coll} | {items} | {when or ''} | {note or ''} |")
        lines.append("")
    (OUT.parent / "SOURCES.md").write_text("\n".join(lines), encoding="utf-8")
    total = sum(f.stat().st_size for f in OUT.iterdir())
    print(f"Wrote {len(list(OUT.glob('*.tif')))} files ({total / 1e6:.1f} MB) to {OUT}")


if __name__ == "__main__":
    main()
