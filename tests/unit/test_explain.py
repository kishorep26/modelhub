import numpy as np
import pytest
from sklearn.ensemble import RandomForestRegressor

from modelhub.explain import ForestExplainer


def test_saabas_contributions_sum_to_prediction() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(size=(200, 5))
    y = 3 * x[:, 0] - 2 * x[:, 1] + rng.normal(scale=0.1, size=200)
    rf = RandomForestRegressor(n_estimators=25, max_depth=6, random_state=0).fit(x, y)
    base, contrib = ForestExplainer(rf).contributions(x[:10])
    np.testing.assert_allclose(base + contrib.sum(axis=1), rf.predict(x[:10]), rtol=1e-6)
    # The two informative features should dominate the attributions.
    assert set(np.argsort(-np.abs(contrib).mean(axis=0))[:2]) == {0, 1}


def test_contribution_of_unused_feature_is_zero() -> None:
    x = np.c_[np.arange(100.0), np.zeros(100)]
    rf = RandomForestRegressor(n_estimators=5, random_state=0).fit(x, x[:, 0] * 2)
    _, contrib = ForestExplainer(rf).contributions(x[:5])
    assert contrib[:, 1] == pytest.approx(np.zeros(5))
