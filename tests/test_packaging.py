"""Guards on the package structure introduced by the georest restructure.

These are cheap, offline, and protect invariants that are easy to break
silently: the top-level re-export identity, and which third-party imports each
subpackage may use.
"""
from __future__ import annotations

import ast
import pathlib
import unittest

import georest
from georest.esri import portal, services
from georest.usfs import edw


class TestReExports(unittest.TestCase):
    def test_reexports_are_the_same_objects(self):
        """georest.edw must BE georest.usfs.edw, not a copy.

        tests/support.py patches the network layer with setattr() on the
        module object. If the two import paths yielded distinct modules, a
        patch applied via one would silently fail to apply to the other.
        """
        self.assertIs(georest.edw, edw)
        self.assertIs(georest.portal, portal)
        self.assertIs(georest.services, services)

    def test_from_import_goes_through_pep562(self):
        from georest import edw as lazy_edw
        self.assertIs(lazy_edw, edw)

    def test_subpackage_is_reachable_both_ways(self):
        """`from georest import usfs` and `georest.usfs` agree, and
        both are the package `edw` actually lives in."""
        from georest import usfs as imported
        self.assertIs(imported, georest.usfs)
        self.assertIs(imported.edw, edw)

    def test_dunder_all_is_resolvable(self):
        for name in georest.__all__:
            if name != "__version__":
                with self.subTest(name=name):
                    self.assertTrue(hasattr(georest, name))

    def test_unknown_attribute_still_raises(self):
        with self.assertRaises(AttributeError):
            georest.no_such_module  # noqa: B018 - the attribute access IS the test

    def test_http_is_not_reexported_at_top_level(self):
        """_http is private; it should only be reachable via the full path."""
        with self.assertRaises(AttributeError):
            georest._http  # noqa: B018 - the attribute access IS the test

    def test_private_modules_are_not_lazily_exported(self):
        for name in ("_http", "_ogc", "_core"):
            with self.subTest(name=name):
                self.assertNotIn(name, georest._LAZY)
                self.assertNotIn(name, georest.__all__)

    def test_usgs_reexports_are_the_same_objects(self):
        """Same identity rule as esri: tests patch `_ogc` by setattr, and
        `georest.waterdata` must be the module that actually calls it."""
        from georest.usgs import waterdata
        self.assertIs(georest.waterdata, waterdata)
        from georest import usgs
        self.assertIs(usgs, georest.usgs)
        self.assertIs(usgs.waterdata, waterdata)

    def test_cloud_subpackage_is_reachable_both_ways(self):
        """`georest.cloud` resolves lazily and is the same module object as
        `from georest import cloud`; its transports stay private."""
        from georest import cloud
        self.assertIs(cloud, georest.cloud)
        self.assertEqual(cloud.__name__, "georest.cloud")
        # tests patch `fetch_json` by setattr on the module that calls it, so
        # the top-level alias must be that very module object.
        from georest.cloud import stac
        self.assertIs(georest.stac, stac)
        self.assertIs(cloud.stac, stac)
        for private in ("_http", "_frames"):
            self.assertNotIn(private, cloud.__all__)
            self.assertNotIn(private, georest._LAZY)

    def test_version_is_pep440ish(self):
        self.assertRegex(georest.__version__, r"^\d+\.\d+\.\d+")


class TestUserAgent(unittest.TestCase):
    def test_user_agent_tracks_the_package_version(self):
        """It read "hostedServiceTools/1.0" for a while - a dead project name
        sent on every outbound request. Keep it pinned to the real version."""
        from georest.esri import _http
        from georest.usgs import _http as usgs_http
        self.assertIn(f"georest/{georest.__version__}", _http._USER_AGENT)
        self.assertEqual(usgs_http._USER_AGENT, _http._USER_AGENT)
        from georest.cloud import _http as cloud_http
        self.assertEqual(cloud_http._USER_AGENT, _http._USER_AGENT)


