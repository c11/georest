"""An in-memory source for testing the interface and its contract."""
import time

import numpy as np
import pandas as pd

from georest.sources import Source, SourceInfo, Window

# one small grid in a projected CRS, 30 m pixels, lower left at (0, 0)
BOUNDS = (0.0, 0.0, 60.0, 60.0)
BOX = [-105.0, 40.0, -104.99, 40.01]


class FakeSource(Source):
    """values: a 2-D array (one band) or 3-D (bands, rows, cols)."""

    def __init__(self, values, nodata=None, bands=None, classes=None, delay=0.0):
        a = np.asarray(values, dtype=float)
        self.values = a[None] if a.ndim == 2 else a
        self.nodata = nodata
        self.bands = tuple(bands or [f"b{i + 1}" for i in range(self.values.shape[0])])
        self.classes = classes or {}
        self.delay = delay
        self.reads = []

    def describe(self):
        return SourceInfo(bands=self.bands, dtype="float64", nodata=self.nodata, classes=self.classes,
                          bounds_4326=tuple(BOX), crs="EPSG:5070", resolution=30.0, kind="raster")

    def _masked(self):
        mask = np.zeros(self.values.shape, bool) if self.nodata is None else self.values == self.nodata
        return np.ma.MaskedArray(self.values, mask=mask)

    def read(self, geometry, *, crs=None, bounds=None, shape=None, scale=None):
        time.sleep(self.delay)
        self.reads.append({"crs": crs, "bounds": bounds, "shape": shape, "scale": scale})
        rows, cols = self.values.shape[1:]
        return Window(data=self._masked(), bounds=BOUNDS, crs=crs or "EPSG:5070",
                      pixel_area_m2=np.full((rows, cols), 900.0), scale_m=30.0)

    def render(self, bounds, crs, width, height, viz, **kw):
        time.sleep(self.delay)
        return np.zeros((4, height, width), np.uint8)

    def sample_points(self, lon, lat):
        lon = np.atleast_1d(lon)
        row = {b: float(self.values[i, 0, 0]) for i, b in enumerate(self.bands)}
        if self.nodata is not None:
            row = {k: (np.nan if v == self.nodata else v) for k, v in row.items()}
        return pd.DataFrame([{"point": i, **row} for i in range(len(lon))])
