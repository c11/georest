"""The route contract for COGs reached every way: a local path, https,
/vsicurl/, s3:// and gs:// (offline, through the local file server)."""
import pytest

pytest.importorskip("rio_tiler")

from georest.cog import COGSource  # noqa: E402
from georest.view._server import ViewServer  # noqa: E402

from ..cog.conftest import http_files, reach, write_landcover  # noqa: E402, F401
from ..cog.test_source import inner_box  # noqa: E402
from .route_contract import RouteContract  # noqa: E402


@pytest.fixture
def served(reach, http_files):  # noqa: F811
    write_landcover(http_files.path("lc.tif"))
    _kind, at = reach
    src, env = at("lc.tif")
    s = ViewServer()
    s.start(port=0)
    sid = s.register(COGSource(src, gdal_env=env), {})
    yield s, sid, inner_box()
    s.stop()


class TestRoutesEveryWay(RouteContract):
    """Every RouteContract test, once per way of reaching the file."""
