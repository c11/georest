"""sourcecoop.files lists a Source Cooperative dataset's files (its data
host speaks S3), each with its web address and what georest opens it as, so
a search result leads to files that go straight on the map."""
import fsspec
import pytest

from georest.cloud import sourcecoop


@pytest.fixture
def host(monkeypatch):
    fs = fsspec.filesystem("memory")
    fs.store.clear()
    for path, size in {"/acme/fires/README.md": 10, "/acme/fires/2024/perimeters.parquet": 2_000_000,
                       "/acme/fires/2024/perimeters.fgb": 3_000_000, "/acme/fires/2024/tiles.pmtiles": 5_000_000,
                       "/acme/fires/dnbr.tif": 9_000_000}.items():
        fs.pipe(path, b"x" * size)
    monkeypatch.setattr(sourcecoop, "_data_fs", lambda: fs)
    return fs


def test_a_datasets_files_with_their_addresses_and_kinds(host):
    df = sourcecoop.files("acme/fires")
    assert list(df["path"]) == ["2024/perimeters.fgb", "2024/perimeters.parquet", "2024/tiles.pmtiles", "README.md",
                                "dnbr.tif"]
    row = df.set_index("path").loc["2024/perimeters.parquet"]
    assert row["url"] == "https://data.source.coop/acme/fires/2024/perimeters.parquet"
    assert row["opens_as"] == "geoparquet" and row["size_mb"] == pytest.approx(2.0)
    assert df.set_index("path").loc["2024/perimeters.fgb", "opens_as"] == "flatgeobuf"
    assert df.set_index("path").loc["README.md", "opens_as"] is None


def test_files_take_a_search_row_and_a_pattern(host):
    row = {"id": "acme/fires", "data_url": "https://data.source.coop/acme/fires/"}
    assert list(sourcecoop.files(row, "*.fgb")["path"]) == ["2024/perimeters.fgb"]
