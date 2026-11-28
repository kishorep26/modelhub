"""Data-drift check: Population Stability Index of logged inputs vs. the training profile.

Run as a scheduled job (`modelhub drift --model car-price`); results go to the
drift_reports table and are served at /models/{name}/drift (shown in the web monitoring view).

Why not just "PSI > 0.2"? With the sample sizes this project sees, plain PSI is mostly noise:
  * PSI is biased upward for small samples, and the *reference* is itself a small sample
    (162 cars), so even identical populations produce large PSI values.
  * Empty bins: clipping proportions at 1e-4 makes every empty live bin add ~0.7 to PSI.
  * Testing ~25 features at once turns a per-feature false-alarm rate into near-certain
    report-level false alarms.

So: counts are smoothed (Jeffreys, +0.5 per bin) on both sides, each feature's threshold is
the (1 - alpha/F) quantile of PSI under "no drift", simulated by drawing BOTH a reference
sample of the training size and a live sample of the observed size from the same
distribution (Bonferroni over F tested features, family-wise alpha = 5%), never below the
0.2 rule of thumb, and nothing is tested below MIN_SAMPLES. The model's output distribution
is checked too when the training profile has one (car-price).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import numpy as np
from sqlalchemy import select

from modelhub.db import Database, DriftReport, PredictionLog
from modelhub.registry import Registry

PSI_FLOOR = 0.2
FAMILY_ALPHA = 0.05
MIN_SAMPLES = 200
NULL_SIMULATIONS = 4000


def _smooth(counts: np.ndarray) -> np.ndarray:
    c = np.asarray(counts, dtype=float) + 0.5
    return c / c.sum(axis=-1, keepdims=True)


def psi_from_counts(ref_counts: np.ndarray, live_counts: np.ndarray) -> np.ndarray:
    """PSI between smoothed count vectors; works on (bins,) or (sims, bins) arrays."""
    e, a = _smooth(ref_counts), _smooth(live_counts)
    return np.sum((a - e) * np.log(a / e), axis=-1)


def psi(expected: np.ndarray, actual: np.ndarray) -> float:
    """Plain PSI between two proportion vectors (no smoothing); kept for reference/tests."""
    e = np.clip(np.asarray(expected, dtype=float), 1e-6, None)
    a = np.clip(np.asarray(actual, dtype=float), 1e-6, None)
    return float(np.sum((a - e) * np.log(a / e)))


def null_threshold(
    expected: np.ndarray, n_ref: int, n_live: int, alpha: float, seed: int = 0
) -> float:
    """PSI exceeded with probability `alpha` when reference and live share a distribution."""
    rng = np.random.default_rng(seed)
    p = np.asarray(expected, dtype=float)
    p = p / p.sum()
    ref = rng.multinomial(n_ref, p, size=NULL_SIMULATIONS)
    live = rng.multinomial(n_live, p, size=NULL_SIMULATIONS)
    return float(np.quantile(psi_from_counts(ref, live), 1 - alpha))


@lru_cache(maxsize=256)
def quantile_bin_null_threshold(
    n_bins: int, n_ref: int, n_live: int, alpha: float, seed: int = 0
) -> float:
    """Exact null for a continuous feature: replay the whole procedure.

    Reference bins are the *reference sample's own* quantiles (see reference_profile), so
    the reference proportions are not multinomial draws. PSI is invariant to monotone
    transforms, so simulating with uniforms is exact for any continuous distribution:
    draw a reference sample, build quantile edges, draw a live sample, bin both, score.
    """
    rng = np.random.default_rng(seed)
    scores = np.empty(NULL_SIMULATIONS)
    qs = np.linspace(0, 1, n_bins + 1)
    for i in range(NULL_SIMULATIONS):
        ref = rng.random(n_ref)
        edges = np.unique(np.quantile(ref, qs))
        inner = edges[1:-1]
        b = len(edges) - 1
        ref_counts = np.bincount(np.searchsorted(inner, ref, side="right"), minlength=b)
        live_counts = np.bincount(
            np.searchsorted(inner, rng.random(n_live), side="right"), minlength=b
        )
        scores[i] = psi_from_counts(ref_counts, live_counts)
    return float(np.quantile(scores, 1 - alpha))


def _bin_counts(ref: dict[str, Any], values: np.ndarray) -> np.ndarray:
    edges = np.asarray(ref["edges"], dtype=float)
    inner = edges[1:-1]  # outer bins are open-ended so out-of-range values still count
    return np.bincount(np.searchsorted(inner, values, side="right"), minlength=len(edges) - 1)


def score_numeric(ref: dict[str, Any], values: np.ndarray, alpha: float) -> dict[str, Any]:
    expected = np.asarray(ref["proportions"], dtype=float)
    n_ref = int(ref.get("n", 200))
    observed = float(psi_from_counts(expected * n_ref, _bin_counts(ref, values)))
    # Continuous features: quantile-binning null. Discrete features (ties collapse bins,
    # proportions are category frequencies): multinomial two-sample null. Use the larger.
    threshold = max(
        PSI_FLOOR,
        null_threshold(expected, n_ref, len(values), alpha),
        quantile_bin_null_threshold(len(expected), n_ref, len(values), round(alpha, 8)),
    )
    return {"psi": round(observed, 4), "threshold": round(threshold, 4),
            "live_mean": float(values.mean()), "train_mean": ref["mean"]}  # fmt: skip


def score_categorical(
    ref: dict[str, float], n_ref: int, values: list[str], alpha: float
) -> dict[str, Any]:
    cats = sorted(set(ref) | set(values))
    expected = np.array([ref.get(c, 0.0) for c in cats])
    live = np.array([values.count(c) for c in cats], dtype=float)
    observed = float(psi_from_counts(expected * n_ref, live))
    # unseen categories get a tiny probability in the null so they can still be simulated
    null_p = np.clip(expected, 0.5 / n_ref, None)
    threshold = max(PSI_FLOOR, null_threshold(null_p, n_ref, len(values), alpha))
    return {"psi": round(observed, 4), "threshold": round(threshold, 4)}


def evaluate(
    profile: dict[str, Any], rows: list[dict[str, Any]], predictions: list[float]
) -> tuple[dict[str, Any], list[str]]:
    """Score every feature with enough samples; returns (per-feature results, drifted)."""
    numeric: dict[str, np.ndarray] = {}
    for col in profile.get("numeric", {}):
        vals = np.array([r[col] for r in rows if r.get(col) is not None], dtype=float)
        if len(vals) >= MIN_SAMPLES:
            numeric[col] = vals
    categorical: dict[str, list[str]] = {}
    for col in profile.get("categorical", {}):
        cvals = [str(r[col]) for r in rows if r.get(col) is not None]
        if len(cvals) >= MIN_SAMPLES:
            categorical[col] = cvals
    pred_ref = profile.get("prediction")
    check_pred = pred_ref is not None and len(predictions) >= MIN_SAMPLES
    n_tests = len(numeric) + len(categorical) + int(check_pred)
    if n_tests == 0:
        return {}, []
    alpha = FAMILY_ALPHA / n_tests  # Bonferroni: family-wise false-alarm rate <= 5%
    n_ref = int(profile.get("n", 200))
    features: dict[str, Any] = {}
    for col, vals in numeric.items():
        features[col] = score_numeric(profile["numeric"][col], vals, alpha)
    for col, cvals in categorical.items():
        features[col] = score_categorical(profile["categorical"][col], n_ref, cvals, alpha)
    if check_pred and pred_ref is not None:
        features["__prediction__"] = score_numeric(pred_ref, np.asarray(predictions), alpha)
    drifted = []
    for col, f in features.items():
        f["status"] = (
            "drift"
            if f["psi"] > f["threshold"]
            else "warn"
            if f["psi"] > 0.75 * f["threshold"]
            else "ok"
        )
        if f["status"] == "drift":
            drifted.append(col)
    return features, drifted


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
        predictions = [
            float(o["predicted_price"])
            for log_row in logs
            for o in (log_row.outputs or [])
            if "predicted_price" in o
        ]
    features, drifted = evaluate(profile, rows, predictions)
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
