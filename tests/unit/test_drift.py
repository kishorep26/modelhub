import numpy as np
import pandas as pd
import pytest

from modelhub.monitoring import drift as D
from modelhub.training.common import reference_profile


@pytest.fixture(autouse=True)
def _fast_null(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(D, "NULL_SIMULATIONS", 1500)
    D.quantile_bin_null_threshold.cache_clear()


def _profile(values: np.ndarray, col: str = "v") -> dict:
    return reference_profile(pd.DataFrame({col: values}), [col], [])


def test_no_drift_false_flag_rate_is_controlled() -> None:
    """Regression: the old null treated the 160-row reference as the population and flagged
    5-16% of identical-distribution features at a nominal 1%."""
    rng = np.random.default_rng(7)
    alpha = D.FAMILY_ALPHA / 25
    flags = 0
    reps = 300
    for _ in range(reps):
        ref = _profile(rng.normal(size=160))["numeric"]["v"]
        r = D.score_numeric(ref, rng.normal(size=200), alpha)
        flags += r["psi"] > r["threshold"]
    assert flags / reps <= 0.01


def test_real_shift_is_detected() -> None:
    rng = np.random.default_rng(8)
    alpha = D.FAMILY_ALPHA / 25
    hits = 0
    for _ in range(30):
        ref = _profile(rng.normal(size=160))["numeric"]["v"]
        r = D.score_numeric(ref, rng.normal(loc=1.0, size=200), alpha)
        hits += r["psi"] > r["threshold"]
    assert hits >= 28


def test_empty_bins_do_not_explode() -> None:
    """Regression: clipping at 1e-4 made every empty live bin add ~0.69 to PSI."""
    ref = np.full(10, 16.0)
    live = np.r_[np.full(9, 22.0), 0.0]
    assert D.psi_from_counts(ref, live) < 0.45  # one genuinely empty decile still counts
    assert D.psi(ref / ref.sum(), live / live.sum()) > 0.6  # what unsmoothed PSI does


def test_below_min_samples_nothing_is_scored() -> None:
    profile = _profile(np.random.default_rng(0).normal(size=160))
    rows = [{"v": 5.0}] * (D.MIN_SAMPLES - 1)
    assert D.evaluate(profile, rows, []) == ({}, [])


def test_evaluate_bonferroni_and_prediction_distribution() -> None:
    rng = np.random.default_rng(9)
    df = pd.DataFrame({"a": rng.normal(size=160), "b": rng.normal(size=160),
                       "c": rng.choice(["x", "y"], size=160)})  # fmt: skip
    profile = reference_profile(df, ["a", "b"], ["c"])
    profile["prediction"] = _profile(rng.normal(10, 1, size=160), "p")["numeric"]["p"]
    rows = [{"a": float(a), "b": float(b), "c": c}
            for a, b, c in zip(rng.normal(size=300), rng.normal(loc=2, size=300),
                               rng.choice(["x", "y"], size=300), strict=True)]  # fmt: skip
    preds = list(rng.normal(14, 1, size=300))  # outputs shifted by 4 sd
    features, drifted = D.evaluate(profile, rows, preds)
    assert set(features) == {"a", "b", "c", "__prediction__"}
    assert set(drifted) == {"b", "__prediction__"}


def test_categorical_shift() -> None:
    alpha = 0.01
    ok = D.score_categorical({"gas": 0.9, "diesel": 0.1}, 160, ["gas"] * 180 + ["diesel"] * 20,
                             alpha)  # fmt: skip
    shifted = D.score_categorical({"gas": 0.9, "diesel": 0.1}, 160, ["diesel"] * 200, alpha)
    assert ok["psi"] < ok["threshold"] < shifted["psi"]
