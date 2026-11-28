from pathlib import Path

import pytest

from modelhub.cli import main
from modelhub.config import get_settings


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MODELHUB_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("MODELHUB_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def test_cli_bootstrap_promote_rollback_drift(
    cli_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = "configs/school_recommender.yaml"
    assert main(["bootstrap", cfg]) == 0
    assert main(["bootstrap", cfg]) == 0  # idempotent: second run skips training
    assert main(["train", cfg, "--register", "--alias", "staging"]) == 0
    assert main(["promote", "school-recommender", "2"]) == 0
    assert main(["rollback", "school-recommender"]) == 0
    assert main(["list"]) == 0
    assert main(["create-key", "ci-bot", "--role", "predict"]) == 0
    assert main(["revoke-key", "ci-bot"]) == 0
    assert main(["revoke-key", "ci-bot"]) == 1  # already gone
    assert main(["prune-logs", "--days", "30"]) == 0
    assert main(["drift", "--model", "school-recommender"]) == 0
    out = capsys.readouterr().out
    assert "school-recommender@production rolled back to v1" in out
    assert "aliases={'production': 1, 'staging': 2}" in out
    assert "mh_" in out  # generated API key printed once
    assert '"n_samples": 0' in out
    assert "revoked ci-bot" in out


def test_cli_train_fails_on_gate(cli_env: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    text = Path("configs/school_recommender.yaml").read_text()
    bad.write_text(text.replace("grade_agreement_at_k: 0.52", "grade_agreement_at_k: 0.99"))
    assert main(["train", str(bad), "--out", str(tmp_path / "runs")]) == 1


def test_bootstrap_gate_failure_is_reported_not_raised(cli_env: Path, tmp_path: Path) -> None:
    """Regression: a gate failure during container start-up raised and crash-looped Fly."""
    bad = tmp_path / "bad.yaml"
    text = Path("configs/school_recommender.yaml").read_text()
    bad.write_text(text.replace("grade_agreement_at_k: 0.52", "grade_agreement_at_k: 0.99"))
    assert main(["bootstrap", str(bad)]) == 1  # exit code signals it; no exception
