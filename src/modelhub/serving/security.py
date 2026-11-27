"""API-key auth (hashed at rest) and per-key token-bucket rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from sqlalchemy import select

from modelhub.db import ApiKey, Database


def hash_key(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def generate_key() -> str:
    return "mh_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Principal:
    name: str
    role: str  # "admin" | "predict"


class KeyStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._cache: dict[str, Principal] = {}
        self._lock = threading.Lock()

    def create(self, name: str, role: str, secret: str | None = None) -> str:
        if role not in ("admin", "predict"):
            raise ValueError("role must be admin or predict")
        secret = secret or generate_key()
        digest = hash_key(secret)
        with self.db.session() as s:
            existing = s.scalar(select(ApiKey).where(ApiKey.name == name))
            if existing is None:
                s.add(ApiKey(name=name, key_sha256=digest, role=role))
            else:
                existing.key_sha256, existing.role = digest, role
        with self._lock:
            self._cache.clear()
        return secret

    def authenticate(self, secret: str | None) -> Principal | None:
        if not secret:
            return None
        digest = hash_key(secret)
        with self._lock:
            hit = self._cache.get(digest)
        if hit:
            return hit
        with self.db.session() as s:
            row = s.scalar(select(ApiKey).where(ApiKey.key_sha256 == digest))
            if row is None or not hmac.compare_digest(row.key_sha256, digest):
                return None
            principal = Principal(name=row.name, role=row.role)
        with self._lock:
            self._cache[digest] = principal
        return principal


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
        """Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= cost:
                self._buckets[key] = (tokens - cost, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, (cost - tokens) / self.rate
