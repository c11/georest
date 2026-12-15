"""Suite-wide fixtures: tests never read or write the user's own cache.

georest keeps catalog listings on disk between processes
(``$GEOREST_CACHE``). A listing left there by real use would stand in for a
test's recorded answers, so every test gets an empty cache folder of its own
and empty in-process copies of STAC Index's list and of static catalogs'
walks.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path / "georest-cache"))
    from georest.cloud import stac
    stac._STAC_INDEX.clear()
    stac._STATIC_WALKS.clear()
    yield
    stac._STAC_INDEX.clear()
    stac._STATIC_WALKS.clear()
