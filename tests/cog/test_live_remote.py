"""Live: the source contract and the analysis helpers on real remote COGs.

Enable with COG_LIVE=1 (or EDW_LIVE=1). The objects below were checked to
exist and to answer range requests on 2026-12-01:

- the Copernicus DEM 30 m tile N40 W106 (Rocky Mountains), public on AWS,
  reached as s3:// with no signing and as https://;
- a gs:// COG of your own, named by GEOREST_LIVE_GS_COG (no public COG on
  Google Cloud Storage is known to be stable enough to pin here); reads use
  your Google application default credentials.
"""
import os

import numpy as np
import pytest

from georest.cog import COGSource, point_values, zonal_stats

from ..sources.contract import SourceContract

LIVE = any(os.environ.get(k, "").lower() in ("1", "true", "yes", "on") for k in ("COG_LIVE", "EDW_LIVE"))
pytestmark = pytest.mark.skipif(not LIVE, reason="network test; set COG_LIVE=1 (or EDW_LIVE=1) to enable")

KEY = "Copernicus_DSM_COG_10_N40_00_W106_00_DEM/Copernicus_DSM_COG_10_N40_00_W106_00_DEM.tif"
S3 = ("s3://copernicus-dem-30m/" + KEY, {"AWS_NO_SIGN_REQUEST": "YES", "AWS_REGION": "eu-central-1"})
HTTPS = ("https://copernicus-dem-30m.s3.amazonaws.com/" + KEY, {})
INSIDE = [-105.55, 40.45, -105.45, 40.55]  # near Estes Park, Colorado


def _kinds():
    kinds = [pytest.param(S3, id="s3"), pytest.param(HTTPS, id="https")]
    gs = os.environ.get("GEOREST_LIVE_GS_COG")
    kinds.append(pytest.param((gs, {}), id="gs", marks=pytest.mark.skipif(not gs, reason="set GEOREST_LIVE_GS_COG")))
    return kinds


@pytest.fixture(params=_kinds())
def make_source(request):
    src, env = request.param
    return COGSource(src, gdal_env=env), INSIDE


class TestLiveContract(SourceContract):
    """Every SourceContract test against each real remote object."""

    RENDER_VIZ = {"min": 1500, "max": 4000, "palette": ["000000", "ffffff"]}


@pytest.mark.parametrize("remote", [S3, HTTPS], ids=["s3", "https"])
def test_elevation_near_estes_park(remote):
    src, env = remote
    df = point_values(src, -105.5, 40.5, gdal_env=env)
    assert 2500 < df.loc[0, "b1"] < 3500
    stats = zonal_stats(src, INSIDE, gdal_env=env)
    assert 2200 < stats.loc[0, "mean"] < 3500 and stats.loc[0, "count"] > 1000


def test_s3_and_https_read_the_same_values():
    a = COGSource(*S3).sample_points([-105.5, -105.6], [40.5, 40.4])
    b = COGSource(*HTTPS).sample_points([-105.5, -105.6], [40.5, 40.4])
    assert np.allclose(a["b1"], b["b1"])
