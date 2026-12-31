"""The S3 store against a real S3-compatible server.

Skipped unless MODELHUB_TEST_S3_ENDPOINT is set (CI runs it against the object store in
the kind cluster; locally: port-forward the chart's object store). Credentials come from
AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.
"""

import os
import uuid
from pathlib import Path

import pytest

from modelhub import cli
from modelhub.config import get_settings
from modelhub.storage import IntegrityError, S3ArtifactStore

ENDPOINT = os.environ.get("MODELHUB_TEST_S3_ENDPOINT")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="needs MODELHUB_TEST_S3_ENDPOINT")


@pytest.fixture
def bucket() -> str:
    import boto3

    name = f"modelhub-test-{uuid.uuid4().hex[:12]}"
    client = boto3.client("s3", endpoint_url=ENDPOINT, region_name="us-east-1")
    client.create_bucket(Bucket=name)
    yield name
    for obj in client.list_objects_v2(Bucket=name).get("Contents", []):
        client.delete_object(Bucket=name, Key=obj["Key"])
    client.delete_bucket(Bucket=name)


def _store(bucket: str, cache: Path) -> S3ArtifactStore:
    return S3ArtifactStore(
        bucket, "modelhub", cache, endpoint_url=ENDPOINT, region="us-east-1", path_style=True
    )


def test_round_trip_against_a_real_server(tmp_path: Path, bucket: str) -> None:
    s = _store(bucket, tmp_path / "cache")
    src = tmp_path / "model.skops"
    src.write_bytes(os.urandom(200_000))
    uri, sha = s.put(src)
    assert s.put(src) == (uri, sha)  # second put finds the object and uploads nothing
    assert _store(bucket, tmp_path / "other-cache").read_verified(uri, sha) == src.read_bytes()
    with pytest.raises(FileNotFoundError):
        s.read_verified(uri.replace(sha, "0" * 64), "0" * 64)
    with pytest.raises(IntegrityError):
        _store(bucket, tmp_path / "third-cache").read_verified(uri, "1" * 64)


def test_wrong_credentials_are_an_error_not_a_missing_object(tmp_path: Path, bucket: str) -> None:
    import boto3
    from botocore.exceptions import ClientError

    good = _store(bucket, tmp_path / "cache")
    src = tmp_path / "model.skops"
    src.write_bytes(b"model-bytes")
    uri, sha = good.put(src)
    wrong = boto3.client(
        "s3", endpoint_url=ENDPOINT, region_name="us-east-1",
        aws_access_key_id="not-the-key", aws_secret_access_key="not-the-secret-0123456789",
    )  # fmt: skip
    bad = S3ArtifactStore(bucket, "modelhub", tmp_path / "bad-cache", client=wrong)
    with pytest.raises(ClientError):  # and so not FileNotFoundError
        bad.read_verified(uri, sha)
    other = tmp_path / "other.skops"
    other.write_bytes(b"other-bytes")
    with pytest.raises(ClientError):  # a failed HEAD must not fall through to an upload
        bad.put(other)


def test_train_register_and_load_through_s3(
    tmp_path: Path, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI trains a model, stores it in the bucket, and a fresh process-like registry
    (empty cache) loads it back and verifies its hash."""
    monkeypatch.setenv("MODELHUB_DATABASE_URL", f"sqlite:///{tmp_path / 'registry.db'}")
    monkeypatch.setenv("MODELHUB_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("MODELHUB_S3_BUCKET", bucket)
    monkeypatch.setenv("MODELHUB_S3_ENDPOINT_URL", ENDPOINT or "")
    monkeypatch.setenv("MODELHUB_S3_REGION", "us-east-1")
    monkeypatch.setenv("MODELHUB_S3_PATH_STYLE", "true")
    monkeypatch.setenv("MODELHUB_BLOB_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MODELHUB_AUTO_CREATE_SCHEMA", "false")
    get_settings.cache_clear()
    try:
        assert cli.main(["db", "upgrade"]) == 0
        cfg = "configs/school_recommender.yaml"
        assert cli.main(["train", cfg, "--register", "--alias", "production"]) == 0
        _, reg = cli._registry()
        info = reg.get_version("school-recommender", "production")
        assert info.artifact_uri.startswith(f"s3://{bucket}/modelhub/sha256/")
        for f in (tmp_path / "cache").glob("*"):
            f.unlink()
        assert len(reg.store.read_verified(info.artifact_uri, info.artifact_sha256)) > 1000
        assert cli.main(["bootstrap", cfg]) == 0  # finds it loadable: nothing to train
    finally:
        get_settings.cache_clear()
