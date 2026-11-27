import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from modelhub.config import Settings
from modelhub.db import Database
from modelhub.registry import Registry
from modelhub.serving.app import create_app
from modelhub.storage import LocalArtifactStore
from modelhub.training.runner import run

ROOT = Path(__file__).resolve().parents[1]
PREDICT_KEY = "test-predict-key"
ADMIN_KEY = "test-admin-key"
# Smaller forest keeps the suite fast; the pipeline code path is identical.
FAST = {"model": {"n_estimators": 60}, "explain": {"permutation_repeats": 2}}


def database_url(tmp: Path) -> str:
    """Postgres when MODELHUB_TEST_DATABASE_URL is set (CI), else a throwaway SQLite file."""
    url = os.environ.get("MODELHUB_TEST_DATABASE_URL")
    if url:
        db = Database(url)
        from modelhub.db import Base

        Base.metadata.drop_all(db.engine)
        db.engine.dispose()
        return url
    return f"sqlite:///{tmp / 'modelhub.db'}"


@pytest.fixture(scope="session", autouse=True)
def _chdir_root() -> None:
    os.chdir(ROOT)  # configs reference data/ relative to the repo root


@pytest.fixture(scope="session")
def platform(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, object]]:
    tmp = tmp_path_factory.mktemp("platform")
    url = database_url(tmp)
    db = Database(url)
    db.create_all()
    registry = Registry(db, LocalArtifactStore(tmp / "artifacts"))
    car = run(ROOT / "configs/car_price.yaml", out_root=tmp, registry=registry,
              alias="production", overrides=FAST)  # fmt: skip
    school = run(ROOT / "configs/school_recommender.yaml", out_root=tmp, registry=registry,
                 alias="production")  # fmt: skip
    yield {"tmp": tmp, "url": url, "db": db, "registry": registry, "car": car, "school": school}
    db.engine.dispose()


def make_settings(platform: dict[str, object], **kw: object) -> Settings:
    tmp = platform["tmp"]
    assert isinstance(tmp, Path)
    base: dict[str, object] = {
        "database_url": platform["url"],
        "artifact_root": tmp / "artifacts",
        "bootstrap_api_keys": f"web:{PREDICT_KEY}:predict,ops:{ADMIN_KEY}:admin",
    }
    base.update(kw)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


@pytest.fixture(scope="session")
def client(platform: dict[str, object]) -> Iterator[TestClient]:
    with TestClient(create_app(make_settings(platform))) as c:
        yield c
