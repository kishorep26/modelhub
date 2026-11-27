"""Loads model versions from the registry (integrity-checked) and keeps them in memory."""

from __future__ import annotations

import logging
import threading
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
    def __init__(self, registry: Registry, max_entries: int = 8) -> None:
        self.registry = registry
        self.max_entries = max_entries
        self._cache: OrderedDict[tuple[str, int], Served] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, model_name: str, ref: str | int) -> Served:
        # Alias -> version is resolved on every call (one indexed PK lookup), so a promote
        # or rollback takes effect on the next request with no restart.
        version = self.registry.resolve(model_name, ref)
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
