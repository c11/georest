"""Planetary Computer tokens cached until near expiry, signers that renew,
and what opening needs for Earthdata and requester-pays files."""
from __future__ import annotations

import datetime as dt

import pytest

from georest.cloud import stac

from .support import patched_stac

PC_FILE = "https://sentinel2l2a01.blob.core.windows.net/sentinel2-l2/13/T/DE/x/B04.tif"
MODIS_FILE = ("https://modiseuwest.blob.core.windows.net/modis-061-cogs/MOD10A2/08/05/2023057/"
              "MOD10A2.A2023057.h08v05.061.2023070184410_Maximum_Snow_Extent.tif")


class TokenServer:
    def __init__(self, now):
        self.now = now
        self.issued = 0

    def __call__(self, url, params=None, *a, **k):
        assert url.startswith("https://planetarycomputer.microsoft.com/api/sas/v1/token/")
        self.issued += 1
        expiry = dt.datetime.fromtimestamp(self.now[0] + 3600, dt.timezone.utc)
        return {"token": f"sv=1&sig=T{self.issued}", "msft:expiry": expiry.strftime("%Y-%m-%dT%H:%M:%SZ")}


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(stac, "_now", lambda: now[0])
    stac._TOKENS.clear()
    yield now
    stac._TOKENS.clear()  # tokens are cached for the process: leave none for other tests


def test_a_token_is_reused_until_five_minutes_before_it_expires(clock):
    server = TokenServer(clock)
    with patched_stac(fetch_json=server):
        a = stac.sign(PC_FILE, "sentinel-2-l2a")
        b = stac.sign(PC_FILE, "sentinel-2-l2a")
        assert server.issued == 1 and a == b and a.endswith("sig=T1")
        clock[0] += 3600 - 299  # inside the last five minutes
        c = stac.sign(PC_FILE, "sentinel-2-l2a")
    assert server.issued == 2 and c.endswith("sig=T2")


def test_tokens_are_per_storage_container(clock):
    server = TokenServer(clock)
    with patched_stac(fetch_json=server):
        stac.sign(PC_FILE, "sentinel-2-l2a")
        stac.sign(PC_FILE.replace("B04", "B03"), "sentinel-2-l2a")
        assert server.issued == 1
        stac.sign(MODIS_FILE, "modis-10A2-061")
    assert server.issued == 2


def test_a_file_is_signed_for_its_own_storage_container(clock):
    """A collection's token can be for another container than its files: Planetary
    Computer's token for modis-10A2-061 is refused by the MODIS COGs (403)."""
    asked = []

    def server(url, params=None, *a, **k):
        asked.append(url)
        return {"token": "sv=1&sig=C", "msft:expiry": "2026-11-04T19:34:30Z"}

    with patched_stac(fetch_json=server):
        signed = stac.sign(MODIS_FILE, "modis-10A2-061")
    assert asked == ["https://planetarycomputer.microsoft.com/api/sas/v1/token/modiseuwest/modis-061-cogs"]
    assert signed == MODIS_FILE + "?sv=1&sig=C"


def test_a_signer_renews_and_reports_the_expiry(clock):
    server = TokenServer(clock)
    with patched_stac(fetch_json=server):
        signer = stac.signer_for("planetary-computer", "sentinel-2-l2a", PC_FILE)
        href, expiry = signer()
        assert href.endswith("sig=T1") and expiry == pytest.approx(clock[0] + 3600)
        clock[0] += 3600
        href2, _ = signer()
    assert href2.endswith("sig=T2")


def test_open_catalogs_need_no_signer():
    assert stac.signer_for("earth-search", "sentinel-2-l2a", "https://example.com/x.tif") is None


def test_earthdata_files_read_with_the_token(monkeypatch):
    monkeypatch.setenv("EARTHDATA_TOKEN", "abc")
    env = stac.gdal_env_for("nasa-lpcloud", "HLSL30_2.0")
    assert env == {"GDAL_HTTP_HEADERS": "Authorization: Bearer abc"}


def test_earthdata_without_a_token_says_what_to_set(monkeypatch):
    monkeypatch.delenv("EARTHDATA_TOKEN", raising=False)
    with pytest.raises(PermissionError, match="EARTHDATA_TOKEN"):
        stac.gdal_env_for("nasa-lpcloud", "HLSL30_2.0")


def test_requester_pays_is_refused_with_a_message():
    with pytest.raises(PermissionError, match="requester-pays"):
        stac.gdal_env_for("earth-search", "landsat-c2-l2")


def test_open_files_need_nothing():
    assert stac.gdal_env_for("earth-search", "sentinel-2-l2a") == {}


def test_open_s3_files_are_read_without_signing():
    # a public bucket refuses a request signed with credentials it does not know
    env = stac.gdal_env_for("earth-search", "cop-dem-glo-30", "s3://copernicus-dem-30m/x/x.tif")
    assert env == {"AWS_NO_SIGN_REQUEST": "YES"}
    assert stac.gdal_env_for("earth-search", "sentinel-2-l2a", "https://x/B04.tif") == {}


def test_files_opened_side_by_side_share_one_token_request(clock):
    # to_collection opens a series' files in threads; each one missing the
    # cache at once asked Planetary Computer for the same token, and six
    # Sentinel-1 passes drew a 429 (rate limit) from its token endpoint.
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    server = TokenServer(clock)
    gate = threading.Barrier(8)

    def slow(url, *a, **k):
        time.sleep(0.2)   # a token request takes a moment; the others arrive meanwhile
        return server(url, *a, **k)

    def sign(i):
        gate.wait()
        return stac.sign(PC_FILE.replace("B04", f"B0{i}"), "sentinel-2-l2a")

    with patched_stac(fetch_json=slow), ThreadPoolExecutor(8) as pool:
        signed = list(pool.map(sign, range(8)))
    assert server.issued == 1 and all(s.endswith("sig=T1") for s in signed)
