"""georest.report: one self-contained HTML page of findings, tables, charts and maps."""
import re

import pandas as pd
import pytest

from georest import report


def test_a_report_has_its_title_text_and_sources(tmp_path):
    r = report.Report("Snow in the Front Range", subtitle="Winter 2024")
    r.text("Snow covered **62%** of the area on *January 31*, see [MODIS](https://example.org/modis).\n\n"
           "- first\n- second")
    r.source("MODIS Snow Cover Daily", "https://example.org/modis", "Planetary Computer, modis-10A1-061")
    path = r.save(tmp_path / "snow.html")
    html = path.read_text(encoding="utf-8")
    assert "<title>Snow in the Front Range</title>" in html
    assert "<h1>Snow in the Front Range</h1>" in html and "Winter 2024" in html
    assert "<strong>62%</strong>" in html and "<em>January 31</em>" in html
    assert '<a href="https://example.org/modis">MODIS</a>' in html
    assert "<li>first</li>" in html and "<li>second</li>" in html
    assert "Planetary Computer, modis-10A1-061" in html


def test_text_is_escaped():
    r = report.Report("t")
    r.text("a <script>alert(1)</script> & b")
    html = r.html()
    assert "<script>alert" not in html and "&lt;script&gt;" in html and "&amp; b" in html


def test_a_table_formats_numbers_and_keeps_every_row():
    df = pd.DataFrame({"class": ["Snow", "Land"], "area_km2": [1234.5678, 0.04], "pixels": [1200000, 3]})
    r = report.Report("t")
    r.table(df, caption="Area by class")
    html = r.html()
    assert "Area by class" in html
    assert "1,234.57" in html and "1,200,000" in html and "0.04" in html
    assert html.count("<tr>") == 3  # header and both rows


def test_a_long_table_is_not_cut():
    df = pd.DataFrame({"n": range(500)})
    r = report.Report("t")
    r.table(df)
    assert r.html().count("<tr>") == 501


def test_charts_load_plotly_once_and_keep_their_data():
    go = pytest.importorskip("plotly.graph_objects")
    r = report.Report("t")
    r.chart(go.Figure(go.Scatter(x=[1, 2], y=[3, 4], name="sca")), caption="one")
    r.chart(go.Figure(go.Bar(x=["a"], y=[5], name="bars")))
    html = r.html()
    assert len(re.findall(r"<script[^>]+plotly[^>]*\.js", html)) == 1
    assert '"sca"' in html and '"bars"' in html and "one" in html


def test_a_map_is_embedded_as_its_own_page():
    class FakeMap:
        def export_html(self, filename=None, inline=False, title=None):
            assert inline, "a report must carry its map's tiles"
            return '<!doctype html><html><body><div id="map">"quoted" & more</div></body></html>'

    r = report.Report("t")
    r.map(FakeMap(), caption="Where")
    html = r.html()
    m = re.search(r'<iframe[^>]+srcdoc="([^"]*)"', html)
    assert m, html
    assert "&quot;quoted&quot; &amp;amp; more" in m.group(1) or "&quot;quoted&quot; &amp; more" in m.group(1)
    assert "Where" in html


def test_sections_keep_their_order():
    r = report.Report("t")
    r.heading("First")
    r.text("one")
    r.heading("Second")
    r.text("two")
    html = r.html()
    assert html.index("First") < html.index("one") < html.index("Second") < html.index("two")


def test_notebooks_show_the_report_inline():
    r = report.Report("t")
    r.text("hello")
    assert "hello" in r._repr_html_()


def test_charts_load_the_plotly_js_their_figures_are_written_for():
    """plotly.py 6 and later write numpy arrays as base64 typed arrays ("bdata"), which
    plotly.js before 2.28 cannot read: the chart draws garbage. The page loads the
    plotly.js the installed plotly.py is made for."""
    go = pytest.importorskip("plotly.graph_objects")
    np = pytest.importorskip("numpy")
    from plotly.offline import get_plotlyjs_version

    r = report.Report("t")
    r.chart(go.Figure(go.Scatter(x=np.arange(3), y=np.array([3.0, 1.0, 2.0]))))
    html = r.html()
    assert f"https://cdn.plot.ly/plotly-{get_plotlyjs_version()}.min.js" in html


def test_a_list_item_can_wrap_onto_more_lines():
    html = report.markdown("- first item,\n  wrapped onto a second line\n- second item")
    assert "<li>first item, wrapped onto a second line</li>" in html
    assert "<li>second item</li>" in html and "<p>" not in html
