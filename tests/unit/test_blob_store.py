from pathlib import Path
from types import SimpleNamespace

import pytest

from modelhub.storage import BlobArtifactStore, IntegrityError


class FakeBlob:
    """Mimics the subset of `vercel.blob.sync` that BlobArtifactStore uses."""

    class BlobNotFoundError(Exception):
        pass

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts = 0
        self.gets = 0

    def head_blob(self, pathname: str) -> object:
        if pathname not in self.objects:
            raise self.BlobNotFoundError(pathname)
        return object()

    def put_blob(self, pathname: str, body: bytes, *, access: str, **kw: object) -> object:
        assert access == "private" and kw.get("allow_overwrite") is False
        self.puts += 1
        self.objects[pathname] = bytes(body)
        return object()

    def get_blob(self, pathname: str, *, access: str) -> SimpleNamespace:
        assert access == "private"
        self.gets += 1
        if pathname not in self.objects:
            raise self.BlobNotFoundError(pathname)
        return SimpleNamespace(body=self.objects[pathname])


@pytest.fixture
def store(tmp_path: Path) -> tuple[BlobArtifactStore, FakeBlob]:
    fake = FakeBlob()
    return BlobArtifactStore("modelhub", tmp_path / "cache", client=fake), fake


def _artifact(tmp_path: Path, data: bytes, d: str = "a") -> Path:
    p = tmp_path / d / "model.skops"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_put_is_content_addressed_and_uploads_once(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri1, sha = s.put(_artifact(tmp_path, b"model-bytes", "a"))
    uri2, _ = s.put(_artifact(tmp_path, b"model-bytes", "b"))
    assert uri1 == uri2 == f"blob://modelhub/sha256/{sha}/model.skops"
    assert fake.puts == 1


def test_reads_are_verified_and_cached(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri, sha = s.put(_artifact(tmp_path, b"model-bytes"))
    assert s.read_verified(uri, sha) == b"model-bytes"
    assert s.read_verified(uri, sha) == b"model-bytes"
    assert fake.gets == 1  # second read served from the /tmp cache
    (s.cache_dir / sha).write_bytes(b"corrupted cache")
    assert s.read_verified(uri, sha) == b"model-bytes"  # bad cache entry is re-fetched
    assert fake.gets == 2


def test_tampered_blob_is_rejected(tmp_path: Path, store: tuple) -> None:
    s, fake = store
    uri, sha = s.put(_artifact(tmp_path, b"model-bytes"))
    fake.objects[uri.removeprefix("blob://")] = b"swapped"
    with pytest.raises(IntegrityError):
        s.read_verified(uri, sha)
    assert not (s.cache_dir / sha).exists()


def test_missing_blob_and_bad_uris(store: tuple) -> None:
    s, _ = store
    with pytest.raises(FileNotFoundError):
        s.read_verified("blob://modelhub/sha256/" + "0" * 64 + "/model.skops", "0" * 64)
    for bad in ("file://x", "blob://../secrets", "blob:///etc/passwd"):
        with pytest.raises(ValueError):
            s.read_verified(bad, "0" * 64)
