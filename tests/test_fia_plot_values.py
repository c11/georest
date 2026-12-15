"""georest.usfs.fia.plot_values: each plot's part of an FIA estimate, from
FIADB-API's fullreport with plotData=T. The API is stood in for here with a
payload of the shape it returns (seen live: Delaware's forest land, 132
condition rows from 114 plots, whose value x expansion sum to the estimate)."""
import pytest

pd = pytest.importorskip("pandas")

from georest.usfs import fia  # noqa: E402

ROWS = [  # two plots, one with two forest conditions; a third in another stratum
    {"PLOT_CN": "p1", "COND_CN": "c1", "PREV_PLT_CN": "q1", "LAT": 39.01, "LON": -75.40, "PLOT_VALUE": 1.0,
     "EXPNS": 4000.0, "STRATACN": "s1", "ESTN_UNIT_CN": "u1", "GRP1": "`0600 Oak / gum / cypress group"},
    {"PLOT_CN": "p2", "COND_CN": "c2", "PREV_PLT_CN": None, "LAT": 39.79, "LON": -75.71, "PLOT_VALUE": 0.25,
     "EXPNS": 4000.0, "STRATACN": "s1", "ESTN_UNIT_CN": "u1", "GRP1": "`0500 Oak / hickory group"},
    {"PLOT_CN": "p2", "COND_CN": "c3", "PREV_PLT_CN": None, "LAT": 39.79, "LON": -75.71, "PLOT_VALUE": 0.5,
     "EXPNS": 4000.0, "STRATACN": "s1", "ESTN_UNIT_CN": "u1", "GRP1": "`0500 Oak / hickory group"},
    {"PLOT_CN": "p3", "COND_CN": "c4", "PREV_PLT_CN": None, "LAT": 38.56, "LON": -75.69, "PLOT_VALUE": 1.0,
     "EXPNS": 6000.0, "STRATACN": "s2", "ESTN_UNIT_CN": "u1", "GRP1": "`0500 Oak / hickory group"},
]


@pytest.fixture
def api(monkeypatch):
    """fullreport stood in: what was asked, and the payload back."""
    asked = []

    def get_json(url, params=None, method="GET", **kw):
        asked.append((url, dict(params or {})))
        return {"estimates": [dict(r) for r in ROWS], "metadata": {"estMeta": {"ATTRIBUTE_NBR": 2}}, "citation": ""}
    monkeypatch.setattr(fia, "get_json", get_json)
    monkeypatch.setattr(fia, "validate", lambda wc, snum: None)
    monkeypatch.setattr(fia, "_check_grouping", lambda which, label: None)
    monkeypatch.setattr(fia, "_units_for", lambda snum: "acres")
    return asked


def test_plot_values_asks_fullreport_for_the_plots_behind_an_estimate(api):
    fia.plot_values(102025, 2, rselected="Forest type group", str_filter="plot.countycd = 1")
    url, params = api[0]
    assert url.endswith("/fullreport")
    assert params["plotData"] == "T" and params["outputFormat"] == "NJSON"
    assert (params["wc"], params["snum"], params["rselected"], params["strFilter"]) == ("102025", 2, "Forest type group",
                                                                                         "plot.countycd = 1")


def test_each_condition_is_a_row_with_its_part_of_the_estimate(api):
    df = fia.plot_values(102025, 2, rselected="Forest type group", per="condition")
    assert len(df) == 4
    first = df.iloc[0]
    assert (first["plot"], first["condition"], first["previous_plot"]) == ("p1", "c1", "q1")
    assert (first["lat"], first["lon"], first["value"], first["acres_per_plot"]) == (39.01, -75.40, 1.0, 4000.0)
    assert first["contribution"] == 4000.0
    # as fia.estimate labels it, so the two join; GRP1 is the row when only a row is asked
    assert first["row"] == "`0600 Oak / gum / cypress group"
    assert first["geometry"] == {"type": "Point", "coordinates": [-75.40, 39.01]}
    # the parts add up to the estimate: 4,000 + 4,000 x 0.75 + 6,000
    assert df["contribution"].sum() == pytest.approx(13000)
    assert df.attrs["units"] == "acres"


def test_a_plots_conditions_add_up_to_the_plot(api):
    df = fia.plot_values(102025, 2, rselected="Forest type group")  # per plot, the default
    assert list(df["plot"]) == ["p1", "p2", "p3"]
    p2 = df.set_index("plot").loc["p2"]
    assert (p2["value"], p2["contribution"], p2["conditions"]) == (0.75, 3000.0, 2)
    assert df["contribution"].sum() == pytest.approx(13000)


def test_plot_values_say_what_they_cannot_give(api):
    df = fia.plot_values(102025, 2)
    note = df.attrs["note"]
    assert "perturbed" in note and "standard error" in note and "fia.estimate" in note


def test_per_must_be_plot_or_condition(api):
    with pytest.raises(ValueError, match="plot.*condition"):
        fia.plot_values(102025, 2, per="county")
