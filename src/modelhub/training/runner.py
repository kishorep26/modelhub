"""Run a training config end to end: train -> gate -> (optionally) register + alias."""

from __future__ import annotations

import json
import logging
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modelhub.registry import Registry
from modelhub.tenants import runtime_fingerprint, schema_fingerprint
from modelhub.training import gate
from modelhub.training.common import TrainResult, git_sha, load_config, sha256_bytes_of
from modelhub.training.pipelines import car_price, school_knn

log = logging.getLogger(__name__)

PIPELINES: dict[str, Callable[[dict[str, Any], Path], TrainResult]] = {
    "car_price_rf": car_price.train,
    "school_knn": school_knn.train,
}


class GateFailed(RuntimeError):
    pass


def run(
    config_path: str | Path,
    *,
    out_root: Path,
    registry: Registry | None = None,
    alias: str | None = None,
    reference_path: Path | None = None,
    enforce_gate: bool = True,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    for key, value in (overrides or {}).items():  # shallow merge, e.g. {"model": {...}}
        cfg[key] = {**cfg[key], **value} if isinstance(value, dict) else value
    name, flavor = cfg["model_name"], cfg["flavor"]
    out_dir = out_root / "runs" / name
    # Any library warning (deprecations, convergence, dtype coercions) fails the run:
    # a model that trained "with warnings" never reaches the registry.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = PIPELINES[flavor](cfg, out_dir)

    reference = gate.load_reference(reference_path, name) if reference_path else None
    failures = gate.check(result.metrics, cfg.get("gate", {}), reference)
    summary: dict[str, Any] = {
        "model_name": name,
        "metrics": result.metrics,
        "gate_failures": failures,
        "data_sha256": sha256_bytes_of(cfg["data"]["path"]),
        "git_sha": git_sha(),
    }
    (out_dir / "metrics.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    if failures:
        for f in failures:
            log.error("GATE FAILED %s: %s", name, f)
        if enforce_gate:
            raise GateFailed(f"{name}: {len(failures)} gate failure(s)")
    else:
        log.info("gate passed for %s", name)

    if registry is not None:
        version = registry.register(
            model_name=name,
            flavor=flavor,
            task=cfg["task"],
            description=" ".join(cfg.get("description", "").split()),
            artifact_path=result.artifact_path,
            data_sha256=summary["data_sha256"],
            git_sha=summary["git_sha"],
            params=result.params,
            metrics=result.metrics,
            extra={
                **result.extra,
                "config": cfg,
                "runtime": runtime_fingerprint(),
                "input_schema_sha256": schema_fingerprint(flavor),
            },
        )
        summary["version"] = version
        log.info("registered %s v%d", name, version)
        if alias:
            registry.set_alias(name, alias, version, actor="trainer")
            log.info("%s@%s -> v%d", name, alias, version)
    return summary
