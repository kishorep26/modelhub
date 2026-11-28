import threading
import time
from pathlib import Path
from typing import Any

import pytest
import skops.io as sio
from sklearn.preprocessing import FunctionTransformer
from sqlalchemy.exc import OperationalError

from modelhub.db import Database
from modelhub.serving.flavors.base import (
    ArtifactIncompatible,
    UntrustedArtifact,
    check_compatibility,
    safe_loads,
)
from modelhub.serving.model_cache import ModelCache, RegistryUnavailable
from modelhub.serving.security import KeyStore, RateLimiter, hash_key
from modelhub.storage import IntegrityError, LocalArtifactStore
from modelhub.tenants import runtime_fingerprint, schema_fingerprint
from modelhub.training.gate import check


# ---------------- artifacts ----------------
def test_artifact_with_non_allowlisted_types_is_refused(tmp_path: Path) -> None:
    # A FunctionTransformer wrapping an arbitrary callable is exactly the kind of object a
    # malicious pickle would smuggle in. skops reports it as untrusted; we refuse to load.
    data = sio.dumps({"pipeline": FunctionTransformer(func=print)})
    with pytest.raises(UntrustedArtifact, match=r"builtins\.print"):
        safe_loads(data)


def test_tampered_artifact_fails_integrity_check(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "store")
    src = tmp_path / "model.skops"
    src.write_bytes(b"original")
    uri, digest = store.put(src)
    store.get_local_path(uri).write_bytes(b"tampered")
    with pytest.raises(IntegrityError):
        store.read_verified(uri, digest)


def test_artifact_uri_cannot_escape_root(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "store")
    with pytest.raises(ValueError):
        store.get_local_path("file://../../etc/passwd")


def test_incompatible_artifacts_are_refused() -> None:
    good = {
        "runtime": runtime_fingerprint(),
        "input_schema_sha256": schema_fingerprint("school_knn"),
    }
    check_compatibility("school_knn", good)
    with pytest.raises(ArtifactIncompatible, match="schema"):
        check_compatibility("car_price_rf", good)  # schema of a different flavor
    with pytest.raises(ArtifactIncompatible, match="scikit-learn"):
        check_compatibility("school_knn", {**good, "runtime": {"scikit-learn": "0.24.2"}})
    with pytest.raises(ArtifactIncompatible, match="no runtime metadata"):
        check_compatibility("school_knn", {})


# ---------------- keys ----------------
@pytest.fixture
def keystore(tmp_path: Path) -> KeyStore:
    db = Database(f"sqlite:///{tmp_path / 'k.db'}")
    db.create_all()
    ks = KeyStore(db, pepper="p1", cache_seconds=0.2)
    yield ks
    db.engine.dispose()


def test_keys_are_hashed_with_a_pepper() -> None:
    assert hash_key("secret", "p1") != hash_key("secret", "p2")
    assert len(hash_key("secret", "p1")) == 64


def test_rotation_and_revocation_take_effect_after_cache_ttl(keystore: KeyStore) -> None:
    other_process = KeyStore(keystore.db, pepper="p1", cache_seconds=60)
    old = keystore.create("web", "predict")
    assert keystore.authenticate(old) is not None  # cached now
    new = other_process.create("web", "predict")  # rotation from "the CLI"
    assert keystore.authenticate(old) is not None  # still cached...
    time.sleep(0.25)
    assert keystore.authenticate(old) is None  # ...but only for cache_seconds
    assert keystore.authenticate(new) is not None
    assert other_process.revoke("web")
    time.sleep(0.25)
    assert keystore.authenticate(new) is None


def test_known_keys_keep_working_during_a_db_outage(keystore: KeyStore) -> None:
    secret = keystore.create("web", "predict")
    assert keystore.authenticate(secret) is not None
    time.sleep(0.25)  # cache entry expired
    real = keystore.db._sessionmaker

    def down(*args: object, **kwargs: object) -> None:
        raise OperationalError("SELECT", {}, Exception("connection refused"))

    keystore.db._sessionmaker = down  # type: ignore[assignment]
    try:
        assert keystore.authenticate(secret) is not None
        with pytest.raises(OperationalError):
            keystore.authenticate("never-seen")
    finally:
        keystore.db._sessionmaker = real  # type: ignore[assignment]


