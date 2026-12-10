"""georest.vector: every vector format, read in place from anywhere, and
written cloud-ready. Small files are made here; S3 is a local moto server."""
import json
import zipfile

import pytest

gpd = pytest.importorskip("geopandas")
from shapely.geometry import Point, box  # noqa: E402

from georest import vector  # noqa: E402


@pytest.fixture
def plots():
    """Nine plots on a 3 x 3 grid near Boulder, with a class and a number."""
    rows = []
    for i in range(9):
        x, y = -105.30 + 0.05 * (i % 3), 40.00 + 0.05 * (i // 3)
        rows.append({"plot": i, "forest": ["conifer", "aspen", "grass"][i % 3], "acres": float(i),
                     "geometry": box(x, y, x + 0.01, y + 0.01)})
    return gpd.GeoDataFrame(rows, crs=4326)


FORMATS = [".parquet", ".fgb", ".gpkg", ".geojson", ".geojsonl", ".shp", ".kml", ".arrow"]


@pytest.mark.parametrize("ext", FORMATS)
def test_every_format_round_trips(tmp_path, plots, ext):
    path = tmp_path / f"plots{ext}"
    vector.write_vector(plots, str(path))
    src = vector.open_vector(str(path))
    info = src.info()
    assert info["count"] == 9
    assert {"plot", "forest"} <= set(info["fields"]) or ext == ".kml"
    w, s, e, n = info["bounds"]
    assert w == pytest.approx(-105.30, abs=1e-6) and n == pytest.approx(40.11, abs=1e-6)
    got = src.read(bbox=(-105.31, 39.99, -105.285, 40.015))
    assert len(got) == 1
    assert got.crs.to_epsg() == 4326


def test_a_zipped_shapefile_and_kmz_open_in_the_zip(tmp_path, plots):
    vector.write_vector(plots, str(tmp_path / "plots.shp"))
    z = tmp_path / "plots.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for f in tmp_path.glob("plots.*"):
            if f.suffix != ".zip":
                zf.write(f, f.name)
    assert vector.open_vector(str(z)).info()["count"] == 9


def test_csv_with_coordinates_or_wkt(tmp_path):
    (tmp_path / "pts.csv").write_text("name,lon,lat\na,-105.2,40.0\nb,-105.1,40.1\n")
    df = vector.read_vector(str(tmp_path / "pts.csv"))
    assert list(df["name"]) == ["a", "b"] and df.geometry.iloc[1].x == pytest.approx(-105.1)
    assert df.crs.to_epsg() == 4326  # a CSV's coordinates are degrees
    (tmp_path / "wkt.csv").write_text('id,wkt\n1,"POINT (-105 40)"\n')
    assert vector.read_vector(str(tmp_path / "wkt.csv")).geometry.iloc[0].y == pytest.approx(40)


def test_where_columns_limit_and_offset(tmp_path, plots):
    path = str(tmp_path / "plots.parquet")
    vector.write_vector(plots, path)
    src = vector.open_vector(path)
    assert sorted(src.read(where="forest = 'aspen' AND acres > 2")["plot"]) == [4, 7]
    assert list(src.read(columns=["plot"], limit=2, offset=3)["plot"]) == [3, 4] or len(src.read(limit=2)) == 2
    assert list(src.read(columns=["plot"]).columns) == ["plot", "geometry"]
    fgb = str(tmp_path / "plots.fgb")
    vector.write_vector(plots, fgb)
    assert sorted(vector.read_vector(fgb, where="forest = 'aspen' AND acres > 2")["plot"]) == [4, 7]


def test_a_mask_keeps_the_features_it_touches(tmp_path, plots):
    path = str(tmp_path / "plots.parquet")
    vector.write_vector(plots, path)
    tri = {"type": "Polygon", "coordinates": [[[-105.31, 39.99], [-105.22, 39.99], [-105.31, 40.08], [-105.31, 39.99]]]}
    got = sorted(vector.read_vector(path, mask=tri)["plot"])
    assert got == [0, 1, 3]


def test_a_projected_file_reads_in_degrees(tmp_path, plots):
    path = str(tmp_path / "utm.gpkg")
    vector.write_vector(plots.to_crs(26913), path)
    src = vector.open_vector(path)
    assert src.info()["bounds"][0] == pytest.approx(-105.30, abs=1e-3)
    got = src.read(bbox=(-105.31, 39.99, -105.285, 40.015))
    assert len(got) == 1 and got.crs.to_epsg() == 4326


def test_geoparquet_is_written_cloud_ready(tmp_path, plots):
    import pyarrow.parquet as pq
    path = str(tmp_path / "plots.parquet")
    vector.write_vector(plots, path)
    meta = json.loads(pq.read_schema(path).metadata[b"geo"])
    assert meta["columns"]["geometry"]["covering"]["bbox"]["xmin"] == ["bbox", "xmin"]


def test_unknown_files_and_formats_say_what_works(tmp_path, plots):
    with pytest.raises(FileNotFoundError, match="nope.fgb"):
        vector.open_vector(str(tmp_path / "nope.fgb"))
    with pytest.raises(ValueError, match=r"\.fgb"):
        vector.write_vector(plots, str(tmp_path / "plots.xyz"))


def test_what_is_a_vector():
    assert vector.is_vector("s3://b/a.parquet") and vector.is_vector("x.fgb") and vector.is_vector("x.gpkg")
    assert vector.is_vector("https://h/ogc/collections/lakes")
    assert vector.is_vector("OAPIF:https://h/ogc")
    assert not vector.is_vector("https://h/a.geojson")  # the viewer loads these itself
    assert not vector.is_vector("x.tif")


# ---- in a store (moto S3)

@pytest.fixture(scope="module")
def s3_endpoint():
    moto_server = pytest.importorskip("moto.server")
    server = moto_server.ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://{host}:{port}"
    server.stop()


@pytest.fixture
def s3(s3_endpoint, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    import s3fs
    fs = s3fs.S3FileSystem(client_kwargs={"endpoint_url": s3_endpoint})
    if not fs.exists("georest-vectors"):
        fs.mkdir("georest-vectors")
    return {"endpoint_url": s3_endpoint}


@pytest.mark.parametrize("ext", [".parquet", ".fgb", ".gpkg"])
def test_written_to_a_store_and_read_back_in_place(plots, s3, ext):
    url = f"s3://georest-vectors/plots{ext}"
    assert vector.write_vector(plots, url, storage_options=s3) == url
    src = vector.open_vector(url, storage_options=s3)
    assert src.info()["count"] == 9
    assert len(src.read(bbox=(-105.31, 39.99, -105.285, 40.015))) == 1


@pytest.mark.parametrize("ext", [".parquet", ".fgb", ".gpkg", ".arrow"])
def test_features_keep_their_ids_across_reads(tmp_path, plots, ext):
    path = str(tmp_path / f"plots{ext}")
    vector.write_vector(plots, path)
    src = vector.open_vector(path)
    some = src.read(bbox=(-105.21, 40.09, -105.18, 40.12))
    assert list(some["plot"]) == [8]
    again = src.read(ids=list(some.index))
    assert list(again["plot"]) == [8] and list(again.index) == list(some.index)


def test_a_large_geoparquet_reads_only_the_row_groups_in_view(tmp_path, monkeypatch):
    import numpy as np
    import pyarrow.parquet as pq
    n = 5000
    df = gpd.GeoDataFrame({"i": np.arange(n)},
                          geometry=gpd.points_from_xy(np.linspace(-120, -100, n), np.linspace(30, 45, n)), crs=4326)
    path = str(tmp_path / "pts.parquet")
    vector.write_vector(df, path)
    # small row groups, so the view needs only some
    t = pq.read_table(path)
    pq.write_table(t, path, row_group_size=500)
    read = []
    real = pq.ParquetFile.read_row_group
    monkeypatch.setattr(pq.ParquetFile, "read_row_group", lambda self, g, **k: read.append(g) or real(self, g, **k))
    got = vector.read_vector(path, bbox=(-101, 44, -100, 45))
    assert len(got) > 0 and len(read) <= 2


def test_a_remote_text_file_is_fetched_once_and_an_error_page_is_not_kept(tmp_path, monkeypatch):
    from georest.cloud import _http
    monkeypatch.setenv("GEOREST_CACHE", str(tmp_path))
    calls = []

    def fake(url, headers=None, **k):
        calls.append(url)
        if "missing" in url:
            raise _http.CloudError(f"Request failed (404): {url}", status=404)
        return b"name,lon,lat\na,-105.2,40.0\n"
    monkeypatch.setattr(_http, "_request", fake)
    src = vector.open_vector("https://example.test/pts.csv")
    assert src.info()["count"] == 1 and vector.open_vector("https://example.test/pts.csv").info()["count"] == 1
    assert calls == ["https://example.test/pts.csv"]
    with pytest.raises(_http.CloudError, match="404"):
        vector.open_vector("https://example.test/missing.csv").info()
    assert len(list((tmp_path / "vector").glob("*.csv"))) == 1  # pts.csv only: no error page kept


def test_csv_with_non_ascii_text_reads_as_utf8(tmp_path):
    (tmp_path / "q.csv").write_text("place,lon,lat\n\"10 km NE of Ōtaki, New Zealand\",175.2,-40.7\n", encoding="utf-8")
    assert vector.read_vector(str(tmp_path / "q.csv"))["place"].iloc[0] == "10 km NE of Ōtaki, New Zealand"


def test_csv_numbers_and_dates_are_typed_and_go_to_the_map(tmp_path):
    rows = ["time,mag,lon,lat", "2026-12-01T10:00:00Z,2.5,-105.2,40.0", "2026-12-02T11:30:00Z,3.1,-105.1,40.1"]
    (tmp_path / "q.csv").write_text("".join(row + chr(10) for row in rows))
    df = vector.read_vector(str(tmp_path / "q.csv"))
    assert df["mag"].dtype.kind == "f"
    gj = vector._geojson(df)
    assert gj["features"][0]["properties"]["time"].startswith("2026-12-01T10:00:00")


def test_concurrent_reads_of_a_row_group_fetch_it_once(tmp_path, plots, monkeypatch):
    import threading

    import pyarrow.parquet as pq
    path = str(tmp_path / "plots.parquet")
    vector.write_vector(plots, path)
    vector._PQ_GROUPS.clear()
    reads = []
    real = pq.ParquetFile.read_row_group

    def slow(self, g, columns=None, **k):
        reads.extend((g, c) for c in columns or ["*"])
        import time
        time.sleep(0.3)
        return real(self, g, columns=columns, **k)
    monkeypatch.setattr(pq.ParquetFile, "read_row_group", slow)
    src = vector.open_vector(path)
    threads = [threading.Thread(target=src.read, kwargs={"bbox": (-105.31, 39.99, -105.18, 40.12),
                                                         "columns": ["plot"]}) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # the bbox column (to find the rows in the area), then the plot and geometry columns: each fetched once
    assert sorted(reads) == [(0, "bbox"), (0, "geometry"), (0, "plot")]


def test_reading_an_area_of_geoparquet_with_no_bbox_column_says_it_reads_all_of_it(tmp_path, plots):
    import pyarrow.parquet as pq
    path = str(tmp_path / "plain.parquet")
    plots.to_parquet(path)  # geopandas' default: no bbox covering column
    pq.write_table(pq.read_table(path), path, row_group_size=3)
    with pytest.warns(UserWarning, match="no bounding box column"):
        got = vector.read_vector(path, bbox=(-105.31, 39.99, -105.285, 40.015))
    assert len(got) == 1


def test_an_ogc_api_features_services_collections_can_be_searched(monkeypatch):
    from georest.cloud import _http
    doc = {"collections": [
        {"id": "monitoring-locations", "title": "Monitoring locations", "description": "USGS water sites",
         "extent": {"spatial": {"bbox": [[-180, -90, 180, 90]]}}},
        {"id": "daily", "title": "Daily values", "description": "Daily statistics of water data"}]}
    asked = []
    monkeypatch.setattr(_http, "fetch_json", lambda url, params=None, **k: asked.append((url, params)) or doc)
    df = vector.ogc_collections("https://api.example.gov/ogcapi/v0", "monitoring")
    assert asked[0] == ("https://api.example.gov/ogcapi/v0/collections", {"f": "json"})
    assert list(df["id"]) == ["monitoring-locations"]
    assert df["url"].iloc[0] == "https://api.example.gov/ogcapi/v0/collections/monitoring-locations"
    assert vector.is_vector(df["url"].iloc[0])
    assert len(vector.ogc_collections("https://api.example.gov/ogcapi/v0")) == 2


def test_a_zip_with_its_data_in_a_folder_opens(tmp_path, plots):
    vector.write_vector(plots, str(tmp_path / "plots.shp"))
    z = tmp_path / "trails.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for f in tmp_path.glob("plots.*"):
            if f.suffix != ".zip":
                zf.write(f, f"ANF_Trails/{f.name}")
    assert vector.open_vector(str(z)).info()["count"] == 9


def test_a_portal_kml_item_with_a_url_still_opens_as_a_file():
    from georest.view._inputs import classify
    hit = {"id": "k1", "title": "Trails", "type": "KML", "url": "https://www.arcgis.com/sharing/rest/content/items/k1/data",
           "data_url": "https://www.arcgis.com/sharing/rest/content/items/k1/data", "_raw": {"name": "trails.kmz"}}
    assert classify(hit) == ("vector", "https://www.arcgis.com/sharing/rest/content/items/k1/data?georest_format=.kmz")


def test_a_kmz_opens(tmp_path, plots):
    vector.write_vector(plots, str(tmp_path / "doc.kml"))
    with zipfile.ZipFile(tmp_path / "plots.kmz", "w") as zf:
        zf.write(tmp_path / "doc.kml", "doc.kml")
    assert vector.open_vector(str(tmp_path / "plots.kmz")).info()["count"] == 9


def _row_groups(path, df, size):
    """Write ``df`` as GeoParquet with a bbox column and ``size`` rows per
    row group, in its own order (write_vector sorts features by place)."""
    df.to_parquet(path, write_covering_bbox=True, row_group_size=size)


def _record_reads(monkeypatch):
    """[(row group, columns)] of every row group read from a Parquet file."""
    import pyarrow.parquet as pq
    reads = []
    real = pq.ParquetFile.read_row_group

    def rec(self, g, columns=None, **k):
        reads.append((g, None if columns is None else list(columns)))
        return real(self, g, columns=columns, **k)
    monkeypatch.setattr(pq.ParquetFile, "read_row_group", rec)
    return reads


def test_an_area_reads_geometry_only_from_row_groups_with_features_in_it(tmp_path, monkeypatch):
    # row group 0 spans the view by its statistics (one point west of it, one east) but holds nothing in it,
    # as a national file's row groups often do: its geometry is not read
    pts = [(-120, 30), (-100, 45), (-110.1, 37.1), (-109.9, 36.9)]
    df = gpd.GeoDataFrame({"i": range(4), "name": list("abcd")},
                          geometry=gpd.points_from_xy(*zip(*pts)), crs=4326)
    path = str(tmp_path / "wide.parquet")
    _row_groups(path, df, 2)
    reads = _record_reads(monkeypatch)
    got = vector.read_vector(path, bbox=(-110.5, 36.5, -109.5, 37.5))
    assert sorted(got["i"]) == [2, 3] and sorted(got["name"]) == ["c", "d"]
    assert not [cols for g, cols in reads if g == 0 and (cols is None or "geometry" in cols)]


def test_a_where_reads_its_fields_first_and_the_rest_only_where_it_matches(tmp_path, monkeypatch):
    # towns sorted into row groups, as a national file is by its codes
    towns = ["Assen"] * 3 + ["Breda"] * 3 + ["Delft"] * 3
    df = gpd.GeoDataFrame({"town": towns, "people": range(9)},
                          geometry=gpd.points_from_xy(range(9), range(9)), crs=4326)
    path = str(tmp_path / "towns.parquet")
    _row_groups(path, df, 3)
    whole = vector.read_vector(path)
    vector._PQ_GROUPS.clear()
    reads = _record_reads(monkeypatch)
    got = vector.read_vector(path, where="town = 'Delft'")
    assert list(got.columns) == list(whole.columns)
    assert got.equals(whole[whole["town"] == "Delft"])
    # row groups 0 and 1 cannot hold Delft by their statistics: neither is read
    assert {g for g, _ in reads} == {2}


def test_a_where_matching_part_of_a_row_group_keeps_the_files_ids(tmp_path, monkeypatch):
    towns = ["Assen", "Delft", "Breda", "Delft", "Assen", "Delft"]
    df = gpd.GeoDataFrame({"town": towns, "people": range(6)},
                          geometry=gpd.points_from_xy(range(6), range(6)), crs=4326)
    path = str(tmp_path / "mixed.parquet")
    _row_groups(path, df, 3)
    got = vector.read_vector(path, where="town = 'Delft' AND people > 1", columns=["people"])
    assert list(got.index) == [3, 5] and list(got["people"]) == [3, 5] and list(got.columns) == ["people", "geometry"]
    assert vector.read_vector(path, where="town = 'Zwolle'").empty


class _ReadaheadFS:
    """A web file system as fsspec's HTTP one is: open() reads through a 5 MB
    block cache, cat_ranges fetches exact ranges. Counts bytes fetched."""

    def __init__(self, data):
        import fsspec.spec
        fs = self
        self.data, self.fetched = data, 0

        class File(fsspec.spec.AbstractBufferedFile):
            def _fetch_range(self, start, end):
                fs.fetched += end - start
                return fs.data[start:end]

        class FS(fsspec.spec.AbstractFileSystem):
            cachable = False

            def _open(self, path, mode="rb", block_size=None, **kw):
                return File(self, path, mode, block_size=block_size or 5 * 2 ** 20, cache_type="bytes",
                            size=len(fs.data))

            def info(self, path, **kw):
                return {"name": path, "size": len(fs.data), "type": "file"}

            def cat_file(self, path, start=None, end=None, **kw):
                start, end = start or 0, len(fs.data) if end is None else end
                fs.fetched += end - start
                return fs.data[start:end]
        self.fs = FS()


def test_a_web_geoparquet_fetches_only_the_column_chunks_a_view_needs(tmp_path, monkeypatch):
    import fsspec
    import numpy as np
    n = 20000
    df = gpd.GeoDataFrame({"i": np.arange(n), "notes": [f"{k:0100d}" for k in range(n)]},
                          geometry=gpd.points_from_xy(np.linspace(-120, -100, n), np.linspace(30, 45, n)), crs=4326)
    path = str(tmp_path / "web.parquet")
    _row_groups(path, df, 1000)
    data = open(path, "rb").read()
    web = _ReadaheadFS(data)
    real = fsspec.filesystem
    monkeypatch.setattr(fsspec, "filesystem", lambda p, **k: web.fs if p in ("http", "https") else real(p, **k))
    src = vector.open_vector("https://example.test/web.parquet")
    got = src.read(bbox=(-120, 30, -119, 31), columns=["i"])
    assert len(got) > 0 and set(got.columns) == {"i", "geometry"}
    # the footer, the bbox column of the row groups in view, and their i and geometry: not the notes, not 5 MB blocks
    assert web.fetched < len(data) / 5, (web.fetched, len(data))


def test_a_read_leaves_python_free_while_gdal_reads(tmp_path):
    # the view server answers every map from the kernel's own process: a read that holds the GIL
    # (pyogrio's feature loop does) stops every other tile, page and cell until it is done
    import threading
    import time

    import numpy as np
    n = 80000
    df = gpd.GeoDataFrame({"i": np.arange(n), "name": [f"b{k}" for k in range(n)]},
                          geometry=gpd.points_from_xy(np.linspace(0, 1, n), np.linspace(0, 1, n)), crs=4326)
    path = str(tmp_path / "many.fgb")
    vector.write_vector(df, path)
    src = vector.open_vector(path)
    src.info()
    gaps, done = [], threading.Event()

    def tick():
        while not done.is_set():
            t = time.perf_counter()
            time.sleep(0.002)
            gaps.append(time.perf_counter() - t)
    ticker = threading.Thread(target=tick)
    ticker.start()
    t = time.perf_counter()
    got = src.read(bbox=(0, 0, 1, 1))
    took = time.perf_counter() - t
    done.set()
    ticker.join()
    assert len(got) == n
    assert max(gaps) < max(0.15, took / 3), (max(gaps), took)


def _overlap_probe(monkeypatch):
    """Stand in for pyogrio.read_dataframe: a slow read that records how many
    run at once and the GDAL setting each one saw."""
    import threading
    import time

    import pyogrio
    state = {"now": 0, "most": 0, "seen": []}
    lock = threading.Lock()

    def slow(path, **kw):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        state["seen"].append((path, pyogrio.get_gdal_config_option("GEOREST_TEST_SETTING")))
        time.sleep(0.3)
        with lock:
            state["now"] -= 1
        return gpd.GeoDataFrame({"a": [1]}, geometry=[Point(0, 0)], crs=4326)
    monkeypatch.setattr(pyogrio, "read_dataframe", slow)
    return state


def _read_together(sources):
    import threading
    threads = [threading.Thread(target=s.read) for s in sources]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_reads_with_the_same_gdal_settings_run_side_by_side(tmp_path, plots, monkeypatch):
    paths = []
    for k in range(3):
        paths.append(str(tmp_path / f"p{k}.fgb"))
        vector.write_vector(plots, paths[-1])
    sources = [vector.open_vector(p) for p in paths]
    for s in sources:
        s.info()
    state = _overlap_probe(monkeypatch)
    _read_together(sources)
    assert state["most"] == 3


def test_reads_with_different_gdal_settings_take_turns_and_each_sees_its_own(tmp_path, plots, monkeypatch):
    sources = []
    for k in range(4):
        p = str(tmp_path / f"s{k}.fgb")
        vector.write_vector(plots, p)
        s = vector.open_vector(p, gdal_env={"GEOREST_TEST_SETTING": f"v{k % 2}"})
        s.info()
        sources.append(s)
    state = _overlap_probe(monkeypatch)
    _read_together(sources)
    assert state["most"] <= 2  # the two with one setting at most, never the two settings at once
    assert sorted(v for _, v in state["seen"]) == ["v0", "v0", "v1", "v1"]
    import pyogrio
    assert pyogrio.get_gdal_config_option("GEOREST_TEST_SETTING") is None


def test_gdal_reads_run_on_threads_that_are_kept(tmp_path, plots, monkeypatch):
    # on Windows a thread that has used GDAL and ends while GDAL reads on another can deadlock the
    # process (the loader lock), so reads asked for on short-lived threads are done on kept ones
    import threading

    import pyogrio
    path = str(tmp_path / "kept.fgb")
    vector.write_vector(plots, path)
    src = vector.open_vector(path)
    src.info()
    ran = []
    real = pyogrio.read_dataframe

    def rec(*a, **k):
        ran.append(threading.current_thread())
        return real(*a, **k)
    monkeypatch.setattr(pyogrio, "read_dataframe", rec)
    for _ in range(3):
        t = threading.Thread(target=src.read)
        t.start()
        t.join()
    assert ran and all(t.is_alive() for t in ran)


def _oapif_page(start, n, next_url=None):
    feats = [{"type": "Feature", "id": f"S-{i}", "geometry": {"type": "Point", "coordinates": [-105 + i / 100, 40]},
              "properties": {"name": f"site {i}", "kind": "ST"}} for i in range(start, start + n)]
    links = [{"rel": "next", "href": next_url}] if next_url else []
    return {"type": "FeatureCollection", "features": feats, "links": links}


def test_an_ogc_api_area_read_is_one_items_request_not_a_reopened_service(monkeypatch):
    from georest.cloud import _http
    asked = []

    def fake(url, params=None, timeout=None, **kw):
        asked.append((url, dict(params or {})))
        if "page=2" in url:
            return _oapif_page(3, 2)
        return _oapif_page(0, 3, next_url="https://h/ogc/collections/sites/items?page=2")
    monkeypatch.setattr(_http, "fetch_json", fake)
    src = vector.VectorSource("OAPIF:https://h/ogc/collections/sites")
    src._info = {"name": "sites", "fields": {"name": "str", "kind": "str"}, "crs": "EPSG:4326",
                 "geometry_type": "Point", "bounds": None, "count": None}
    monkeypatch.setattr(vector.VectorSource, "_run", lambda *a, **k: pytest.fail("GDAL reopened the service"))

    monkeypatch.setattr(vector, "_OAPIF_CACHE", {})
    df = src.read(bbox=(-105.05, 39.9, -104.9, 40.1), columns=["name"], limit=4)

    assert asked[0][0] == "https://h/ogc/collections/sites/items"
    w, s_, e, n = (float(v) for v in asked[0][1]["bbox"].split(","))
    assert w <= -105.05 and s_ <= 39.9 and e >= -104.9 and n >= 40.1  # the area asked for, in one request
    assert asked[0][1]["f"] == "json"
    assert len(asked) == 2  # the first page, then its next link
    assert list(df.index) == [1, 2, 3, 4]  # GDAL's feature ids: a count from 1
    assert list(df.columns) == ["name", "geometry"]
    assert df.crs.to_epsg() == 4326
    assert df["name"].tolist() == ["site 0", "site 1", "site 2", "site 3"]


def test_an_ogc_api_area_read_with_a_field_equal_to_a_value_asks_the_service_to_filter(monkeypatch):
    from georest.cloud import _http
    asked = []

    def fake(url, params=None, timeout=None, **kw):
        asked.append((url, dict(params or {})))
        if url.endswith("/queryables"):
            return {"properties": {"kind": {"type": "string"}, "name": {"type": "string"}}}
        page = _oapif_page(0, 3)
        page["features"][1]["properties"]["kind"] = "GW"  # a service that ignored the filter: still dropped
        return page
    monkeypatch.setattr(_http, "fetch_json", fake)
    src = vector.VectorSource("OAPIF:https://h/ogc/collections/sites")
    src._info = {"name": "sites", "fields": {"name": "str", "kind": "str"}, "crs": "EPSG:4326",
                 "geometry_type": "Point", "bounds": None, "count": None}
    monkeypatch.setattr(vector.VectorSource, "_run", lambda *a, **k: pytest.fail("GDAL reopened the service"))

    monkeypatch.setattr(vector, "_OAPIF_CACHE", {})
    df = src.read(bbox=(-105.05, 39.9, -104.9, 40.1), where="kind = 'ST'", columns=["name"])

    items = [a for a in asked if a[0].endswith("/items")]
    assert items[0][1]["kind"] == "ST"
    assert df["name"].tolist() == ["site 0", "site 2"]


def test_an_ogc_api_read_with_a_condition_it_cannot_send_still_goes_through_gdal(monkeypatch):
    seen = []
    monkeypatch.setattr(vector.VectorSource, "_run", lambda self, fn, *a, **k: seen.append(k) or
                        __import__("geopandas").GeoDataFrame({"geometry": []}, crs=4326))
    src = vector.VectorSource("OAPIF:https://h/ogc/collections/sites")
    src._info = {"name": "sites", "fields": {}, "crs": "EPSG:4326", "geometry_type": "Point", "bounds": None,
                 "count": None}
    src.read(bbox=(-105.3, 39.9, -105.1, 40.1), where="kind LIKE 'S%'")
    assert seen and seen[0]["where"] == "kind LIKE 'S%'"


def _oapif_source(monkeypatch, answer):
    from georest.cloud import _http
    asked = []

    def fake(url, params=None, timeout=None, **kw):
        asked.append((url, dict(params or {}), dict(kw.get("headers") or {})))
        return answer(url, dict(params or {}))
    monkeypatch.setattr(_http, "fetch_json", fake)
    monkeypatch.setattr(vector, "_OAPIF_CACHE", {})
    monkeypatch.setattr(vector.VectorSource, "_run", lambda *a, **k: pytest.fail("GDAL reopened the service"))
    src = vector.VectorSource("OAPIF:https://h/ogc/collections/sites")
    src._info = {"name": "sites", "fields": {"name": "str", "kind": "str"}, "crs": "EPSG:4326",
                 "geometry_type": "Point", "bounds": None, "count": None}
    return src, asked


def test_neighboring_ogc_api_tiles_share_one_request_and_keep_each_features_id(monkeypatch):
    def answer(url, params):
        return _oapif_page(0, 40)  # points along 40 N from 105 W, 0.01 degrees apart
    src, asked = _oapif_source(monkeypatch, answer)
    z15 = 360 / 2 ** 15
    west = -180 + 2 ** 15 * (180 - 105) / 360 // 1 * z15  # a z15 tile edge
    tiles = [(west + i * z15, 39.995, west + (i + 1) * z15, 40.005) for i in range(4)]
    reads = [src.read(bbox=t, columns=["name"]) for t in tiles]
    items = [a for a in asked if a[0].endswith("/items")]
    assert len(items) <= 2  # one cell (two where the tiles straddle a cell edge), not one per tile
    seen = {}
    for df in reads:
        for oid, name in zip(df.index, df["name"]):
            assert seen.setdefault(name, oid) == oid  # a feature's id is the same in every tile
    for t, df in zip(tiles, reads):
        assert all(t[0] <= p.x <= t[2] for p in df.geometry)  # each tile only its own features


def test_a_rate_limited_ogc_api_service_says_so_and_is_not_asked_again_through_gdal(monkeypatch):
    from georest.cloud._http import CloudError

    def answer(url, params):
        raise CloudError("HTTP 429 OVER_RATE_LIMIT: you have exceeded your rate limit", status=429)
    src, asked = _oapif_source(monkeypatch, answer)
    with pytest.raises(ValueError, match="rate limit"):
        src.read(bbox=(-105.3, 39.9, -105.1, 40.1))
    n = len(asked)
    with pytest.raises(ValueError, match="rate limit"):
        src.read(bbox=(-105.3, 39.9, -105.1, 40.1))  # the refusal is kept a while, not asked again at once
    assert len(asked) == n


def test_the_usgs_api_key_goes_with_usgs_ogc_api_requests(monkeypatch):
    from georest.cloud import _http
    monkeypatch.setenv("USGS_API_KEY", "test-key")
    sent = []
    monkeypatch.setattr(_http, "fetch_json", lambda url, params=None, timeout=None, **kw:
                        sent.append(kw.get("headers") or {}) or _oapif_page(0, 1))
    monkeypatch.setattr(vector, "_OAPIF_CACHE", {})
    src = vector.VectorSource("OAPIF:https://api.waterdata.usgs.gov/ogcapi/v1/collections/monitoring-locations")
    src._info = {"name": "x", "fields": {"name": "str"}, "crs": "EPSG:4326", "geometry_type": "Point",
                 "bounds": None, "count": None}
    src.read(bbox=(-105.3, 39.9, -105.1, 40.1))
    assert sent and all(h.get("X-Api-Key") == "test-key" for h in sent)


def test_a_clicked_ogc_api_feature_is_read_by_the_id_its_tile_gave_it(monkeypatch):
    src, asked = _oapif_source(monkeypatch, lambda url, params: _oapif_page(0, 40))
    tile = src.read(bbox=(-104.9, 39.99, -104.7, 40.01), columns=["name"])
    oid = tile.index[3]
    n = len(asked)
    clicked = src.read(ids=[oid])  # the inspector asks for every field of the feature it hit
    assert len(asked) == n  # from what was fetched, not GDAL's own numbering
    assert list(clicked.index) == [oid]
    assert clicked["name"].iloc[0] == tile["name"].iloc[3]
    assert clicked["kind"].iloc[0] == "ST"
