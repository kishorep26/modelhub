import numpy as np
import pandas as pd

from modelhub.monitoring.drift import categorical_psi, null_threshold, numeric_psi
from modelhub.training.common import reference_profile


def _ref(values: np.ndarray) -> dict:
    return reference_profile(pd.DataFrame({"v": values}), ["v"], [])["numeric"]["v"]


def test_psi_near_zero_for_same_distribution() -> None:
    rng = np.random.default_rng(1)
    ref = _ref(rng.normal(size=5000))
    assert numeric_psi(ref, rng.normal(size=5000)) < 0.02


def test_psi_large_for_shifted_distribution() -> None:
    rng = np.random.default_rng(2)
    ref = _ref(rng.normal(size=5000))
    assert numeric_psi(ref, rng.normal(loc=1.5, size=5000)) > 0.2


def test_out_of_range_values_land_in_edge_bins() -> None:
    ref = _ref(np.linspace(0, 1, 1000))
    assert numeric_psi(ref, np.full(100, 50.0)) > 1.0


def test_categorical_psi() -> None:
    ref = {"gas": 0.9, "diesel": 0.1}
    assert categorical_psi(ref, ["gas"] * 90 + ["diesel"] * 10) < 1e-6
    assert categorical_psi(ref, ["diesel"] * 100) > 0.2


def test_small_sample_threshold_exceeds_rule_of_thumb() -> None:
    expected = np.full(10, 0.1)
    small, large = null_threshold(expected, 30), null_threshold(expected, 5000)
    assert small > 0.2 > large  # 30 in-distribution samples routinely exceed PSI 0.2


def test_in_distribution_small_sample_is_not_flagged() -> None:
    rng = np.random.default_rng(3)
    ref = _ref(rng.normal(size=5000))
    sample = rng.normal(size=40)
    assert numeric_psi(ref, sample) < null_threshold(np.asarray(ref["proportions"]), 40)
