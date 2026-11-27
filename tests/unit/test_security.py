import time
from pathlib import Path

import pytest
import skops.io as sio
from sklearn.preprocessing import FunctionTransformer

from modelhub.serving.flavors.base import UntrustedArtifact, safe_load
from modelhub.serving.security import RateLimiter, hash_key
from modelhub.storage import IntegrityError, LocalArtifactStore


def test_artifact_with_non_allowlisted_types_is_refused(tmp_path: Path) -> None:
    # A FunctionTransformer wrapping an arbitrary callable is exactly the kind of object a
    # malicious pickle would smuggle in. skops reports it as untrusted; we refuse to load.
    path = tmp_path / "evil.skops"
    sio.dump({"pipeline": FunctionTransformer(func=print)}, path)
    with pytest.raises(UntrustedArtifact, match=r"builtins\.print"):
        safe_load(path)


def test_tampered_artifact_fails_integrity_check(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "store")
    src = tmp_path / "model.skops"
    src.write_bytes(b"original")
    uri, digest = store.put(src, "m", 1)
    store.get_local_path(uri).write_bytes(b"tampered")
    with pytest.raises(IntegrityError):
        store.verify(uri, digest)


def test_artifact_uri_cannot_escape_root(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "store")
    with pytest.raises(ValueError):
        store.get_local_path("file://../../etc/passwd")


def test_keys_are_hashed() -> None:
    assert hash_key("secret") != "secret" and len(hash_key("secret")) == 64


def test_token_bucket_limits_and_refills() -> None:
    limiter = RateLimiter(per_minute=600, burst=3)  # 10 tokens/s
    assert all(limiter.acquire("k")[0] for _ in range(3))
    allowed, retry = limiter.acquire("k")
    assert not allowed and retry > 0
    assert limiter.acquire("other")[0], "buckets are per key"
    time.sleep(0.15)
    assert limiter.acquire("k")[0]
