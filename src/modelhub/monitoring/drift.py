"""Data-drift check: Population Stability Index of logged inputs vs. the training profile.

Run as a scheduled job (`modelhub drift --model car-price`); results go to the
drift_reports table and are served at /models/{name}/drift (shown in the web monitoring view).
Rule of thumb: PSI < 0.1 stable, 0.1-0.2 moderate shift, > 0.2 significant shift.

PSI is biased upward for small samples (roughly (bins - 1) / n even with no drift), so a
feature is only flagged when its PSI exceeds BOTH the rule-of-thumb threshold and the 99th
percentile of PSI under "no drift", simulated by drawing n samples from the training
proportions. Without this, 30-50 perfectly in-distribution requests get flagged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import select

from modelhub.db import Database, DriftReport, PredictionLog
from modelhub.registry import Registry

EPS = 1e-4
PSI_WARN, PSI_DRIFT = 0.1, 0.2
MIN_SAMPLES = 30
NULL_SIMULATIONS = 500
NULL_QUANTILE = 0.99


def psi(expected: np.ndarray, actual: np.ndarray) -> float:
    e = np.clip(np.asarray(expected, dtype=float), EPS, None)
    a = np.clip(np.asarray(actual, dtype=float), EPS, None)
    return float(np.sum((a - e) * np.log(a / e)))


def null_threshold(expected: np.ndarray, n: int, seed: int = 0) -> float:
    """PSI value exceeded only (1 - NULL_QUANTILE) of the time when there is no drift."""
    rng = np.random.default_rng(seed)
    p = np.asarray(expected, dtype=float)
    p = p / p.sum()
    draws = rng.multinomial(n, p, size=NULL_SIMULATIONS) / n
    scores = [psi(p, d) for d in draws]
    return float(np.quantile(scores, NULL_QUANTILE))


def _numeric_props(ref: dict[str, Any], values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    edges = np.asarray(ref["edges"], dtype=float)
    inner = edges[1:-1]  # outer bins are open-ended so out-of-range values still count
    counts = np.bincount(np.searchsorted(inner, values, side="right"), minlength=len(edges) - 1)
    return np.asarray(ref["proportions"]), counts / float(max(1, int(counts.sum())))


def _categorical_props(ref: dict[str, float], values: list[str]) -> tuple[np.ndarray, np.ndarray]:
    cats = sorted(set(ref) | set(values))
    n = max(1, len(values))
    actual = np.array([values.count(c) / n for c in cats])
    expected = np.array([ref.get(c, 0.0) for c in cats])
    return expected, actual


def numeric_psi(ref: dict[str, Any], values: np.ndarray) -> float:
    return psi(*_numeric_props(ref, values))


def categorical_psi(ref: dict[str, float], values: list[str]) -> float:
    return psi(*_categorical_props(ref, values))


def run_drift_check(
    db: Database, registry: Registry, model_name: str, hours: int = 24, alias: str = "production"
) -> DriftReport:
    info = registry.get_version(model_name, alias)
    profile = info.extra.get("reference_profile", {})
    end = datetime.now(UTC)
    start = end - timedelta(hours=hours)
    with db.session() as s:
        logs = s.scalars(
            select(PredictionLog).where(
                PredictionLog.model_name == model_name,
                PredictionLog.version == info.version,
                PredictionLog.status == "ok",
                PredictionLog.created_at >= start,
            )
        ).all()
        rows = [f for log_row in logs for f in (log_row.features or [])]

    features: dict[str, Any] = {}
    drifted: list[str] = []
    if len(rows) >= MIN_SAMPLES:
        for col, ref in profile.get("numeric", {}).items():
            vals = np.array([r[col] for r in rows if r.get(col) is not None], dtype=float)
            if len(vals) < MIN_SAMPLES:
                continue
            expected, actual = _numeric_props(ref, vals)
            features[col] = {
                "psi": round(psi(expected, actual), 4),
                "threshold": round(max(PSI_DRIFT, null_threshold(expected, len(vals))), 4),
                "live_mean": float(vals.mean()),
                "train_mean": ref["mean"],
            }
        for col, ref in profile.get("categorical", {}).items():
            cvals = [str(r[col]) for r in rows if r.get(col) is not None]
            if len(cvals) >= MIN_SAMPLES:
                expected, actual = _categorical_props(ref, cvals)
                features[col] = {
                    "psi": round(psi(expected, actual), 4),
                    "threshold": round(max(PSI_DRIFT, null_threshold(expected, len(cvals))), 4),
                }
        for col, f in features.items():
            warn_at = max(PSI_WARN, 0.75 * f["threshold"])
            f["status"] = (
                "drift" if f["psi"] > f["threshold"] else "warn" if f["psi"] > warn_at else "ok"
            )
            if f["status"] == "drift":
                drifted.append(col)

    report = DriftReport(
        model_name=model_name,
        version=info.version,
        window_start=start,
        window_end=end,
        n_samples=len(rows),
        features=features,
        drifted=drifted,
    )
    with db.session() as s:
        s.add(report)
    return report
