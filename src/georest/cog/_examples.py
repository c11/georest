"""Small, seeded test COGs: the data the COG examples and the tests share.

Everything here is made up, so the examples run anywhere (Colab included)
without downloading anything, and the same call always writes the same
files. The scene sits near Fort Collins, Colorado.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import os

import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_transform

from ._write import _class_tags, write_cog

SEED = 2026
SIZE = 300
PIXEL_M = 30.0
CRS = "EPSG:5070"
#: the scene's northwest corner (near Fort Collins, Colorado)
NORTHWEST = (-105.25, 40.68)
YEARS = (2019, 2020, 2021, 2022, 2023)
MONTHS = tuple(range(1, 13))
HOURS = tuple(range(6))
NODATA_NDVI = -9999.0

#: the land cover classes: value -> (name, color)
CLASSES = {1: ("Forest", "#1b7837"), 2: ("Grassland", "#d9f0a3"), 3: ("Developed", "#e31a1c"),
           4: ("Water", "#2c7fb8"), 5: ("Burned", "#636363")}


def scene_transform():
    (x,), (y,) = warp_transform("EPSG:4326", CRS, [NORTHWEST[0]], [NORTHWEST[1]])
    return from_origin(round(x / PIXEL_M) * PIXEL_M, round(y / PIXEL_M) * PIXEL_M, PIXEL_M, PIXEL_M)


def _grid(n=SIZE):
    return np.mgrid[0:n, 0:n].astype("float64") / n  # rows, cols in 0..1


def _smooth_noise(rng, n=SIZE, cells=6):
    """Low-frequency noise in 0..1: a coarse random grid, bilinearly upsampled."""
    coarse = rng.random((cells + 1, cells + 1))
    r, c = _grid(n)
    r, c = r * cells, c * cells
    r0, c0 = np.floor(r).astype(int), np.floor(c).astype(int)
    r1, c1 = np.minimum(r0 + 1, cells), np.minimum(c0 + 1, cells)
    fr, fc = r - r0, c - c0
    top = coarse[r0, c0] * (1 - fc) + coarse[r0, c1] * fc
    bottom = coarse[r1, c0] * (1 - fc) + coarse[r1, c1] * fc
    return top * (1 - fr) + bottom * fr


def landcover(year, rng_seed=SEED) -> np.ndarray:
    """The land cover of one year: forest in the west, grassland in the east,
    a reservoir, a town that grows each year, and a fire in 2021 that
    regrows to grassland by 2023."""
    rng = np.random.default_rng(rng_seed)
    r, c = _grid()
    noise = _smooth_noise(rng)
    lc = np.where(c + 0.25 * (noise - 0.5) < 0.45, 1, 2).astype("uint8")
    lc[(r - 0.7) ** 2 + (c - 0.3) ** 2 < 0.06 ** 2] = 4
    grow = 0.09 + 0.02 * (year - YEARS[0])
    lc[((r - 0.35) ** 2 + (c - 0.75) ** 2 < grow ** 2) & (lc != 4)] = 3
    fire = ((r - 0.3) / 0.16) ** 2 + ((c - 0.2) / 0.1) ** 2 < 1
    if year == 2021:
        lc[fire & (lc == 1)] = 5
    elif year == 2022:
        lc[fire & (lc == 1) & (noise < 0.5)] = 5
        lc[fire & (lc == 1) & (noise >= 0.5)] = 2
    elif year >= 2023:
        lc[fire & (lc == 1)] = 2
    lc[:3, :3] = 0  # a nodata corner
    return lc


def ndvi(month, base=None) -> np.ndarray:
    """Monthly NDVI over the 2023 land cover: a seasonal cycle per class, and a
    cloud (nodata) in June."""
    lc = landcover(2023) if base is None else base
    peak = {1: 0.75, 2: 0.55, 3: 0.25, 4: -0.1, 5: 0.15}
    low = {1: 0.45, 2: 0.15, 3: 0.15, 4: -0.1, 5: 0.05}
    season = 0.5 - 0.5 * np.cos(2 * np.pi * (month - 1) / 12)  # 0 in January, 1 in July
    out = np.full(lc.shape, NODATA_NDVI, "float32")
    for v in peak:
        out[lc == v] = low[v] + (peak[v] - low[v]) * season
    if month == 6:
        r, c = _grid()
        out[(r - 0.5) ** 2 + (c - 0.6) ** 2 < 0.08 ** 2] = NODATA_NDVI
    out[lc == 0] = NODATA_NDVI
    return np.round(out, 3)


def rgb() -> np.ndarray:
    """A three-band uint8 image of the 2023 land cover, as a photo would show it."""
    lc = landcover(2023)
    colors = {0: (0, 0, 0), 1: (34, 85, 40), 2: (190, 185, 120), 3: (170, 160, 160), 4: (40, 70, 120),
              5: (70, 60, 55)}
    out = np.zeros((3,) + lc.shape, "uint8")
    shade = (_smooth_noise(np.random.default_rng(SEED + 1), cells=20) * 30 - 15).astype("int16")
    for v, col in colors.items():
        for b in range(3):
            out[b][lc == v] = np.clip(col[b] + shade[lc == v], 0, 255)
    return out


def wind(hour):
    """u and v (m/s) for one hour on a 0.01 degree grid over the scene: a west
    wind turning northwest as a front passes, faster over the high ground."""
    n = 120
    r, c = np.mgrid[0:n, 0:n].astype("float64") / n
    turn = hour / (len(HOURS) - 1)
    speed = 8 + 6 * turn + 4 * (1 - c)
    to_dir = np.radians(90 + 45 * turn)  # blowing toward the east, then the southeast
    u = (speed * np.sin(to_dir)).astype("float32")
    v = (speed * np.cos(to_dir)).astype("float32")
    transform = from_origin(NORTHWEST[0] - 0.1, NORTHWEST[1] + 0.1, 0.01, 0.01)
    return np.stack([u, v]), transform


def make_test_cogs(out_dir, plain=True) -> dict:
    """Write the test COGs to ``out_dir`` and return their paths:

    - ``landcover``: ``{year: path}``, 2019 to 2023, classes in the file;
    - ``ndvi``: ``{"2024-01": path, ...}``, monthly, nodata -9999;
    - ``rgb``: one three-band image;
    - ``wind``: ``{"2024-01-01T00": path, ...}``, hourly u and v in m/s,
      in EPSG:4326;
    - ``plain``: a stripped GeoTIFF that is not a COG, with the land cover
      classes (with ``plain=True``).

    Seeded: the same call writes the same files.

        >>> paths = make_test_cogs("cogs")
        >>> Map.addTimeLapse(paths["landcover"])
    """
    os.makedirs(out_dir, exist_ok=True)
    t = scene_transform()
    classes = {"landcover": CLASSES}
    out = {"landcover": {}, "ndvi": {}, "wind": {}}
    for y in YEARS:
        p = os.path.join(out_dir, f"landcover_{y}.tif")
        out["landcover"][str(y)] = write_cog(landcover(y)[None], p, t, CRS, band_names=["landcover"], nodata=0,
                                             classes=classes)
    base = landcover(2023)
    for m in MONTHS:
        p = os.path.join(out_dir, f"ndvi_2024_{m:02d}.tif")
        out["ndvi"][f"2024-{m:02d}"] = write_cog(ndvi(m, base)[None], p, t, CRS, band_names=["ndvi"],
                                                 nodata=NODATA_NDVI)
    out["rgb"] = write_cog(rgb(), os.path.join(out_dir, "rgb.tif"), t, CRS, band_names=["red", "green", "blue"])
    for h in HOURS:
        uv, wt = wind(h)
        p = os.path.join(out_dir, f"wind_2024-01-01T{h:02d}.tif")
        out["wind"][f"2024-01-01T{h:02d}"] = write_cog(uv, p, wt, "EPSG:4326", band_names=["u", "v"])
    if plain:
        # 15 m and 600 px: a GeoTIFF past 512 px that is not tiled is not a COG
        lc = np.repeat(np.repeat(landcover(2019), 2, axis=0), 2, axis=1)
        p = os.path.join(out_dir, "plain_landcover_15m.tif")
        t15 = t * rasterio.Affine.scale(0.5)
        with rasterio.open(p, "w", driver="GTiff", width=lc.shape[1], height=lc.shape[0], count=1, dtype="uint8",
                           crs=CRS, transform=t15, nodata=0) as ds:
            ds.write(lc[None])
            ds.set_band_description(1, "landcover")
            ds.update_tags(**_class_tags(classes))
        out["plain"] = p
    return out
