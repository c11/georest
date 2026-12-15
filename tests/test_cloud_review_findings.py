"""Findings of the final review of discovery phase 1, each pinned by a test
that failed before its fix."""
from __future__ import annotations

import numpy as np
import pytest

from georest.cloud import stac

from .support import patched_stac
from .test_cloud_static import H, Web, cat, coll, tree


# ---- 1: a static walk follows only public web links ----

@pytest.mark.parametrize("bad", ["file:///etc/passwd.json", "http://169.254.169.254/latest/meta-data/x.json",
                                 "http://127.0.0.1:8080/c.json", "http://localhost/c.json", "ftp://h.example/c.json"])
def test_a_walk_does_not_follow_local_or_internal_links(bad):
    web = Web({H + "/catalog.json": cat(H + "/catalog.json", [bad, "./b/collection.json"]),
               H + "/b/collection.json": coll(H + "/b/collection.json", "b")})
    with patched_stac(fetch_json=web), pytest.warns(UserWarning, match="Not following"):
        df = stac.collections(H + "/catalog.json")
    assert list(df["id"]) == ["b"]
    assert bad not in web.urls


# ---- 2: catalog hrefs that open only as web or bucket files ----

@pytest.mark.parametrize("href", ["C:/Users/x/secret.tif", "/vsizip//local/path/a.zip/a.tif",
                                  "/vsicurl/http://169.254.169.254/x.tif", "file:///c:/x.tif",
                                  "http://10.0.0.5/x.tif"])
def test_a_catalog_cannot_point_georest_at_local_or_internal_files(href):
    pytest.importorskip("rio_tiler")
    from georest.cloud import open_asset
    item = {"type": "Feature", "id": "a", "collection": "c", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "2024-01-01T00:00:00Z"}, "links": [],
            "assets": {"data": {"href": href, "type": "image/tiff; application=geotiff; profile=cloud-optimized"}}}
    web = Web({"https://stac.example.org/api/collections/c/items/a": item,
               "https://stac.example.org/api/collections/c": {"type": "Collection", "id": "c", "links": []}})
    with patched_stac(fetch_json=web), pytest.raises(PermissionError, match="does not open"):
        open_asset({"catalog": "https://stac.example.org/api", "collection": "c", "id": "a"})


# ---- 3: static results say when they are incomplete ----

def test_static_collections_say_when_max_items_cut_them():
    web = Web({H + "/catalog.json": cat(H + "/catalog.json", [f"./c{i}/collection.json" for i in range(5)]),
               **{H + f"/c{i}/collection.json": coll(H + f"/c{i}/collection.json", f"c{i}") for i in range(5)}})
    with patched_stac(fetch_json=web):
        df = stac.collections(H + "/catalog.json", max_items=2)
    assert len(df) == 2 and df.attrs["truncated"] is True


def test_a_walk_stopped_by_its_budget_is_reported_as_truncated(monkeypatch):
    from georest.cloud import _static
    monkeypatch.setattr(_static, "PAGE_BUDGET", 3)  # the item walk needs 4 documents
    with patched_stac(fetch_json=tree()), pytest.warns(UserWarning, match="Stopped walking"):
        df = stac.search(H + "/catalog.json", "b", max_items=100)
    assert df.attrs["truncated"] is True


# ---- 4 and 5: mosaics take whole pixels, and do not hide failures ----

class _Fake:
    """A source with fixed tile values (bands, rows, cols) and masks."""

    def __init__(self, values, mask, raise_on_read=None):
        self.values = np.ma.MaskedArray(np.array(values, float), mask=np.array(mask, bool))
        self.raise_on_read = raise_on_read

    def describe(self):
        from georest.sources import SourceInfo
        return SourceInfo(bands=("red", "nir"), dtype="float32", nodata=None, classes={},
                          bounds_4326=(0, 0, 1, 1), crs="EPSG:4326", resolution=1.0)

    def tile_array(self, z, x, y, bands=None, resampling="nearest"):
        return self.values

    def read(self, geometry, **kw):
        if self.raise_on_read:
            raise self.raise_on_read
        from georest.sources import Window
        return Window(data=self.values, bounds=(0, 0, 1, 1), crs="EPSG:4326",
                      pixel_area_m2=np.ones((1, 1)), scale_m=1.0)


def test_a_mosaic_takes_whole_pixels_never_bands_from_two_scenes():
    from georest.sources import MosaicSource
    a = _Fake([[[1.0]], [[0.0]]], [[[False]], [[True]]])   # red only
    b = _Fake([[[10.0]], [[20.0]]], [[[False]], [[False]]])  # red and nir
    out = MosaicSource([a, b]).tile_array(1, 0, 0)
    assert out[:, 0, 0].tolist() == [10.0, 20.0]


def test_a_mosaic_does_not_hide_a_scene_that_failed_to_read():
    from georest.sources import MosaicSource
    a = _Fake([[[1.0]], [[2.0]]], [[[False]], [[False]]], raise_on_read=PermissionError("token expired"))
    b = _Fake([[[10.0]], [[20.0]]], [[[False]], [[False]]])
    with pytest.raises(PermissionError, match="token expired"):
        MosaicSource([a, b]).read([0, 0, 1, 1], crs="EPSG:4326", bounds=(0, 0, 1, 1), shape=(1, 1))
