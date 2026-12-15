"""georest.weather.learn's pretrained models: fitted on a table of pairs
(an input model's values at points against HRRR's), saved without pickle
(JSON for the regression, numpy arrays for the forest), scored on held-out
months and regions, and applied anywhere."""
import numpy as np
import pandas as pd
import pytest

from georest.weather import learn

LEADS = [6, 12, 24, 48, 72]


def pairs(n_points=300, days=60, seed=0):
    """A pairs table whose HRRR temperature is the input's, minus a bias that
    grows with lead, plus the lapse rate on height above the model."""
    rng = np.random.default_rng(seed)
    pts = pd.DataFrame({"point": np.arange(n_points), "lon": rng.uniform(-120, -75, n_points),
                        "lat": rng.uniform(28, 48, n_points), "height_above_model": rng.normal(0, 300, n_points),
                        "slope": rng.uniform(0, 0.3, n_points), "aspect_sin": rng.uniform(-1, 1, n_points),
                        "aspect_cos": rng.uniform(-1, 1, n_points), "curvature": rng.normal(0, 50, n_points),
                        "elevation": rng.uniform(0, 3000, n_points)})
    rows = []
    for d in range(days):
        for lead in LEADS:
            valid = pd.Timestamp("2025-01-01") + pd.Timedelta(days=d, hours=12)
            t = 10 + 10 * np.sin(2 * np.pi * d / 365) + rng.normal(0, 3, n_points)
            df = pts.copy()
            df["valid_time"], df["lead_hours"] = valid, lead
            df["t2m"], df["td2m"] = t, t - 5
            df["u"], df["v"] = rng.normal(0, 5, n_points), rng.normal(0, 5, n_points)
            df["hrrr_temperature_2m"] = t - 0.02 * lead - 0.0065 * df["height_above_model"] + rng.normal(0, 0.2, n_points)
            df["hrrr_u"], df["hrrr_v"] = 0.8 * df["u"], 0.8 * df["v"]
            df["hrrr_dewpoint_2m"] = df["td2m"] - 0.002 * df["height_above_model"]
            rows.append(df)
    return pd.concat(rows, ignore_index=True)


@pytest.fixture(scope="module")
def table():
    return pairs()


def test_the_regression_is_one_fit_per_lead_and_learns_the_growing_bias(table):
    m = learn.fit_pretrained(table, "gfs", "temperature_2m", "regression")
    assert sorted(m.leads) == LEADS
    pred = m.predict(table[table["lead_hours"] == 72])
    resid = table.loc[table["lead_hours"] == 72, "hrrr_temperature_2m"] - pred[:, 0]
    assert abs(resid.mean()) < 0.05 and resid.std() < 0.3
    coef = m.coefficients(72).set_index("feature")["coefficient"]
    assert coef["height_above_model"] == pytest.approx(-0.0065, abs=0.0005)


def test_a_lead_between_the_fitted_ones_uses_the_nearest(table):
    m = learn.fit_pretrained(table, "gfs", "temperature_2m", "regression")
    rows = table[table["lead_hours"] == 48].head(50).copy()
    a = m.predict(rows)
    rows["lead_hours"] = 45
    assert np.allclose(m.predict(rows), a)


def test_wind_predicts_u_and_v(table):
    m = learn.fit_pretrained(table, "euro", "wind", "regression")
    assert m.targets == ["u", "v"]
    p = m.predict(table.head(100))
    assert p.shape == (100, 2) and np.allclose(p, 0.8 * table[["u", "v"]].head(100).to_numpy(), atol=0.05)


def test_the_forest_runs_from_numpy_arrays_exactly_as_scikit_learn(table):
    m = learn.fit_pretrained(table, "gfs", "temperature_2m", "random_forest", n_estimators=10, max_depth=8)
    X = m.design(table.head(500))
    assert np.allclose(m.forest.predict(X), m._sklearn.predict(X).reshape(len(X), -1))


def test_models_save_and_load_without_pickle(table, tmp_path):
    for method, kw in (("regression", {}), ("random_forest", {"n_estimators": 5, "max_depth": 6})):
        m = learn.fit_pretrained(table, "wn", "temperature_2m", method, **kw)
        path = m.save(tmp_path / f"m_{method}")
        assert path.suffix in (".json", ".npz")
        if path.suffix == ".npz":
            assert not np.load(path, allow_pickle=False).files == []  # loads with pickles refused
        back = learn.PretrainedModel.load(path)
        assert back.input == "wn" and back.variable == "temperature_2m" and back.method == method
        assert np.allclose(back.predict(table.head(200)), m.predict(table.head(200)))


def test_skill_is_on_held_out_months_and_regions_against_the_input_itself(table):
    m = learn.fit_pretrained(table, "gfs", "temperature_2m", "regression")
    s = m.skill
    assert set(s["held_out"]) == {"months", "regions"}
    assert set(s["model"]) == {"input", "regression"}
    by = s.set_index(["held_out", "model", "lead_hours"])["rmse"]
    for held in ("months", "regions"):
        for lead in LEADS:
            assert by[(held, "regression", lead)] < by[(held, "input", lead)]


def test_an_unknown_input_or_variable_names_the_choices(table):
    with pytest.raises(ValueError, match="gfs.*euro.*wn"):
        learn.fit_pretrained(table, "nam", "temperature_2m", "regression")
    with pytest.raises(ValueError, match="temperature_2m"):
        learn.fit_pretrained(table, "gfs", "smoke", "regression")


# ---- boosted regression trees ----

def test_boosted_trees_run_from_numpy_arrays_exactly_as_scikit_learn(table):
    m = learn.fit_pretrained(table, "gfs", "temperature_2m", "boosted", max_iter=40)
    X = m.design(table.head(500))
    assert np.allclose(m.forest.predict(X)[:, 0], m._sklearn[0].predict(X), atol=1e-6)


def test_boosted_trees_learn_the_bias_and_save_without_pickle(table, tmp_path):
    m = learn.fit_pretrained(table, "euro", "wind", "boosted", max_iter=60)
    assert m.targets == ["u", "v"]
    by = m.skill.set_index(["held_out", "model", "lead_hours"])["rmse"]
    assert by[("months", "boosted", 24)] < by[("months", "input", 24)]
    path = m.save(tmp_path / "boosted")
    back = learn.PretrainedModel.load(path)
    assert path.suffix == ".npz" and back.method == "boosted"
    assert np.allclose(back.predict(table.head(200)), m.predict(table.head(200)))


def test_boosted_is_one_of_the_methods_everywhere():
    assert "boosted" in learn.METHODS
