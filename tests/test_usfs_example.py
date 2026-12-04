"""The usfs example notebook teaches the API the way a reader should.

It is the only example for usfs and doubles as its documentation, so
there is no second example to notice when it drifts. Ported from geeViz's
fsInsights_examples.ipynb, whose own test caught three ways it had taught
the wrong thing.
"""

import json
import pathlib
import re
import unittest

NB = pathlib.Path(__file__).resolve().parents[1] / "examples" / "usfs_examples.ipynb"


def _cells(kind):
    nb = json.loads(NB.read_text(encoding="utf-8"))
    return ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == kind]


class ExampleNotebookTest(unittest.TestCase):
    def test_calls_name_their_module_like_the_other_providers(self):
        """fia.estimate and lcms.lcms_summary carry their module, as
        edw.search_edw_services and waterdata.get_daily_values do. The flat
        fs.estimate spelling came from geeViz's fsInsights."""
        code = "\n".join(_cells("code"))
        self.assertIn("from georest.usfs import", code)
        self.assertRegex(code, r"\bfia\.estimate\(")
        self.assertNotRegex(code, r"\bfs\.\w+")

    def test_nothing_points_back_at_geeviz_fsinsights(self):
        everything = "\n".join(_cells("code") + _cells("markdown"))
        self.assertNotIn("fsInsights", everything)
        self.assertNotIn(".geeViz/", everything)

    def test_it_shows_a_combined_estimate_across_states(self):
        code = "\n".join(_cells("code"))
        self.assertRegex(code, r"fia\.estimate\(\[[^\]]+\]")

    def test_no_output_is_cut_short(self):
        code = "\n".join(_cells("code"))
        self.assertIsNone(re.search(r"str\(e\)\[:\d+\]", code))

    def test_earth_engine_is_only_imported_where_it_is_used(self):
        """ee and geeViz are optional, so they are imported inside the
        RUN_EE cells, never at the top of the notebook."""
        first = _cells("code")[0]
        self.assertNotIn("import ee", first)
        self.assertNotIn("geeViz", first)

    def test_it_maps_fia_plots_and_says_where_they_really_are(self):
        """fia.plots on maps, and never without saying the locations are
        perturbed and partly swapped: a reader must not take a dot for a
        stand."""
        code = "\n".join(_cells("code"))
        md = "\n".join(_cells("markdown"))
        self.assertRegex(code, r"\bfia\.plots\(")
        self.assertGreaterEqual(code.count("Map.view()"), 5)  # LCMS's one and FIA's four
        self.assertIn("perturbed", md)
        self.assertIn("swapped", md)
        self.assertIn("805", code)   # half a mile, in meters: the circles most plots are within
        self.assertIn("1609", code)  # a mile

    def test_it_shows_estimates_as_charts_tables_and_maps(self):
        """A full suite: charts with their errors, a series over the
        evaluations, a ratio (per acre), and each plot's part mapped."""
        code = "\n".join(_cells("code"))
        self.assertRegex(code, r"\bfia\.plot_values\(")
        self.assertGreaterEqual(len(re.findall(r"\bpx\.\w+\(", code)), 4)  # charts
        self.assertIn("most_recent=False", code)  # every evaluation, for a series over time
        self.assertIn("sdenom=", code)  # a ratio: per acre
        self.assertIn("error_x", code)  # errors drawn, not only numbers
        self.assertGreaterEqual(code.count("Map.view()"), 6)

    def test_it_maps_each_plots_dominant_species_in_its_own_color(self):
        code = "\n".join(_cells("code"))
        self.assertRegex(code, r"plot_values\([^)]*rselected='Species'")
        # one layer of the plots, each in its species' color (classProperty), not a layer per species
        cell = next(c for c in _cells("code") if "SPECIES_COLORS" in c)
        self.assertEqual(cell.count("Map.addLayer("), 1)
        self.assertIn("'classProperty': 'species'", cell)
        self.assertGreaterEqual(code.count("Map.view()"), 7)

    def test_plots_are_charted_in_a_drawn_area_as_classes_sums_and_numbers(self):
        cell = next(c for c in _cells("code") if "turnOnUserDefinedAreaCharting" in c and "contribution" in c)
        self.assertIn("'chartField': 'species'", cell)
        self.assertIn("'chartStatistic': 'sum', 'chartValueField': 'contribution'", cell)
        self.assertIn("'chartField': 'short tons of carbon per acre'", cell)

    def test_an_estimate_is_mapped_with_its_uncertainty(self):
        code = "\n".join(_cells("code"))
        self.assertIn("unreliable", code)
        self.assertRegex(code, r"Too uncertain")


if __name__ == "__main__":
    unittest.main()
