"""The LCMS example notebook teaches the API the way a reader should.

usfs_lcms.ipynb is the LCMS example and doubles as its documentation: it
finds its places and releases with the module's own discovery, charts and
maps what it finds, and calls every public LCMS function of georest.usfs.
It is published with its output, so that output must be clean. Ported from
the LCMS half of the old usfs_examples test (itself from geeViz's
fsInsights_examples.ipynb, whose own test caught three ways it had taught
the wrong thing).
"""

import inspect
import json
import pathlib
import re
import unittest

NB = pathlib.Path(__file__).resolve().parents[1] / "examples" / "usfs_lcms.ipynb"


def _notebook():
    return json.loads(NB.read_text(encoding="utf-8"))


def _cells(kind):
    return ["".join(c["source"]) for c in _notebook()["cells"] if c["cell_type"] == kind]


def _public(module):
    """The public functions and constants a module defines itself."""
    names = getattr(module, "__all__", None) or [n for n in vars(module) if not n.startswith("_")]
    source = inspect.getsource(module)
    out = []
    for name in names:
        obj = getattr(module, name)
        if inspect.isfunction(obj) and obj.__module__ == module.__name__:
            out.append(name)
        elif name.isupper() and re.search(rf"^{name}\s*[:=]", source, re.M):  # defined here, not imported
            out.append(name)
    return out


class LcmsExampleNotebookTest(unittest.TestCase):
    def test_calls_name_their_module_like_the_other_providers(self):
        """lcms.lcms_summary carries its module, as edw.search_edw_services and
        waterdata.get_daily_values do. The flat fs.lcms_summary spelling came
        from geeViz's fsInsights."""
        code = "\n".join(_cells("code"))
        self.assertIn("from georest.usfs import", code)
        self.assertRegex(code, r"\blcms\.lcms_summary\(")
        self.assertNotRegex(code, r"\bfs\.\w+")
        self.assertNotRegex(code, r"import[^\n]*\b_\w+|\._\w+\b")

    def test_it_calls_every_public_lcms_function(self):
        """The reference part covers the whole LCMS API: lcms, lcms_ee, and
        align's LCMS functions and constants."""
        from georest.usfs import align, lcms, lcms_ee

        code = "\n".join(_cells("code"))
        for module, alias in ((lcms, "lcms"), (lcms_ee, "lcms_ee")):
            for name in _public(module):
                with self.subTest(name=f"{alias}.{name}"):
                    self.assertIsNotNone(re.search(rf"\b{alias}\.{name}\b", code), f"{alias}.{name} is never used")
        for name in ("TREE_CLASSES", "COMPARISON_CAVEATS", "lcms_tree_area", "compare_area",
                     "summarize_comparison"):
            with self.subTest(name=f"align.{name}"):
                self.assertIsNotNone(re.search(rf"\balign\.{name}\b", code), f"align.{name} is never used")

    def test_nothing_points_back_at_geeviz_fsinsights(self):
        everything = "\n".join(_cells("code") + _cells("markdown"))
        self.assertNotIn("fsInsights", everything)
        self.assertNotIn(".geeViz/", everything)

    def test_no_old_notebook_names(self):
        everything = "\n".join(_cells("code") + _cells("markdown"))
        for old in ("usfs_examples", "fia_examples", "guide_forest_inventory", "edw_examples",
                    "services_examples", "guide_imagery_services", "geoview_starter", "stac_to_geoview"):
            with self.subTest(old=old):
                self.assertNotIn(old, everything)

    def test_no_output_is_cut_short(self):
        code = "\n".join(_cells("code"))
        self.assertIsNone(re.search(r"str\(e\)\[:\d+\]", code))

    def test_earth_engine_is_only_imported_where_it_is_used(self):
        """ee and geeViz are optional, so they are imported inside the cells
        tagged earth-engine, never at the top of the notebook, and those cells
        check for Earth Engine instead of failing without it."""
        first = _cells("code")[0]
        self.assertNotIn("import ee", first)
        self.assertNotIn("geeViz", first)
        cells = [c for c in _notebook()["cells"] if c["cell_type"] == "code"]
        for cell in cells:
            src = "".join(cell["source"])
            if "import ee" in src or "geeViz" in src or "lcms_ee.lcms_ee_collection" in src:
                with self.subTest(cell=src.splitlines()[0]):
                    self.assertIn("earth-engine", cell["metadata"].get("tags", []))
                    self.assertIn("EE_READY", src)

    def test_it_finds_its_data_charts_it_and_maps_it(self):
        """Places and releases from the module's discovery; the image services
        from a portal search; line charts over the years; a time lapse with a
        Sankey of transitions, on georest's own map."""
        code = "\n".join(_cells("code"))
        self.assertRegex(code, r"lcms\.lcms_summary_areas\(")
        self.assertRegex(code, r"lcms\.latest_release\(")
        self.assertRegex(code, r"portal\.searchPortal\([^)]*LCMS")
        self.assertGreaterEqual(len(re.findall(r"\bpx\.line\(", code)), 3)
        self.assertIn("from georest.view import Map", code)
        self.assertNotIn("folium", code)
        self.assertRegex(code, r"Map\.addTimeLapse\(")
        self.assertIn("'sankey': True", code)
        self.assertGreaterEqual(code.count("Map.view()"), 2)

    def test_lcms_and_fia_are_reported_apart(self):
        """LCMS areas come from a classified map and FIA's from a sample: the
        notebook says which is which, gives FIA's error and plots, and never
        presents an unreliable FIA row as a result."""
        code = "\n".join(_cells("code"))
        md = "\n".join(_cells("markdown"))
        self.assertIn("classified map", md)
        self.assertIn("not an error", md)
        self.assertIn("fia_se_pct", code)
        self.assertIn("fia_plots", code)
        self.assertIn("~crook_fia['unreliable']", code)
        self.assertIn("Too uncertain", code)

    def test_every_code_cell_was_run_and_saved_clean(self):
        cells = [c for c in _notebook()["cells"] if c["cell_type"] == "code"]
        for i, cell in enumerate(cells):
            with self.subTest(cell=i):
                self.assertIsNotNone(cell.get("execution_count"), "cell was never run")
                for out in cell.get("outputs", []):
                    self.assertNotEqual(out.get("output_type"), "error")
                    self.assertFalse(out.get("output_type") == "stream" and out.get("name") == "stderr",
                                     "".join(out.get("text", "")))

    def test_it_types_no_data_urls(self):
        from .test_docs_find_data import _typed

        code = "\n".join(_cells("code"))
        self.assertEqual([u for u in _typed(code) if not u.endswith("://")], [])

    def test_house_style(self):
        everything = "\n".join(_cells("code") + _cells("markdown"))
        self.assertNotIn("—", everything)  # no em dashes
        self.assertIsNone(re.search(r"^#+\s*\d+\.", "\n".join(_cells("markdown")), re.M))  # no numbered sections


if __name__ == "__main__":
    unittest.main()
