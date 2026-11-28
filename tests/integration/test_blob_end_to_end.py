"""Offline training uploads to (fake) Vercel Blob; the API then serves from Blob only."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from modelhub import cli
from modelhub.config import Settings, get_settings
from modelhub.serving import app as app_module
from modelhub.storage import BlobArtifactStore
from tests.unit.test_blob_store import FakeBlob


def test_train_upload_then_serve_from_blob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeBlob()
    db_url = f"sqlite:///{tmp_path / 'neon-stand-in.db'}"

    def blob_store(settings: Settings) -> BlobArtifactStore:
        assert settings.storage_backend == "vercel_blob"
        return BlobArtifactStore(settings.blob_prefix, tmp_path / "tmp-cache", client=fake)

    monkeypatch.setenv("MODELHUB_DATABASE_URL", db_url)
    monkeypatch.setenv("MODELHUB_STORAGE_BACKEND", "vercel_blob")
    monkeypatch.setenv("MODELHUB_AUTO_CREATE_SCHEMA", "false")
    monkeypatch.setattr(cli, "make_store", blob_store)
    get_settings.cache_clear()
    try:
        assert cli.main(["db", "upgrade"]) == 0  # alembic owns the schema in production
        cfg = "configs/school_recommender.yaml"
        assert cli.main(["train", cfg, "--register", "--alias", "production"]) == 0
    finally:
        get_settings.cache_clear()
    assert fake.puts == 1
    [pathname] = fake.objects
    assert pathname.startswith("modelhub/sha256/") and pathname.endswith("/model.skops")

    monkeypatch.setattr(app_module, "make_store", blob_store)
    settings = Settings(
        _env_file=None, database_url=db_url, storage_backend="vercel_blob",
        auto_create_schema=False, serverless=True, rate_limit_backend="database",
        bootstrap_api_keys="web:k:predict",
    )  # fmt: skip
    c = TestClient(app_module.create_app(settings))
    r = c.post(
        "/models/school-recommender/versions/production/predict",
        json={"school_name": "Accelerated Learning Center", "k": 2},
        headers={"X-API-Key": "k"},
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["prediction"]["matches"]) == 2
    assert fake.gets == 1 and (tmp_path / "tmp-cache").exists()
