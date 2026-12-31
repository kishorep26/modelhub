"""Alembic migrations must produce exactly the schema the models describe."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from modelhub.cli import main
from modelhub.config import get_settings


def _run(url: str, monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setenv("MODELHUB_MIGRATION_DATABASE_URL", url)
    get_settings.cache_clear()
    try:
        return main(["db", *args])
    finally:
        get_settings.cache_clear()


def _upgrade_then_check(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(url, monkeypatch, "upgrade") == 0
    assert _run(url, monkeypatch, "upgrade") == 0  # idempotent
    assert _run(url, monkeypatch, "check") == 0  # no diff between migrations and models
    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
        with engine.connect() as c:
            head = c.execute(text("select version_num from alembic_version")).scalar()
    finally:
        engine.dispose()
    assert head == "0001"
    assert {"model_versions", "model_aliases", "alias_events", "api_keys", "prediction_logs",
            "drift_reports", "rate_limit_buckets", "registered_models"} <= tables  # fmt: skip


def test_migrations_match_models_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _upgrade_then_check(f"sqlite:///{tmp_path / 'm.db'}", monkeypatch)


@pytest.mark.postgres
@pytest.mark.skipif(
    not os.environ.get("MODELHUB_TEST_DATABASE_URL"), reason="needs MODELHUB_TEST_DATABASE_URL"
)
def test_migrations_match_models_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    base = os.environ["MODELHUB_TEST_DATABASE_URL"]
    server = base.rsplit("/", 1)[0]
    admin = create_engine(f"{server}/postgres", isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text("drop database if exists modelhub_migrations_test"))
            c.execute(text("create database modelhub_migrations_test"))
        _upgrade_then_check(f"{server}/modelhub_migrations_test", monkeypatch)
        with admin.connect() as c:
            c.execute(text("drop database modelhub_migrations_test"))
    finally:
        admin.dispose()


@pytest.mark.postgres
@pytest.mark.skipif(
    not os.environ.get("MODELHUB_TEST_DATABASE_URL"), reason="needs MODELHUB_TEST_DATABASE_URL"
)
def test_concurrent_upgrades_on_an_empty_database_all_succeed() -> None:
    """Every replica runs `db upgrade` before it starts, so several hit an empty database
    at the same moment. The advisory lock makes one of them create the schema while the
    rest wait and then find nothing to do."""
    base = os.environ["MODELHUB_TEST_DATABASE_URL"]
    server = base.rsplit("/", 1)[0]
    url = f"{server}/modelhub_concurrent_migrations_test"
    admin = create_engine(f"{server}/postgres", isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text("drop database if exists modelhub_concurrent_migrations_test"))
            c.execute(text("create database modelhub_concurrent_migrations_test"))
        env = {**os.environ, "MODELHUB_MIGRATION_DATABASE_URL": url}
        procs = [
            subprocess.Popen(
                [sys.executable, "-m", "modelhub.cli", "db", "upgrade", "--wait", "10"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(6)
        ]
        results = [(p.wait(timeout=120), p.stderr.read() if p.stderr else "") for p in procs]
        assert [code for code, _ in results] == [0] * 6, [err[-400:] for _, err in results]
        engine = create_engine(url)
        try:
            with engine.connect() as c:
                assert c.execute(text("select version_num from alembic_version")).all() == [
                    ("0001",)
                ]
        finally:
            engine.dispose()
        with admin.connect() as c:
            c.execute(text("drop database modelhub_concurrent_migrations_test"))
    finally:
        admin.dispose()


def test_upgrade_can_wait_for_the_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(f"sqlite:///{tmp_path / 'w.db'}", monkeypatch, "upgrade", "--wait", "5") == 0


def test_waiting_gives_up_after_the_deadline() -> None:
    from sqlalchemy.exc import OperationalError

    from modelhub.cli import _wait_for_database

    start = time.monotonic()
    with pytest.raises(OperationalError):  # nothing listens on port 9
        _wait_for_database("postgresql+psycopg://u:p@127.0.0.1:9/x?connect_timeout=1", 1.5)
    assert 1.0 <= time.monotonic() - start < 15


def test_neon_urls_are_normalised() -> None:
    from modelhub.config import Settings, normalize_database_url

    neon = "postgres://u:p@ep-x-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    assert normalize_database_url(neon) == (
        "postgresql+psycopg://u:p@ep-x-pooler.us-east-2.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    s = Settings(
        _env_file=None, DATABASE_URL=neon, DATABASE_URL_UNPOOLED=neon.replace("-pooler", "")
    )
    assert s.database_url.startswith("postgresql+psycopg://") and "-pooler" in s.database_url
    assert "-pooler" not in s.effective_migration_url
