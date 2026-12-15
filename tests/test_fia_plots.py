"""georest.usfs.fia.plots: FIA's plot locations, as the FIA DataMart
publishes them (perturbed and, on private land, partly swapped): the plots
of an evaluation (the state's current all-area one by default), each at the
measurement it uses, with its forest type and owner. The DataMart's tables
are stood in for here; no network."""
import pytest

pd = pytest.importorskip("pandas")

from georest.usfs import fia  # noqa: E402

PLOT = """CN,STATECD,UNITCD,COUNTYCD,PLOT,INVYR,PLOT_STATUS_CD,MEASYEAR,LAT,LON,ELEV,KINDCD
1,41,1,39,100,2008,1,2008,44.10,-122.20,1300,1
2,41,1,39,100,2018,1,2018,44.10,-122.20,1300,2
3,41,1,39,200,2019,2,2019,44.30,-122.90,400,1
4,41,1,39,300,2017,3,2017,44.50,-122.50,2000,1
5,41,4,23,400,2016,1,2016,44.00,-118.90,4900,1
6,41,4,23,400,9999,1,2016,44.00,-118.90,4900,1
7,41,4,23,900,1995,1,1995,44.20,-118.70,5100,0
"""
COND = """PLT_CN,CONDID,COND_STATUS_CD,FORTYPCD,CONDPROP_UNADJ,OWNGRPCD
2,1,1,201,0.75,10
2,2,1,221,0.25,40
1,1,1,201,1.0,10
3,1,2,,1.0,40
5,1,1,221,0.5,40
5,2,2,,0.5,40
"""
# which plot measurements each evaluation uses: 411800 (all area, 2018) the
# latest; 411801 (volume) is not all-area; 411500 the one before
POP = """PLT_CN,EVALID
2,411800
3,411800
4,411800
5,411800
2,411801
1,411500
3,411500
"""
REF_TYPE = """VALUE,MEANING,TYPGRPCD
201,Douglas-fir,200
221,Ponderosa pine,220
"""
REF_GROUP = """VALUE,MEANING
200,Douglas-fir group
220,Ponderosa pine group
"""


@pytest.fixture
def datamart(tmp_path, monkeypatch):
    """The DataMart's files, written where fia.plots caches them; each
    download counted."""
    monkeypatch.setenv("GEOREST_USFS_CACHE", str(tmp_path))
    files = {"OR_PLOT.csv": PLOT, "OR_COND.csv": COND, "OR_POP_PLOT_STRATUM_ASSGN.csv": POP,
             "REF_FOREST_TYPE.csv": REF_TYPE, "REF_FOREST_TYPE_GROUP.csv": REF_GROUP}
    asked = []

    def download(name, path):
        asked.append(name)
        path.write_text(files[name], encoding="utf-8")
    monkeypatch.setattr(fia, "_download", download)
    return asked


def test_plots_are_the_current_evaluations_at_their_public_locations(datamart):
    df = fia.plots("OR")
    assert df.attrs["evaluation"] == 411800
    # plot 100 measured in 2008 and 2018: the evaluation's 2018; plot 300 was not sampled;
    # plot 900 is in no evaluation (an older periodic inventory's)
    assert list(df["plot"]) == ["41-1-39-100", "41-1-39-200", "41-4-23-400"]
    assert list(df["measured"]) == [2018, 2019, 2016]
    first = df.iloc[0]
    assert (first["lat"], first["lon"]) == (44.10, -122.20)
    assert first["geometry"] == {"type": "Point", "coordinates": [-122.20, 44.10]}
    assert first["elevation_ft"] == 1300


def test_each_plot_has_its_forest_share_type_and_owner(datamart):
    df = fia.plots("Oregon").set_index("plot")
    p = df.loc["41-1-39-100"]
    assert p["status"] == "forest" and p["forest_share"] == pytest.approx(1.0)
    # the type and owner of its largest forest condition
    assert (p["forest_type"], p["forest_type_group"], p["owner"]) == ("Douglas-fir", "Douglas-fir group", "Forest Service")
    nonforest = df.loc["41-1-39-200"]
    assert nonforest["status"] == "nonforest" and nonforest["forest_share"] == 0
    assert pd.isna(nonforest["forest_type"]) and nonforest["owner"] == "Private"
    half = df.loc["41-4-23-400"]
    assert half["forest_share"] == pytest.approx(0.5) and half["forest_type_group"] == "Ponderosa pine group"


def test_plot_locations_say_they_are_perturbed(datamart):
    df = fia.plots(41)
    assert "perturbed" in df.attrs["note"] and "swapped" in df.attrs["note"]


def test_the_datamart_is_read_once_and_kept(datamart):
    fia.plots("OR")
    fia.plots("OR")
    assert sorted(datamart) == ["OR_COND.csv", "OR_PLOT.csv", "OR_POP_PLOT_STRATUM_ASSGN.csv", "REF_FOREST_TYPE.csv",
                                "REF_FOREST_TYPE_GROUP.csv"]
    fia.plots("OR", refresh=True)
    assert datamart.count("OR_PLOT.csv") == 2


def test_an_unknown_state_names_what_it_takes(datamart):
    with pytest.raises(ValueError, match="postal code"):
        fia.plots("Oregonia")


def test_an_earlier_evaluation_has_its_own_plots_and_measurements(datamart):
    df = fia.plots("OR", evaluation=411500)
    assert list(df["plot"]) == ["41-1-39-100", "41-1-39-200"]
    assert list(df["measured"]) == [2008, 2019]
    with pytest.raises(ValueError, match="411800"):  # the evaluations there are, named
        fia.plots("OR", evaluation=419900)


def test_an_evaluation_can_be_its_wc_from_find_evaluations(datamart):
    """find_evaluations and estimate name an evaluation by its wc (state and
    four-digit year: 412015); the DataMart by its EVALID (state, two-digit
    year, type: 411500). plots takes either, the wc meaning its all-area
    EVALID (seen in the fia notebook: fia.plots("CO", evaluation=82013) was
    refused although 82013 is Colorado's 2013 evaluation)."""
    df = fia.plots("OR", evaluation=412015)
    assert df.attrs["evaluation"] == 411500
    assert list(df["plot"]) == ["41-1-39-100", "41-1-39-200"]
    with pytest.raises(ValueError, match="412099"):
        fia.plots("OR", evaluation=412099)