class TestAttribution(unittest.TestCase):
    """Every shipped module carries the same copyright and license header."""

    EXPECTED = "Copyright 2026 Ryan Rock and Ian Housman"
    #: Modules Lila Leatherman wrote carry her name instead (georest.cloud).
    AUTHORS = (EXPECTED, "Copyright 2026 Lila Leatherman and Ian Housman")

    def test_every_module_has_a_consistent_header(self):
        root = pathlib.Path(georest.__file__).parent
        for path in sorted(root.rglob("*.py")):
            with self.subTest(module=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertTrue(any(a in text for a in self.AUTHORS), "no copyright line")
                self.assertIn("Apache License, Version 2.0", text)


class TestCliHelp(unittest.TestCase):
    def test_help_text_excludes_the_license_header(self):
        """The license lives in the module docstring, which argparse would
        otherwise dump into --help. Regressed once; guarded now."""
        from georest.esri.cli import check_themes
        self.assertNotIn("Apache License", check_themes._HELP)
        self.assertNotIn("Copyright", check_themes._HELP)
        self.assertIn("_SERVICE_THEMES", check_themes._HELP)

    def test_help_text_keeps_the_usage_examples_indented(self):
        """The default argparse formatter reflows these into one paragraph."""
        from georest.esri.cli import check_themes
        self.assertIn("    georest-check-themes --emit", check_themes._HELP)


class TestNoThirdPartyImports(unittest.TestCase):
    """esri uses only the standard library; usgs, usfs and noaa may add
    pandas, and usfs Earth Engine, only inside functions."""

    ALLOWED = {
        "__future__", "argparse", "ast", "base64", "collections", "contextlib",
        "dataclasses", "datetime", "difflib", "hashlib", "html", "http", "importlib", "ipaddress",
        "io", "json", "logging", "math", "os", "pathlib", "pkgutil", "queue", "re", "secrets", "sys", "threading",
        "time", "typing", "unittest",
        "urllib", "uuid", "warnings", "webbrowser", "xml", "georest", "functools", "shutil", "copy", "heapq",
    }
    #: usfs returns DataFrames, and its LCMS-over-a-geometry path uses
    #: Earth Engine, the optional "ee" extra.
    USFS_EXTRA = {"pandas", "ee"}
    #: usgs returns DataFrames too, but has no Earth Engine path.
    USGS_EXTRA = {"pandas"}
    #: fema.openfema returns DataFrames; fema.nfhl stays stdlib-only.
    FEMA_EXTRA = {"pandas"}
    #: noaa returns DataFrames, with no Earth Engine path.
    NOAA_EXTRA = {"pandas"}
    #: view serves pages from the standard library; IPython is optional.
    #: sources: the interface every output is written against; numpy and
    #: pandas only, so it never needs a raster or service library.
    SOURCES_EXTRA = {"numpy", "pandas", "abc", "concurrent"}
    #: cog: rasterio, rio-tiler, rio-cogeo (in georest's dependencies)
    COG_EXTRA = SOURCES_EXTRA | {"rasterio", "rio_tiler", "rio_cogeo", "warnings"}
    VIEW_EXTRA = {"socket", "socketserver", "ipaddress", "mimetypes", "shutil", "string", "copy", "calendar", "atexit",
                  "IPython",
                  # google.colab, only inside the function that asks Colab's
                  # port proxy for the server's URL
                  "google"}
    #: cloud returns DataFrames; pandas is imported inside functions.
    #: find_collections asks several catalogs at once (concurrent.futures);
    #: coverage samples footprints with numpy (pandas brings it).
    #: sourcecoop.files lists a dataset's files through fsspec (data.source.coop speaks S3).
    #: _http verifies TLS with certifi's roots too, when certifi is there.
    CLOUD_EXTRA = {"pandas", "concurrent", "numpy", "fsspec", "fnmatch", "ssl", "certifi"}
    #: weather (hrrr, windninja, downscale): GRIB2 and COGs with rasterio;
    #: google-cloud-storage only to write gs://, IPython only for the
    #: notebook status bar, both inside functions
    #: scikit-learn only for learn's random forest, inside the function.
    HRRR_EXTRA = COG_EXTRA | {"google", "IPython", "glob", "shutil", "subprocess", "tempfile", "sklearn"}
    #: multidim (Zarr, NetCDF, HDF5, Kerchunk): rasterio as cog does; xarray,
    #: fsspec (Kerchunk references) and pyproj (CF grid mappings) inside
    #: functions; zarr and asyncio for a remote store's chunk cache (a store
    #: wrapper), inside the function that opens the store
    MULTIDIM_EXTRA = COG_EXTRA | {"xarray", "fsspec", "pyproj", "io", "zarr", "asyncio"}

    def _allowed_for(self, path):
        # the view server's vector routes answer from georest.vector's tables
        if path.name in ("_vectorroutes.py", "_vectorlayer.py") and "view" in path.parts:
            return self.ALLOWED | self.VIEW_EXTRA | {"shapely", "pandas", "numpy"}
        # georest.frames turns esri's GeoJSON into DataFrames; it is the one
        # module outside usgs/usfs that may import pandas (inside to_frame).
        if path.name == "frames.py" and path.parent.name == "georest":
            return self.ALLOWED | {"pandas"}
        # georest.report writes tables and charts: pandas, numpy and plotly, imported when used.
        if path.name == "report.py" and path.parent.name == "georest":
            return self.ALLOWED | {"pandas", "numpy", "plotly"}
        # georest._progress: the status bar shared by the downloads and the
        # searches; IPython only inside the functions that draw it in a notebook
        if path.name == "_progress.py" and path.parent.name == "georest":
            return self.ALLOWED | {"IPython"}
        # georest.discover asks every source at once, each in its own thread.
        if path.name == "discover.py" and path.parent.name == "georest":
            return self.ALLOWED | {"queue", "concurrent", "pandas"}
        # georest.mcp is the optional MCP server ("georest[mcp]"): it may use
        # the mcp SDK, and pandas through the clients it wraps.
        if "mcp" in path.parts:
            return self.ALLOWED | {"mcp", "pandas", "functools", "ipaddress", "socket"}
        if "usfs" in path.parts:
            return self.ALLOWED | self.USFS_EXTRA
        if "usgs" in path.parts:
            return self.ALLOWED | self.USGS_EXTRA
        if "fema" in path.parts:
            return self.ALLOWED | self.FEMA_EXTRA
        if "noaa" in path.parts:
            return self.ALLOWED | self.NOAA_EXTRA
        # georest.view (geoView): a local server and pages, standard library
        # only; IPython only inside the function that shows a notebook frame
        if "view" in path.parts:
            return self.ALLOWED | self.VIEW_EXTRA
        if "sources" in path.parts:
            return self.ALLOWED | self.SOURCES_EXTRA
        if "multidim" in path.parts:
            return self.ALLOWED | self.MULTIDIM_EXTRA
        if "cog" in path.parts:
            return self.ALLOWED | self.COG_EXTRA
        if "cloud" in path.parts:
            return self.ALLOWED | self.CLOUD_EXTRA
        # georest.storage writes and reads every store through fsspec, and
        # georest.tiles reads ArcGIS legend swatches with Pillow, both inside
        # functions
        # georest.vector reads every vector format (pyogrio, pyarrow,
        # geopandas, shapely, pyproj), inside functions
        if path.name == "vector.py" and path.parent.name == "georest":
            return self.ALLOWED | {"geopandas", "pyogrio", "pyarrow", "shapely", "pyproj", "pandas", "numpy",
                                   "sqlite3", "tempfile", "fsspec", "concurrent", "gzip", "zipfile"}
        if path.name == "storage.py" and path.parent.name == "georest":
            return self.ALLOWED | {"fsspec", "shutil", "contextlib", "rasterio"}
        # georest.tilearchive reads PMTiles (pmtiles) by range and MBTiles
        # (sqlite3), inside functions
        if path.name == "tilearchive.py" and path.parent.name == "georest":
            return self.ALLOWED | {"pmtiles", "sqlite3", "gzip"}
        if path.name == "tiles.py" and path.parent.name == "georest":
            return self.ALLOWED | {"PIL", "hashlib", "base64"}
        if path.name == "lidar.py" and path.parent.name == "georest":
            return self.ALLOWED | self.COG_EXTRA | {"laspy", "concurrent", "tempfile", "struct", "scipy"}
        if "weather" in path.parts:
            return self.ALLOWED | self.HRRR_EXTRA
        return self.ALLOWED

    def test_package_imports_only_stdlib(self):
        root = pathlib.Path(georest.__file__).parent
        checked = 0
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            checked += 1
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        with self.subTest(file=path.name, module=top):
                            self.assertIn(top, self._allowed_for(path))
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    top = (node.module or "").split(".")[0]
                    if top:
                        with self.subTest(file=path.name, module=top):
                            self.assertIn(top, self._allowed_for(path))
        self.assertGreaterEqual(checked, 6, "expected to scan the whole package")

    def test_earth_engine_is_never_imported_at_module_level(self):
        """ee is optional: importing georest must work without it. So it
        may only be imported inside a function, never at a module's top."""
        root = pathlib.Path(georest.__file__).parent
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [(node.module or "").split(".")[0]]
                with self.subTest(file=path.name):
                    self.assertNotIn("ee", names)

    def test_ipython_is_only_imported_inside_a_function(self):
        """georest.view shows a notebook frame when IPython is there; importing
        georest.view must work without it."""
        root = pathlib.Path(georest.__file__).parent
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [(node.module or "").split(".")[0]]
                with self.subTest(file=path.name):
                    self.assertNotIn("IPython", names)

    def test_view_is_part_of_the_package(self):
        from georest import view
        self.assertTrue(pathlib.Path(view.STATIC_DIR).is_dir())

    #: What ``pip install georest`` brings: pandas for tables; numpy, rasterio
    #: (GDAL), rio-tiler and rio-cogeo for rasters, COGs and weather;
    #: fsspec with gcsfs, s3fs and adlfs for every store (georest.storage);
    #: google-cloud-storage, which geeViz uses; Pillow for tile legends;
    #: scikit-learn for learned downscaling; xarray, zarr, h5netcdf and h5py
    #: for multidimensional rasters (georest.multidim); pmtiles for PMTiles archives. WindNinja is a separate program, found on the machine.
    RUNTIME = {"pandas", "numpy", "rasterio", "rio-tiler", "rio-cogeo", "google-cloud-storage", "scikit-learn",
               "laspy", "lazrs", "pillow", "fsspec", "gcsfs", "s3fs", "adlfs", "scipy", "geopandas", "pyogrio",
               "pyarrow", "shapely", "pyproj", "xarray", "zarr", "h5netcdf", "h5py", "pmtiles"}

    def _pyproject(self):
        import tomllib
        root = pathlib.Path(georest.__file__).resolve().parents[2]
        path = root / "pyproject.toml"
        if not path.exists():
            self.skipTest("not a source checkout")
        return tomllib.loads(path.read_text(encoding="utf-8"))

    def test_declared_runtime_dependencies(self):
        import re as _re
        deps = self._pyproject()["project"]["dependencies"]
        names = {_re.split(r"[<>=!~;\s\[]", r, maxsplit=1)[0].lower() for r in deps}
        self.assertEqual(names, self.RUNTIME)

    def test_the_old_extras_still_install_and_add_nothing(self):
        # georest[cog] and georest[hrrr] (geeViz asks for the latter) keep working
        extras = self._pyproject()["project"]["optional-dependencies"]
        self.assertEqual(extras.get("cog"), [])
        self.assertEqual(extras.get("hrrr"), [])


class TestThemeHelpersMoved(unittest.TestCase):
    """VALID_THEMES/theme_drift moved from tests.support into edw so the
    shipped CLI could stop importing the test suite. Both paths must work."""

    def test_available_on_edw(self):
        self.assertTrue(edw.VALID_THEMES)
        self.assertTrue(callable(edw.theme_drift))

    def test_support_reexport_is_the_same_object(self):
        from .support import VALID_THEMES, theme_drift
        self.assertIs(VALID_THEMES, edw.VALID_THEMES)
        self.assertIs(theme_drift, edw.theme_drift)

    def test_every_themed_entry_uses_a_valid_theme(self):
        bad = {name: meta.get("theme")
               for name, meta in edw._SERVICE_THEMES.items()
               if meta.get("theme") not in edw.VALID_THEMES}
        self.assertEqual(bad, {})


class TestVersionSingleSource(unittest.TestCase):
    def test_pyproject_reads_version_from_the_package(self):
        """hatchling must point at the one place __version__ is defined."""
        root = pathlib.Path(__file__).resolve().parent.parent
        pyproject = root / "pyproject.toml"
        if not pyproject.exists():
            self.skipTest("running from an installed copy, not the repo")
        text = pyproject.read_text(encoding="utf-8")
        self.assertRegex(text, r'path\s*=\s*"src/georest/__init__\.py"')
        # The wheel cannot be built without this; see the plan's step 3.
        self.assertRegex(text, r'packages\s*=\s*\["src/georest"\]')
        self.assertNotRegex(text, r'^\s*version\s*=\s*"', )

    def test_no_duplicate_version_in_subpackage(self):
        from georest import esri, usgs
        for package in (esri, usgs):
            with self.subTest(package=package.__name__):
                self.assertFalse(hasattr(package, "__version__"))


if __name__ == "__main__":
    unittest.main()


class TestSourcesStayLight(unittest.TestCase):
    def test_importing_sources_loads_no_raster_library(self):
        """georest.sources is the interface every output uses; importing it
        must not pull in rasterio or rio-tiler, which an import of the view must not pay for."""
        import subprocess
        import sys
        code = ("import sys, georest.sources; "
                "print(sorted(m for m in ('rasterio', 'rio_tiler', 'rio_cogeo') if m in sys.modules))")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")
