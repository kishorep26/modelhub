"""Alembic migrations must produce exactly the schema the models describe."""

import os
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
