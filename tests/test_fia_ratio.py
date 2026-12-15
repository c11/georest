"""fia.estimate with sdenom: a ratio estimate (carbon per acre of forest
land). FIADB-API names a ratio's fields RATIO_ESTIMATE, RATIO_SE_PERCENT,
NUMERATOR_PLOT_COUNT...; estimate read ESTIMATE, SE_PERCENT and PLOT_COUNT,
so every ratio came back None. Payload shape as seen live (Oregon, carbon
per acre by ownership group)."""
import pytest

pd = pytest.importorskip("pandas")

from georest.usfs import fia  # noqa: E402


def _cell(ratio, ratio_se_pct, num, num_plots, den, den_plots, grp=None):
    r = {"RATIO_ESTIMATE": ratio, "RATIO_SE_PERCENT": ratio_se_pct, "RATIO_SE": ratio * ratio_se_pct / 100,
         "NUMERATOR_ESTIMATE": num, "NUMERATOR_PLOT_COUNT": num_plots, "NUMERATOR_SE_PERCENT": 1.1,
         "DENOMINATOR_ESTIMATE": den, "DENOMINATOR_PLOT_COUNT": den_plots, "DENOMINATOR_SE_PERCENT": 0.3}
    if grp:
        r["GRP1"] = grp
    return r


PAYLOAD = {
    "estimates": [_cell(43.86, 1.13, 616954393.5, 6722, 14065351.6, 7025, "`0001 National Forest"),
                  _cell(66.0, 40.0, 100.0, 3, 1.5, 4, "`0003 State and local")],
    "totals": [_cell(37.40, 0.96, 1113935687.4, 10074, 29780627.2, 10592)],
    "subtotals": {},
    "metadata": {"evalGrps": [412024]},
}


@pytest.fixture
def units(monkeypatch):
    monkeypatch.setattr(fia, "_units_for", lambda snum: {53000: "short tons", 2: "acres"}.get(int(snum), ""))


def test_a_ratio_estimate_is_the_ratio_with_its_own_error(units):
    df = fia._to_frame(PAYLOAD, max_se_pct=30, min_plots=30, snum_hint=53000, selections=(False, True, False),
                       sdenom_hint=2)
    nf = df[df["row"] == "`0001 National Forest"].iloc[0]
    assert nf["estimate"] == pytest.approx(43.86) and nf["se_pct"] == pytest.approx(1.13)
    assert nf["plots"] == 6722  # the numerator's plots: those with the thing measured
    assert nf["numerator"] == pytest.approx(616954393.5) and nf["denominator"] == pytest.approx(14065351.6)
    assert nf["units"] == "short tons per acre"
    assert not nf["unreliable"]
    thin = df[df["row"] == "`0003 State and local"].iloc[0]
    assert thin["unreliable"]  # 40% error on 3 plots
    total = df[df["row"] == "Total"].iloc[0]
    assert total["estimate"] == pytest.approx(37.40) and total["plots"] == 10074


def test_an_ordinary_estimate_is_unchanged(units):
    plain = {"estimates": [{"ESTIMATE": 5.0, "SE_PERCENT": 2.0, "PLOT_COUNT": 40, "GRP1": "a"}], "metadata": {}}
    df = fia._to_frame(plain, max_se_pct=30, min_plots=30, snum_hint=53000, selections=(False, True, False))
    row = df.iloc[0]
    assert (row["estimate"], row["se_pct"], row["plots"], row["units"]) == (5.0, 2.0, 40, "short tons")
    assert "numerator" not in df.columns
