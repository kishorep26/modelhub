"""Data-drift check: Population Stability Index of logged inputs vs. the training profile.

Run as a scheduled job (`modelhub drift --model car-price`); results go to the
drift_reports table and are served at /models/{name}/drift (shown in the web monitoring view).
Rule of thumb: PSI < 0.1 stable, 0.1-0.2 moderate shift, > 0.2 significant shift.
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


def psi(expected: np.ndarray, actual: np.ndarray) -> float:
    e = np.clip(np.asarray(expected, dtype=float), EPS, None)
    a = np.clip(np.asarray(actual, dtype=float), EPS, None)
    return float(np.sum((a - e) * np.log(a / e)))


def numeric_psi(ref: dict[str, Any], values: np.ndarray) -> float:
    edges = np.asarray(ref["edges"], dtype=float)
    inner = edges[1:-1]  # outer bins are open-ended so out-of-range values still count
    counts = np.bincount(np.searchsorted(inner, values, side="right"), minlength=len(edges) - 1)
    return psi(np.asarray(ref["proportions"]), counts / float(max(1, int(counts.sum()))))


def categorical_psi(ref: dict[str, float], values: list[str]) -> float:
    cats = sorted(set(ref) | set(values))
    n = max(1, len(values))
    actual = np.array([values.count(c) / n for c in cats])
    expected = np.array([ref.get(c, 0.0) for c in cats])
    return psi(expected, actual)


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
            score = numeric_psi(ref, vals)
            features[col] = {"psi": round(score, 4), "live_mean": float(vals.mean()),
                             "train_mean": ref["mean"]}  # fmt: skip
        for col, ref in profile.get("categorical", {}).items():
            cvals = [str(r[col]) for r in rows if r.get(col) is not None]
            if len(cvals) >= MIN_SAMPLES:
                features[col] = {"psi": round(categorical_psi(ref, cvals), 4)}
        for col, f in features.items():
            f["status"] = (
                "drift" if f["psi"] > PSI_DRIFT else "warn" if f["psi"] > PSI_WARN else "ok"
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
