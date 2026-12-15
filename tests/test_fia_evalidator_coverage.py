"""The rest of FIADB-API's fullreport (EVALIDator), as its documentation lists
it: circle retrieval (lat, lon, radius, with reptype=Circle, which the form
sends and without which the API ignores the circle: seen live, Minnesota's
whole 17.5 million acres came back for a 30-mile circle around Duluth), the
temporal basis of change groupings (rtime, ctime, ptime), the ratio numerator
filter (wnum), estimates only (estOnly), the SQL the API ran, and the Urban
FIADB-API (/urban/fullreport). The API is stood in for with payloads of the
shapes it returns (seen live 2026-12-05)."""
import pytest

pd = pytest.importorskip("pandas")

from georest.usfs import fia  # noqa: E402

TOTAL = {"ESTIMATE": 726307.9, "PLOT_COUNT": 259, "SE": 1.0, "SE_PERCENT": 4.2, "VARIANCE": 1.0}


@pytest.fixture
def api(monkeypatch):
    asked = []

    def get_json(url, params=None, method="GET", **kw):
        asked.append((url, dict(params or {})))
        if "/parameters/" in url:
            return CATALOGS[url.rsplit("/", 1)[-1]]
        return {"estimates": [dict(TOTAL, GRP1="`0001 Forest land")], "totals": [dict(TOTAL)], "subtotals": {},
                "metadata": {"sql": "SELECT 1", "evalGrps": ["Minnesota 272025"], "warnings": []}}
    monkeypatch.setattr(fia, "get_json", get_json)
    monkeypatch.setattr(fia, "validate", lambda wc, snum: None)
    monkeypatch.setattr(fia, "_check_grouping", lambda which, label: None)
    monkeypatch.setattr(fia, "_units_for", lambda snum: "acres")
    fia._urban_catalog.cache_clear()
    return asked


# ---- circle retrieval

def test_a_circle_is_sent_with_the_retrieval_type_that_turns_it_on(api):
    fia.estimate(272025, 2, circle=(46.78, -92.12, 30))
    _, params = api[0]
    assert (params["lat"], params["lon"], params["radius"], params["reptype"]) == (46.78, -92.12, 30, "Circle")


def test_plot_values_take_a_circle_too(api):
    fia.plot_values(272025, 2, circle={"lat": 46.78, "lon": -92.12, "miles": 10})
    _, params = api[0]
    assert (params["lat"], params["lon"], params["radius"], params["reptype"]) == (46.78, -92.12, 10, "Circle")


@pytest.mark.parametrize("bad", [(46.78, -92.12), (95, -92, 10), (46, 20, 10), (46, -92, 0), "Duluth"])
def test_a_circle_is_checked(api, bad):
    with pytest.raises(fia.FIAValidationError, match="circle"):
        fia.estimate(272025, 2, circle=bad)
    assert not api


# ---- temporal basis, ratio numerator filter, estimates only

def test_change_groupings_take_their_temporal_basis(api):
    fia.estimate(272025, 214, rselected="Stand-size class", cselected="Ownership group", rtime="previous",
                 ctime="Current if available else previous")
    _, params = api[0]
    assert params["rtime"] == "PREVIOUS" and params["ctime"] == "CURRENT IF AVAILABLE ELSE PREVIOUS"
    assert "ptime" not in params


def test_a_temporal_basis_is_one_fia_knows(api):
    with pytest.raises(fia.FIAValidationError, match="rtime"):
        fia.estimate(272025, 214, rselected="Stand-size class", rtime="last year")


def test_a_ratio_numerator_has_its_own_filter(api):
    fia.estimate(272025, 4, sdenom=2, num_filter="tree.spcd = 375")
    _, params = api[0]
    assert params["wnum"] == "tree.spcd = 375" and params["sdenom"] == 2


def test_a_numerator_filter_needs_a_ratio(api):
    with pytest.raises(fia.FIAValidationError, match="sdenom"):
        fia.estimate(272025, 4, num_filter="tree.spcd = 375")


def test_totals_can_be_left_out(api):
    fia.estimate(272025, 2, rselected="Land use - major", totals=False)
    assert api[0][1]["estOnly"] == "Y"
    fia.estimate(272025, 2, rselected="Land use - major")
    assert "estOnly" not in api[1][1]


def test_the_sql_the_api_ran_travels_with_the_frame(api):
    df = fia.estimate(272025, 2)
    assert df.attrs["sql"] == "SELECT 1"


# ---- Urban FIADB-API

