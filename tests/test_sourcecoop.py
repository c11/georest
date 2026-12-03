"""`cloud/sourcecoop.py`: searching Source Cooperative's dataset catalog, offline."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from georest.cloud import sourcecoop


def rec(account, product, title, *, bbox=None, keywords=(), visibility="public", **extra):
    out = {"type": "Collection", "id": f"{account}/{product}", "account_id": account,
           "product_id": product, "title": title, "description": f"About {title}.",
           "keywords": list(keywords), "visibility": visibility, "disabled": False,
           "extent": {"spatial": {"bbox": [bbox or [None] * 4]}}, **extra}
    return json.dumps(out)


LINES = "\n".join([
    rec("a", "canopy", "Canopy height", bbox=[-115, 46, -113, 48], keywords=["forest"],
        total_bytes=5_000_000, exts={"tif": 3}, ext_bytes={"tif": 100}, featured=1),
    rec("b", "roads", "Road network", bbox=[10, 10, 11, 11], store_format="zarr"),
    rec("c", "nobox", "Forest notes"),
    rec("d", "hidden", "Canopy secret", visibility="unlisted"),
    "not json",
    "",
])


def loaded():
    sourcecoop._cache = None
    return mock.patch.object(sourcecoop, "_request", return_value=LINES.encode())


class TestSearch(unittest.TestCase):
    def tearDown(self):
        sourcecoop._cache = None

    def test_words_must_all_match_and_private_products_are_hidden(self):
        with loaded():
            df = sourcecoop.search("canopy")
            self.assertEqual(list(df["id"]), ["a/canopy"])
            self.assertEqual(list(sourcecoop.search("forest")["id"]), ["c/nobox", "a/canopy"])
            self.assertEqual(len(sourcecoop.search("canopy forest")), 1)

    def test_bbox_keeps_overlaps_and_drops_products_without_a_box(self):
        with loaded():
            df = sourcecoop.search("", bbox=(-114.2, 46.8, -113.8, 47.1))
        self.assertEqual(list(df["id"]), ["a/canopy"])

    def test_links_format_and_size(self):
        with loaded():
            df = sourcecoop.search("")
        row = df.set_index("id").loc["a/canopy"]
        self.assertEqual(row["url"], "https://source.coop/a/canopy")
        self.assertEqual(row["data_url"], "https://data.source.coop/a/canopy/")
        self.assertEqual(row["format"], "tif")
        self.assertEqual(row["size_mb"], 5.0)
        self.assertEqual(df.set_index("id").loc["b/roads"]["format"], "zarr")

    def test_the_catalog_is_downloaded_once(self):
        with loaded() as req:
            sourcecoop.search("a")
            sourcecoop.search("b")
        self.assertEqual(req.call_count, 1)

    def test_max_items_caps_rows_and_reports_the_total(self):
        with loaded():
            df = sourcecoop.search("", max_items=1)
        self.assertEqual((len(df), df.attrs["total"]), (1, 3))

    def test_bad_arguments(self):
        with loaded():
            with self.assertRaises(ValueError):
                sourcecoop.search("", bbox=(1, 2, 3))
            with self.assertRaises(ValueError):
                sourcecoop.search("", max_items=0)


if __name__ == "__main__":
    unittest.main()
