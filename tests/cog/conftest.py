"""COG fixtures: small files written with write_cog, and one local HTTP file
server that stands in for every remote kind.

GDAL reaches the server as plain https (/vsicurl/), as S3 (AWS_S3_ENDPOINT
pointed at it, path style, unsigned) and as Google Cloud Storage
(CPL_GS_ENDPOINT, unsigned), so the s3:// and gs:// paths are exercised
offline. A request for /bkt/<name> serves <name>.
"""
import http.server
import io
import os
import threading

import numpy as np
import pytest

pytest.importorskip("rio_tiler")
pytest.importorskip("rio_cogeo")

import rasterio  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from georest.cog import write_cog  # noqa: E402

# 5070 (CONUS Albers), 30 m, somewhere in Colorado
ORIGIN = (-760000.0, 1990000.0)
TRANSFORM = from_origin(ORIGIN[0], ORIGIN[1], 30, 30)
CLASSES = {"landcover": {1: ("Forest", "#228b22"), 2: ("Water", "#1f78b4")}}
BUCKET = "bkt"


def landcover(n=64, seed=0):
    rng = np.random.default_rng(seed)
    a = rng.integers(1, 3, (n, n)).astype("uint8")
    a[:4, :4] = 0  # nodata corner
    return a


def write_landcover(path, n=64, seed=0):
    return write_cog(landcover(n, seed)[None], path, TRANSFORM, "EPSG:5070", band_names=["landcover"], nodata=0,
                     classes=CLASSES)


def write_plain(path, n=600, seed=0):
    """A stripped GeoTIFF: not a COG."""
    with rasterio.open(path, "w", driver="GTiff", width=n, height=n, count=1, dtype="uint8", crs="EPSG:5070",
                       transform=TRANSFORM, nodata=0) as ds:
        ds.write(landcover(n, seed)[None])
    return str(path)


@pytest.fixture
def cog_tif(tmp_path):
    return write_landcover(tmp_path / "lc.tif")


@pytest.fixture
def plain_tif(tmp_path):
    return write_plain(tmp_path / "plain.tif")


class FileServer:
    def __init__(self, root):
        self.root = str(root)
        self.no_length = False
        self.requests = []
        server = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            # HTTP/1.1 keep-alive, as real object stores answer: GDAL keeps
            # connections open between reads, and an HTTP/1.0 server that
            # closes them leaves GDAL waiting on a dead connection
            protocol_version = "HTTP/1.1"

            def __init__(h, *a, **k):
                super().__init__(*a, directory=server.root, **k)

            def log_message(h, fmt, *a):
                server.requests.append((h.command, h.path, h.headers.get("Range")))

            def translate_path(h, path):
                path = path.split("?")[0]
                if path.startswith("/" + BUCKET + "/"):
                    path = path[len(BUCKET) + 1:]
                return super().translate_path(path)

            def send_head(h):
                f = h.translate_path(h.path)
                if not os.path.isfile(f):
                    h.send_error(404)
                    return None
                with open(f, "rb") as fh:
                    data = fh.read()
                rng = h.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    a, b = rng[6:].split("-")
                    a = int(a)
                    b = min(int(b) if b else len(data) - 1, len(data) - 1)
                    h.send_response(206)
                    h.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                    body = data[a:b + 1]
                else:
                    h.send_response(200)
                    body = data
                # no_length: a server whose HEAD does not report the size
                # (range reads still carry their own length)
                if server.no_length and h.command == "HEAD":
                    h.send_header("Connection", "close")
                    h.close_connection = True
                else:
                    h.send_header("Content-Length", str(len(body)))
                h.send_header("Accept-Ranges", "bytes")
                h.end_headers()
                return io.BytesIO(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def path(self, name):
        return os.path.join(self.root, name)

    def https(self, name):
        return f"http://127.0.0.1:{self.port}/{name}", {}

    def vsicurl(self, name):
        return f"/vsicurl/http://127.0.0.1:{self.port}/{name}", {}

    def s3(self, name):
        return f"s3://{BUCKET}/{name}", {"AWS_S3_ENDPOINT": f"127.0.0.1:{self.port}", "AWS_HTTPS": "NO",
                                         "AWS_VIRTUAL_HOSTING": "FALSE", "AWS_NO_SIGN_REQUEST": "YES"}

    def gs(self, name):
        return f"gs://{BUCKET}/{name}", {"CPL_GS_ENDPOINT": f"http://127.0.0.1:{self.port}/",
                                         "GS_NO_SIGN_REQUEST": "YES"}

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


#: every way a remote file is reached; each returns (src, gdal_env)
REMOTE_KINDS = ["https", "vsicurl", "s3", "gs"]


@pytest.fixture
def http_files(tmp_path):
    root = tmp_path / "served"
    root.mkdir()
    srv = FileServer(root)
    yield srv
    srv.stop()


@pytest.fixture(params=["local"] + REMOTE_KINDS)
def reach(request, http_files):
    """A function name -> (src, gdal_env) for a file already in
    http_files.root, reached one of the five ways."""
    kind = request.param
    if kind == "local":
        return kind, lambda name: (http_files.path(name), {})
    return kind, getattr(http_files, kind)
