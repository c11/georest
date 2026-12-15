import pytest

from .contract import SourceContract
from .fakes import BOX, FakeSource


class TestFakeSourceContract(SourceContract):
    @pytest.fixture
    def make_source(self):
        return FakeSource([[1, 1], [2, 0]], nodata=0, bands=["landcover"]), BOX