def test_bootstrap_keys_do_not_undo_rotation(keystore: KeyStore) -> None:
    assert keystore.ensure("web", "predict", "bootstrap-secret")
    rotated = keystore.create("web", "predict")
    assert not keystore.ensure("web", "predict", "bootstrap-secret")  # API restart
    assert keystore.authenticate("bootstrap-secret") is None
    assert keystore.authenticate(rotated) is not None


# ---------------- rate limiting ----------------
def test_token_bucket_limits_and_refills() -> None:
    limiter = RateLimiter(per_minute=600, burst=3)  # 10 tokens/s
    assert all(limiter.acquire("k")[0] for _ in range(3))
    allowed, retry = limiter.acquire("k")
    assert not allowed and retry > 0
    assert limiter.acquire("other")[0], "buckets are per key"
    time.sleep(0.15)
    assert limiter.acquire("k")[0]


def test_cost_above_burst_is_rejected_not_retried() -> None:
    with pytest.raises(ValueError, match="exceeds burst"):
        RateLimiter(per_minute=120, burst=20).acquire("k", 25.6)


# ---------------- gate ----------------
def test_gate_rejects_nan() -> None:
    gate = {"min": {"test_r2": 0.8}, "max": {"test_mae": 2500}}
    failures = check({"test_r2": float("nan"), "test_mae": float("inf")}, gate)
    assert len(failures) == 2 and all("not finite" in f for f in failures)


# ---------------- model cache ----------------
class FakeRegistry:
    def __init__(self) -> None:
        self.version = 1
        self.calls = 0
        self.down = False
        self.on_resolve: Any = None

    def resolve(self, name: str, ref: str) -> int:
        self.calls += 1
        if self.down:
            raise OperationalError("SELECT", {}, Exception("connection refused"))
        v = self.version
        if self.on_resolve:
            hook, self.on_resolve = self.on_resolve, None
            hook()
        return v


def test_alias_resolution_is_cached_until_invalidated() -> None:
    reg = FakeRegistry()
    cache = ModelCache(reg, alias_ttl_seconds=60)  # type: ignore[arg-type]
    assert cache.resolve("m", "production") == 1
    reg.version = 2
    assert cache.resolve("m", "production") == 1 and reg.calls == 1
    assert cache.resolve("m", "7") == 7 and reg.calls == 1  # numbers never hit the DB
    cache.invalidate_alias("m", "production")
    assert cache.resolve("m", "production") == 2


def test_stale_read_is_not_written_back_after_invalidation() -> None:
    """Regression: a resolve that read v1 just before a promote+invalidate cached v1 again
    for a full TTL."""
    reg = FakeRegistry()
    cache = ModelCache(reg, alias_ttl_seconds=60)  # type: ignore[arg-type]

    def promote() -> None:
        reg.version = 2
        cache.invalidate_alias("m", "production")

    reg.on_resolve = promote  # the "concurrent" promote lands mid-resolve
    assert cache.resolve("m", "production") == 1  # this request saw the old value...
    assert cache.resolve("m", "production") == 2  # ...but did not poison the cache


def test_db_outage_serves_last_known_alias_else_503() -> None:
    reg = FakeRegistry()
    cache = ModelCache(reg, alias_ttl_seconds=0.01)  # type: ignore[arg-type]
    assert cache.resolve("m", "production") == 1
    time.sleep(0.02)
    reg.down = True
    assert cache.resolve("m", "production") == 1  # stale but serving
    with pytest.raises(RegistryUnavailable):
        cache.resolve("m", "staging")  # never seen: nothing to fall back on


def test_single_flight_and_pinned_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = FakeRegistry()
    cache = ModelCache(reg, max_entries=2, alias_ttl_seconds=60)  # type: ignore[arg-type]
    loads: list[tuple[str, int]] = []

    def fake_load(name: str, version: int) -> Any:
        loads.append((name, version))
        time.sleep(0.05)
        return object()

    monkeypatch.setattr(cache, "_load", fake_load)
    threads = [threading.Thread(target=cache.load, args=("m", 5)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert loads == [("m", 5)], "concurrent misses must load once"
    cache.get("m", "production")  # v1, pinned by the alias
    for v in (10, 11, 12, 13):  # a caller cycling through old versions
        cache.load("m", v)
    assert ("m", 1) in cache.loaded()
