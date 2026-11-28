"""Loads model versions from the registry (integrity-checked) and keeps them in memory."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from opentelemetry import trace
from sqlalchemy.exc import SQLAlchemyError

from modelhub.registry import Registry, VersionInfo, parse_ref
from modelhub.serving import metrics as M
from modelhub.serving.flavors import FLAVORS, LoadedModel
from modelhub.serving.flavors.base import ArtifactIncompatible, UntrustedArtifact
from modelhub.storage import IntegrityError

log = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

LOAD_ERRORS = (IntegrityError, FileNotFoundError, UntrustedArtifact, ArtifactIncompatible)


class ModelUnavailable(RuntimeError):
    """The registered artifact exists in the registry but cannot be served."""


class RegistryUnavailable(RuntimeError):
    """The registry database is unreachable and there is no cached answer to fall back on."""


@dataclass(frozen=True)
class Served:
    info: VersionInfo
    model: LoadedModel


class ModelCache:
    def __init__(
        self, registry: Registry, max_entries: int = 8, alias_ttl_seconds: float = 5.0
    ) -> None:
        self.registry = registry
        self.max_entries = max_entries
        self.alias_ttl = alias_ttl_seconds
        self._cache: OrderedDict[tuple[str, int], Served] = OrderedDict()
        self._aliases: dict[tuple[str, str], tuple[int, float]] = {}
        # Bumped by every invalidation. A resolve() that started before an invalidation
        # must not write its (now stale) answer back afterwards.
        self._alias_gen: dict[tuple[str, str], int] = {}
        self._load_locks: dict[tuple[str, int], threading.Lock] = {}
        self._lock = threading.Lock()

    # ---------------- aliases ----------------
    def resolve(self, model_name: str, ref: str | int) -> int:
        """Alias -> version, cached for `alias_ttl` seconds.

        Promote/rollback through this process invalidates immediately; other replicas
        pick the change up within the TTL. If the database is down, the last known
        mapping keeps being served (counted in modelhub_stale_alias_total).
        """
        parsed = parse_ref(ref)
        if isinstance(parsed, int):
            return parsed
        key, now = (model_name, parsed), time.monotonic()
        with self._lock:
            hit = self._aliases.get(key)
            gen = self._alias_gen.get(key, 0)
        if hit and hit[1] > now:
            return hit[0]
        try:
            version = self.registry.resolve(model_name, parsed)
        except SQLAlchemyError as e:
            if hit:
                M.STALE_ALIAS.labels(model_name).inc()
                log.error("registry unreachable; serving last known %s@%s", model_name, parsed)
                return hit[0]
            raise RegistryUnavailable("registry database unreachable") from e
        with self._lock:
            if self._alias_gen.get(key, 0) == gen:
                self._aliases[key] = (version, now + self.alias_ttl)
        return version

    def invalidate_alias(self, model_name: str, alias: str) -> None:
        key = (model_name, alias)
        with self._lock:
            self._aliases.pop(key, None)
            self._alias_gen[key] = self._alias_gen.get(key, 0) + 1

    # ---------------- models ----------------
    def get(self, model_name: str, ref: str | int) -> Served:
        return self.load(model_name, self.resolve(model_name, ref))

    def load(self, model_name: str, version: int) -> Served:
        """Return a verified, deserialized model; loads at most once per key at a time."""
        key = (model_name, version)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            lock = self._load_locks.setdefault(key, threading.Lock())
        with lock:  # single-flight: concurrent misses for the same version wait here
            with self._lock:
                if key in self._cache:
                    return self._cache[key]
            served = self._load(model_name, version)
            with self._lock:
                self._cache[key] = served
                self._evict()
                self._load_locks.pop(key, None)
        return served

    def _evict(self) -> None:
        # Versions an alias currently points at are pinned: requests for arbitrary old
        # versions can cycle through the remaining slots but never evict production.
        pinned = {(name, v) for (name, _), (v, _) in self._aliases.items()}
        for key in list(self._cache):
            if len(self._cache) <= self.max_entries:
                break
            if key not in pinned:
                del self._cache[key]
                log.info("evicted %s v%d from model cache", *key)

    def _load(self, model_name: str, version: int) -> Served:
        with tracer.start_as_current_span("model.load") as span:
            span.set_attribute("model.name", model_name)
            span.set_attribute("model.version", version)
            try:
                info = self.registry.get_version(model_name, version)
            except SQLAlchemyError as e:
                raise RegistryUnavailable("registry database unreachable") from e
            try:
                data = self.registry.store.read_verified(info.artifact_uri, info.artifact_sha256)
                model = FLAVORS[info.flavor].load(data, info.extra)
            except LOAD_ERRORS as e:
                M.MODEL_LOAD_FAILURES.labels(model_name, type(e).__name__).inc()
                log.error("cannot load %s v%d: %s", model_name, version, e)
                raise ModelUnavailable(f"{model_name} v{version}: {e}") from e
            log.info("loaded %s v%d (%s)", model_name, version, info.flavor)
            return Served(info=info, model=model)

    def loaded(self) -> list[tuple[str, int]]:
        with self._lock:
            return list(self._cache)
