from pathlib import Path

import pytest

from modelhub.training.runner import GateFailed, run
from tests.conftest import FAST, ROOT


def test_training_is_deterministic(tmp_path: Path) -> None:
    a = run(ROOT / "configs/car_price.yaml", out_root=tmp_path / "a", overrides=FAST)
    b = run(ROOT / "configs/car_price.yaml", out_root=tmp_path / "b", overrides=FAST)
    assert a["metrics"] == b["metrics"]
    assert a["data_sha256"] == b["data_sha256"]


def test_models_beat_baselines(platform: dict) -> None:
    car = platform["car"]["metrics"]
    assert car["test_mae"] < car["baseline_dummy_median_test_mae"]
    assert car["cv_r2_mean"] > car["baseline_ridge_cv_r2_mean"]
    school = platform["school"]["metrics"]
    assert school["grade_agreement_at_k"] > school["baseline_random_grade_agreement_at_k"]


def test_gate_blocks_a_deliberately_crippled_model(tmp_path: Path) -> None:
    crippled = {"model": {"n_estimators": 5, "max_depth": 1}, "explain": {"permutation_repeats": 1}}
    with pytest.raises(GateFailed):
        run(ROOT / "configs/car_price.yaml", out_root=tmp_path, overrides=crippled)
