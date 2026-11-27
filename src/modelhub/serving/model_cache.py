"""Loads model versions from the registry (integrity-checked) and keeps them in memory."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from opentelemetry import trace

from modelhub.registry import Registry, VersionInfo
from modelhub.serving.flavors import FLAVORS, LoadedModel

log = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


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
        self._lock = threading.Lock()

    def resolve(self, model_name: str, ref: str | int) -> int:
        """Alias -> version, cached for a few seconds.

        Promote/rollback through this process invalidates immediately; other replicas pick
        the change up within `alias_ttl` seconds. The cache also means a scale-to-zero
        Postgres is not touched on every prediction.
        """
        if isinstance(ref, int) or ref.isdigit():
            return int(ref)
        key, now = (model_name, ref), time.monotonic()
        with self._lock:
            hit = self._aliases.get(key)
        if hit and hit[1] > now:
            return hit[0]
        version = self.registry.resolve(model_name, ref)
        with self._lock:
            self._aliases[key] = (version, now + self.alias_ttl)
        return version

    def invalidate_alias(self, model_name: str, alias: str) -> None:
        with self._lock:
            self._aliases.pop((model_name, alias), None)

    def get(self, model_name: str, ref: str | int) -> Served:
        version = self.resolve(model_name, ref)
        key = (model_name, version)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        served = self._load(model_name, version)
        with self._lock:
            self._cache[key] = served
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                evicted, _ = self._cache.popitem(last=False)
                log.info("evicted %s v%d from model cache", *evicted)
        return served

    def _load(self, model_name: str, version: int) -> Served:
        with tracer.start_as_current_span("model.load") as span:
            span.set_attribute("model.name", model_name)
            span.set_attribute("model.version", version)
            info = self.registry.get_version(model_name, version)
            path = self.registry.store.verify(info.artifact_uri, info.artifact_sha256)
            model = FLAVORS[info.flavor].load(path, info.extra)
            log.info("loaded %s v%d (%s)", model_name, version, info.flavor)
            return Served(info=info, model=model)

    def loaded(self) -> list[tuple[str, int]]:
        with self._lock:
            return list(self._cache)
