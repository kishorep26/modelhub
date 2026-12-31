from pathlib import Path
from typing import Any

import pytest

from modelhub.config import Settings
from modelhub.storage import IntegrityError, S3ArtifactStore, make_store


class FakeClientError(Exception):
    """Shaped like botocore.exceptions.ClientError: the store only reads `.response`."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data


class FakeS3:
    """Mimics the subset of a boto3 S3 client that S3ArtifactStore uses."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.puts = 0
        self.gets = 0
        self.fail_with: Exception | None = None

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.fail_with:
            raise self.fail_with
        if (Bucket, Key) not in self.objects:
            raise FakeClientError("404", 404)  # HEAD has no body, so S3 reports a bare 404
        return {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict[str, Any]:
        self.puts += 1
        self.objects[(Bucket, Key)] = bytes(Body)
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.fail_with:
            raise self.fail_with
        self.gets += 1
        if (Bucket, Key) not in self.objects:
            raise FakeClientError("NoSuchKey", 404)
        return {"Body": FakeBody(self.objects[(Bucket, Key)])}


@pytest.fixture
def store(tmp_path: Path) -> tuple[S3ArtifactStore, FakeS3]:
    fake = FakeS3()
    return S3ArtifactStore("models", "modelhub", tmp_path / "cache", client=fake), fake


def _artifact(tmp_path: Path, data: bytes, d: str = "a") -> Path:
    p = tmp_path / d / "model.skops"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_put_is_content_addressed_and_uploads_once(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri1, sha = s.put(_artifact(tmp_path, b"model-bytes", "a"))
    uri2, _ = s.put(_artifact(tmp_path, b"model-bytes", "b"))
    assert uri1 == uri2 == f"s3://models/modelhub/sha256/{sha}/model.skops"
    assert fake.puts == 1


def test_reads_are_verified_and_cached(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri, sha = s.put(_artifact(tmp_path, b"model-bytes"))
    assert s.read_verified(uri, sha) == b"model-bytes"
    assert s.read_verified(uri, sha) == b"model-bytes"
    assert fake.gets == 1  # second read served from the local cache
    (s.cache_dir / sha).write_bytes(b"corrupted cache")
    assert s.read_verified(uri, sha) == b"model-bytes"  # bad cache entry is re-fetched
    assert fake.gets == 2


def test_tampered_object_is_rejected(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri, sha = s.put(_artifact(tmp_path, b"model-bytes"))
    fake.objects[("models", uri.removeprefix("s3://models/"))] = b"swapped"
    with pytest.raises(IntegrityError):
        s.read_verified(uri, sha)
    assert not (s.cache_dir / sha).exists()


def test_missing_object_and_bad_uris(store: tuple) -> None:
    s, _ = store
    with pytest.raises(FileNotFoundError):
        s.read_verified("s3://models/modelhub/sha256/" + "0" * 64 + "/model.skops", "0" * 64)
    for bad in (
        "file://x",
        "s3://other-bucket/modelhub/sha256/x/model.skops",  # never read another bucket
        "s3://models/../secrets",
        "s3://models/",
        "s3://models",
    ):
        with pytest.raises(ValueError):
            s.read_verified(bad, "0" * 64)


def test_errors_other_than_not_found_are_not_swallowed(tmp_path: Path, store: tuple) -> None:
    """An access-denied or outage must not look like "missing" (a put would then overwrite,
    and a read would report the model as absent)."""
    s, fake = store
    uri, sha = s.put(_artifact(tmp_path, b"model-bytes"))
    fake.fail_with = FakeClientError("AccessDenied", 403)
    with pytest.raises(FakeClientError):
        s.put(_artifact(tmp_path, b"other-bytes", "b"))
    with pytest.raises(FakeClientError):
        s.read_verified(uri, sha)
    assert fake.puts == 1


def test_bucket_is_required() -> None:
    with pytest.raises(ValueError, match="MODELHUB_S3_BUCKET"):
        S3ArtifactStore("", "modelhub", Path("/tmp/x"), client=FakeS3())


def test_make_store_selects_s3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("boto3")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    settings = Settings(
        _env_file=None, storage_backend="s3", s3_bucket="models", s3_region="us-east-1",
        s3_endpoint_url="http://127.0.0.1:9", s3_path_style=True, blob_cache_dir=tmp_path,
    )  # fmt: skip
    s = make_store(settings)
    assert isinstance(s, S3ArtifactStore) and s.bucket == "models" and s.prefix == "modelhub"