CATALOGS = {
    "geog": [{"EVALID": "BaltimoreMD2021Curr", "EVAL_GRP_NAME": "Baltimore, MD 2021", "EVAL_NAME": "Baltimore, MD 2021 Current",
              "REPORT_YEAR": 2021, "ESTN_UNIT_NAME": "City of Baltimore, MD", "ESTN_UNIT_PLOT_COUNT": 206, "DESCRIPTION": "d"},
             {"EVALID": "AustinTX2014All", "EVAL_GRP_NAME": "Austin, TX 2014", "EVAL_NAME": "Austin, TX 2014 All Area",
              "REPORT_YEAR": 2014, "ESTN_UNIT_NAME": "City of Austin, TX", "ESTN_UNIT_PLOT_COUNT": 223, "DESCRIPTION": "d"}],
    "estnum": [{"NAME": "Number of live trees", "DESCRIPTION": "Live trees", "UNIT": "trees", "EST_GROUP": "Tree number"},
               {"NAME": "Area of sampled land and water, in acres", "DESCRIPTION": "Area", "UNIT": "acres", "EST_GROUP": "Area"}],
    "grps": [{"LABEL_VAR": "Land use (FIA)", "DESCRIPTION": "Land use", "VAR_GROUP": "Condition"},
             {"LABEL_VAR": "Species", "DESCRIPTION": "Tree species", "VAR_GROUP": "Tree"}],
}


def test_urban_areas_attributes_and_groupings_are_searchable(api):
    areas = fia.find_urban_areas("baltimore")
    assert list(areas["geog"]) == ["BaltimoreMD2021Curr"] and areas["plots"].iloc[0] == 206
    assert list(fia.find_urban_attributes("live trees")["name"]) == ["Number of live trees"]
    assert list(fia.find_urban_groupings("land use")["label"]) == ["Land use (FIA)"]
    assert api[0][0].endswith("/urban/fullreport/parameters/geog") and api[0][1]["outputFormat"] == "JSON"


def test_an_urban_estimate_is_tidy_with_its_error(api):
    df = fia.urban_estimate("BaltimoreMD2021Curr", "Number of live trees", "Land use (FIA)")
    url, params = api[-1]
    assert url.endswith("/urban/fullreport")
    assert (params["geog"], params["estnum"], params["grps"], params["outputFormat"]) == (
        "BaltimoreMD2021Curr", "Number of live trees", "Land use (FIA)", "NJSON")
    assert list(df["row"]) == ["`0001 Forest land", "Total"]
    assert df["units"].iloc[0] == "trees" and df["evaluation"].iloc[0] == "BaltimoreMD2021Curr"
    assert {"estimate", "se_pct", "plots", "unreliable"} <= set(df.columns)


def test_an_urban_ratio_and_filters_are_sent(api):
    fia.urban_estimate("BaltimoreMD2021Curr", "Number of live trees", "Land use (FIA)",
                       estdenom="Area of sampled land and water, in acres", str_filter="cnd.owngrpcd = 40",
                       num_filter="tre.dia >= 5")
    params = api[-1][1]
    assert params["estdenom"] == "Area of sampled land and water, in acres"
    assert (params["strFilter"], params["numFilter"]) == ("cnd.owngrpcd = 40", "tre.dia >= 5")


def test_urban_names_are_checked_against_the_catalogs(api):
    with pytest.raises(fia.FIAValidationError, match="Number of live trees"):
        fia.urban_estimate("BaltimoreMD2021Curr", "Number of live tree", "Land use (FIA)")
    with pytest.raises(fia.FIAValidationError, match="BaltimoreMD2021Curr"):
        fia.urban_estimate("BaltimoreMD2021", "Number of live trees", "Land use (FIA)")
    with pytest.raises(fia.FIAValidationError, match="grps"):
        fia.urban_estimate("BaltimoreMD2021Curr", "Number of live trees", "")


# ---- everything is reachable from the module

def test_the_module_exports_what_it_documents():
    for name in ("estimate", "plot_values", "plots", "reliable", "validate", "find_attributes", "get_attribute",
                 "find_evaluations", "get_evaluation", "find_groupings", "describe_grouping", "grouping_labels",
                 "urban_estimate", "find_urban_areas", "find_urban_attributes", "find_urban_groupings",
                 "TEMPORAL_BASES", "PLOT_LOCATION_NOTE", "PLOT_VALUES_NOTE", "OWNER_GROUPS",
                 "UpstreamError", "UpstreamUnavailable"):
        assert name in fia.__all__ and hasattr(fia, name), name
