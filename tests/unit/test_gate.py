from modelhub.training.gate import check

GATE = {"min": {"test_r2": 0.8}, "max": {"test_mae": 2500}}


def test_passes_when_within_bounds() -> None:
    assert check({"test_r2": 0.9, "test_mae": 1200}, GATE) == []


def test_absolute_floor_and_ceiling() -> None:
    failures = check({"test_r2": 0.7, "test_mae": 3000}, GATE)
    assert len(failures) == 2


def test_regression_against_reference_fails_even_above_floor() -> None:
    ref = {"test_r2": 0.93, "test_mae": 1150}
    assert check({"test_r2": 0.92, "test_mae": 1180}, GATE, ref) == []  # within tolerance
    failures = check({"test_r2": 0.85, "test_mae": 1400}, GATE, ref)
    assert any("regressed" in f and "test_r2" in f for f in failures)
    assert any("regressed" in f and "test_mae" in f for f in failures)


def test_missing_metric_fails() -> None:
    assert check({}, GATE) == ["test_r2: missing", "test_mae: missing"]
