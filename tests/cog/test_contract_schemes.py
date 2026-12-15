"""The source contract for COGs reached every way: a local path, https,
/vsicurl/, s3:// and gs:// (the last four offline, through the local file
server; see conftest)."""
import pytest

from georest.cog import COGSource

from ..sources.contract import SourceContract
from .conftest import write_landcover
from .test_source import inner_box


@pytest.fixture
def make_source(reach, http_files):
    write_landcover(http_files.path("lc.tif"))
    _kind, at = reach
    src, env = at("lc.tif")
    return COGSource(src, gdal_env=env), inner_box()


class TestCOGEveryWay(SourceContract):
    """Every SourceContract test, once per way of reaching the file."""
