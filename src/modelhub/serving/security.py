"""API-key auth (keyed hash at rest) and per-key token-bucket rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from modelhub.db import ApiKey, Database
from modelhub.serving import metrics as M

DEFAULT_PEPPER = "modelhub-dev-pepper-change-me"


def hash_key(secret: str, pepper: str = DEFAULT_PEPPER) -> str:
    """HMAC-SHA256 with a server-side pepper (MODELHUB_KEY_PEPPER, never stored in the DB).

    Generated keys have 256 bits of entropy, but bootstrap keys are human-chosen; with a
    pepper, a leaked api_keys table alone is not enough to brute-force them offline.
    """
    return hmac.new(pepper.encode(), secret.encode(), hashlib.sha256).hexdigest()


def generate_key() -> str:
    return "mh_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Principal:
    name: str
    role: str  # "admin" | "predict"


class KeyStore:
    """Keys are looked up by their keyed hash (an indexed equality lookup on a hash, so
    there is no secret-dependent string comparison to time). Successful lookups are cached
    for `cache_seconds`, which bounds how long a revoked or rotated key keeps working on
    a replica that did not perform the revocation."""

    def __init__(
        self, db: Database, pepper: str = DEFAULT_PEPPER, cache_seconds: float = 30.0
    ) -> None:
        self.db = db
        self.pepper = pepper
        self.cache_seconds = cache_seconds
        self._cache: dict[str, tuple[Principal, float]] = {}
        self._lock = threading.Lock()

    def create(self, name: str, role: str, secret: str | None = None) -> str:
        """Create or rotate `name`. Returns the secret (only time it is visible)."""
        _check_role(role)
        secret = secret or generate_key()
        digest = hash_key(secret, self.pepper)
        with self.db.session() as s:
            existing = s.scalar(select(ApiKey).where(ApiKey.name == name))
            if existing is None:
                s.add(ApiKey(name=name, key_sha256=digest, role=role))
            else:
                existing.key_sha256, existing.role = digest, role
        self._clear()
        return secret

    def ensure(self, name: str, role: str, secret: str) -> bool:
        """Insert-if-absent, used for bootstrap keys from env vars: restarting the API must
        not undo a rotation or revocation done with the CLI. Returns True if inserted."""
        _check_role(role)
        with self.db.session() as s:
            if s.scalar(select(ApiKey.id).where(ApiKey.name == name)) is not None:
                return False
            s.add(ApiKey(name=name, key_sha256=hash_key(secret, self.pepper), role=role))
        return True

    def revoke(self, name: str) -> bool:
        with self.db.session() as s:
            deleted = s.execute(delete(ApiKey).where(ApiKey.name == name))
        self._clear()
        return bool(getattr(deleted, "rowcount", 0))

    def authenticate(self, secret: str | None) -> Principal | None:
        """Raises SQLAlchemyError if the DB is down and the key isn't cached (-> 503)."""
        if not secret:
            return None
        digest = hash_key(secret, self.pepper)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(digest)
        if hit and hit[1] > now:
            return hit[0]
        try:
            with self.db.session() as s:
                row = s.scalar(select(ApiKey).where(ApiKey.key_sha256 == digest))
                principal = Principal(name=row.name, role=row.role) if row else None
        except SQLAlchemyError:
            if hit:  # DB down: keep honouring keys we verified before the outage
                M.STALE_AUTH.inc()
                return hit[0]
            raise  # unknown key and no way to check it -> 503
        with self._lock:
            if principal is None:
                self._cache.pop(digest, None)
            else:
                self._cache[digest] = (principal, now + self.cache_seconds)
        return principal

    def _clear(self) -> None:
        with self._lock:
            self._cache.clear()


def _check_role(role: str) -> None:
    if role not in ("admin", "predict"):
        raise ValueError("role must be admin or predict")


class RateLimiter:
    """In-process token bucket per key.

    Limitation (documented): state is per API process. With N replicas the effective limit
    is N x the configured rate; a shared store (Redis) would be needed to make it global.
    """

    def __init__(self, per_minute: int, burst: int) -> None:
        self.rate = per_minute / 60.0
        self.burst = float(burst)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def acquire(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Returns (allowed, retry_after_seconds). Callers must reject cost > burst up
        front: such a request could never be satisfied, so a Retry-After would be a lie."""
        if cost > self.burst:
            raise ValueError(f"cost {cost} exceeds burst {self.burst}")
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= cost:
                self._buckets[key] = (tokens - cost, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, (cost - tokens) / self.rate
