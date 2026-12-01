"""Recorded STAC responses, answered offline.

FakeWeb replaces georest.stac._http.get_json: it answers from a table of
URL (or (URL, body)) -> JSON, built from the files in tests/fixtures/stac
(recorded from the live catalogs on 2026-12-01), and records every call.
"""
import json
from pathlib import Path

from georest.stac import _http

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "stac"
ES = "https://earth-search.aws.element84.com/v1"
PC = "https://planetarycomputer.microsoft.com/api/stac/v1"
CMR = "https://cmr.earthdata.nasa.gov/stac"
PORTOLAN = "https://data.source.coop/cholmes/portolan-nl"
STAC_INDEX = "https://stacindex.org/api/catalogs"


def fixture(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def _norm(url):
    return url.rstrip("/").rstrip("?")


class FakeWeb:
    def __init__(self, table=None):
        self.table = {}
        self.calls = []
        for k, v in (table or {}).items():
            self.add(k, v)

    def add(self, key, data):
        if isinstance(key, tuple):
            key = (_norm(key[0]), json.dumps(key[1], sort_keys=True))
        else:
            key = _norm(key)
        self.table[key] = data
        return self

    def __call__(self, url, *, body=None, headers=None, timeout=30):
        self.calls.append({"url": url, "body": body, "headers": headers})
        if body is not None:
            hit = self.table.get((_norm(url), json.dumps(body, sort_keys=True)))
            if hit is None:
                hit = self.table.get((_norm(url), "*"))
        else:
            hit = self.table.get(_norm(url))
        if hit is None:
            raise _http.STACError(url, "no recorded answer (404)", status=404)
        if isinstance(hit, Exception):
            raise hit
        return json.loads(json.dumps(hit))


def standard_web():
    """Every recorded document at its URL."""
    w = FakeWeb()
    w.add(ES, fixture("es_root"))
    w.add(ES + "/collections", fixture("es_collections"))
    w.add(PC, fixture("pc_root"))
    w.add(PC + "/collections/io-lulc-annual-v02", fixture("pc_collection_io_lulc"))
    w.add(CMR, fixture("cmr_root"))
    w.add(STAC_INDEX, fixture("stacindex_catalogs"))
    w.add(PORTOLAN + "/catalog.json", fixture("portolan_catalog"))
    w.add(PORTOLAN + "/kadaster/catalog.json", fixture("portolan_kadaster"))
    w.add(PORTOLAN + "/kadaster/bestuurlijke_gebieden/collection.json", fixture("portolan_gebieden"))
    return w
