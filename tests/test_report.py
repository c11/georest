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


def test_a_table_shows_infinite_bounds():
    """An open-ended class range (dNBR above 660, up to infinity) is a table
    value like any other, not an error."""
    df = pd.DataFrame({"class": ["Unburned", "High"], "above": [float("-inf"), 660.0],
                       "up to": [99.0, float("inf")]})
    r = report.Report("t")
    r.table(df)
    html = r.html()
    assert ">-inf</td>" in html and ">inf</td>" in html and ">660.00</td>" in html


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


def _map_pages(html):
    """The pages a report's maps carry, decoded from their JSON."""
    import json
    return [json.loads(m) for m in re.findall(r'<script type="application/json" class="map-page">(.*?)</script>',
                                              html, re.S)]


def test_a_map_is_embedded_as_its_own_page():
    page = '<!doctype html><html><body><div id="map">"quoted" & more</div></body></html>'

    class FakeMap:
        def export_html(self, filename=None, inline=False, title=None):
            assert inline, "a report must carry its map's tiles"
            return page

    r = report.Report("t")
    r.map(FakeMap(), caption="Where")
    html = r.html()
    assert _map_pages(html) == [page]
    assert "<iframe" in html and "Where" in html


def test_a_map_is_not_framed_from_srcdoc():
    """Google Maps refuses a frame whose address is about:srcdoc (the Maps
    key allows named sites), so a map framed with srcdoc showed Google's
    error instead of the map. The frame loads the page from a blob URL,
    whose address is the report's own."""
    class FakeMap:
        def export_html(self, filename=None, inline=False, title=None):
            return "<!doctype html><html><body>map</body></html>"

    r = report.Report("t")
    r.map(FakeMap())
    html = r.html()
    assert "srcdoc" not in html
    assert "URL.createObjectURL" in html


def test_a_map_page_cannot_close_the_report_s_script():
    page = "<html><body><script>x = 1</script><!-- c --></body></html>"

    class FakeMap:
        def export_html(self, filename=None, inline=False, title=None):
            return page

    r = report.Report("t")
    r.map(FakeMap())
    html = r.html()
    assert "<script>x = 1</script>" not in html
    assert _map_pages(html) == [page]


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


def test_a_map_takes_a_tile_budget():
    """A map with a fine raster (lidar at 2 m) passes the inline page's size
    at the default budget; the error says to lower tile_budget, so the report
    must take one."""
    seen = {}

    class FakeMap:
        def export_html(self, filename=None, inline=False, title=None, tile_budget=None):
            seen["tile_budget"] = tile_budget
            return "<!doctype html><html><body></body></html>"

    report.Report("t").map(FakeMap(), tile_budget=300)
    assert seen["tile_budget"] == 300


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


def _viewer_modules(page):
    """The viewer's modules a self-contained map page carries, by name."""
    import json
    m = re.search(r'<script type="application/json" id="geoview-modules">(.*?)</script>', page, re.S)
    assert m, "the page does not carry the viewer's modules"
    return json.loads(m.group(1))


def test_a_report_map_carries_the_viewer_that_draws_it(monkeypatch):
    """A report's map was the viewer's page with its files from jsDelivr at
    this georest's release tag. A development copy's tag is not on the CDN
    yet, and a released viewer older than the baking code cannot draw baked
    tiles: either way the saved report showed an empty frame. The map page
    carries this copy's own viewer, whatever GEOREST_VIEW_ASSETS says."""
    from georest.view._map import mapper

    monkeypatch.setenv("GEOREST_VIEW_ASSETS", "cdn")
    m = mapper()
    m.addLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", name="OSM")
    r = report.Report("t")
    r.map(m)
    page = _map_pages(r.html())[0]
    assert "redcastle-resources/georest@" not in page
    assert "<base " not in page
    assert not re.search(r'(?:src|href)="\./', page), "a file the page still loads from beside it"
    modules = _viewer_modules(page)
    assert "georest-view/js/main.js" in modules
    assert 'import "georest-view/js/main.js"' in page


def test_notebooks_show_the_report_in_a_frame():
    """The report's own page in the notebook would put its styles (body,
    table, h1) on the whole notebook: it is shown in a frame of its own."""
    r = report.Report("t")
    r.text("hello")
    shown = r._repr_html_()
    assert shown.startswith("<iframe") and "srcdoc=" in shown
    assert "<style>" not in shown  # escaped inside srcdoc, not live markup
