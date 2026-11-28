"""School-similarity pipeline.

The original project trained KNN/RandomForest/SVM *classifiers* with School_name as the
label, i.e. 220 classes with exactly one example each. A classifier cannot generalise
from that; it was nearest-neighbour lookup in disguise (and "RF" with 5 trees returned
mostly arbitrary schools). Here the problem is framed honestly as content-based
similarity search, and evaluated with proxy metrics against a random baseline.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import skops.io as sio
from sklearn.impute import SimpleImputer
from sklearn.model_selection import KFold
from sklearn.neighbors import NearestNeighbors
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from modelhub.tenants.schools import LEVEL_COLUMNS, log_transform
from modelhub.training.common import TrainResult, reference_profile
from modelhub.training.validation import schools_raw_schema

log = logging.getLogger(__name__)
LEVELS = list(LEVEL_COLUMNS.values())


def load_dataset(path: str | Path) -> pd.DataFrame:
    df = schools_raw_schema.validate(pd.read_csv(path))
    df["School_name"] = df["School_name"].str.strip()
    df["city"] = df["city"].str.strip()
    return df.reset_index(drop=True)


def fit_index(
    x: np.ndarray, features: list[str], log_features: list[str], metric: str
) -> tuple[Pipeline, NearestNeighbors]:
    """Impute (median) + standardise using only the rows passed in, then build the index."""
    prep = Pipeline([("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())])
    z = prep.fit_transform(log_transform(x, features, log_features))
    return prep, NearestNeighbors(metric=metric).fit(z)


def apply_sentinels(df: pd.DataFrame, sentinels: dict[str, float]) -> pd.DataFrame:
    df = df.copy()
    for col, value in sentinels.items():
        df.loc[np.isclose(df[col], value), col] = np.nan
    return df


def _jaccard(a: np.ndarray, b: np.ndarray) -> float:
    inter = np.logical_and(a, b).sum()
    union = np.logical_or(a, b).sum()
    return float(inter / union) if union else 1.0


def proxy_scores(df: pd.DataFrame, query_idx: np.ndarray, rec_idx: np.ndarray) -> dict[str, float]:
    """rec_idx: (n_queries, k) indices into df."""
    grade = df["school_grade"].to_numpy()
    city = df["city"].to_numpy()
    levels = df[LEVELS].to_numpy().astype(bool)
    g = (grade[rec_idx] == grade[query_idx][:, None]).mean()
    c = (city[rec_idx] == city[query_idx][:, None]).mean()
    j = np.mean(
        [
            _jaccard(levels[q], levels[r])
            for q, row in zip(query_idx, rec_idx, strict=True)
            for r in row
        ]
    )
    return {"grade_agreement": float(g), "city_agreement": float(c), "level_jaccard": float(j)}


def majority_recommendations(df: pd.DataFrame, train_idx: np.ndarray, n_queries: int,
                             k: int) -> np.ndarray:  # fmt: skip
    """Stronger-than-random baseline: always recommend schools with the training fold's most
    common (grade, levels-served) profile, i.e. "just show typical schools"."""
    profile = df.iloc[train_idx][["school_grade", *LEVELS]].astype(str).agg("|".join, axis=1)
    typical = train_idx[(profile == profile.mode().iloc[0]).to_numpy()]
    picks = np.resize(typical, k)  # repeat if fewer than k typical schools exist
    return np.tile(picks, (n_queries, 1))


def cross_validated_scores(
    clean: pd.DataFrame,
    df: pd.DataFrame,
    features: list[str],
    log_features: list[str],
    metric: str,
    k: int,
    folds: int,
    seed: int,
) -> tuple[list[dict[str, float]], list[dict[str, float]], list[dict[str, float]]]:
    """(model, random, majority) proxy scores per fold; index fit on the training fold only."""
    x = clean[features].to_numpy(dtype=float)
    logs = [f for f in log_features if f in features]
    rng = np.random.default_rng(seed)
    model, rand, majority = [], [], []
    for train_idx, test_idx in KFold(n_splits=folds, shuffle=True, random_state=seed).split(x):
        prep, nn = fit_index(x[train_idx], features, logs, metric)
        _, nbrs = nn.kneighbors(prep.transform(log_transform(x[test_idx], features, logs)),
                                n_neighbors=k)  # fmt: skip
        model.append(proxy_scores(df, test_idx, train_idx[nbrs]))
        r = np.stack([rng.choice(train_idx, size=k, replace=False) for _ in test_idx])
        rand.append(proxy_scores(df, test_idx, r))
        majority.append(
            proxy_scores(df, test_idx, majority_recommendations(df, train_idx, len(test_idx), k))
        )
    return model, rand, majority


def train(cfg: dict[str, Any], out_dir: Path) -> TrainResult:
    seed, k = int(cfg["seed"]), int(cfg["k"])
    features: list[str] = cfg["features"]
    log_features: list[str] = cfg.get("log_features", [])
    metric = cfg["model"]["metric"]
    df = load_dataset(cfg["data"]["path"])
    sentinels: dict[str, float] = cfg.get("sentinels", {})
    clean = apply_sentinels(df, sentinels)
    x = clean[features].to_numpy(dtype=float)
    missing = {c: int(clean[c].isna().sum()) for c in sentinels}

    # Each proxy target is evaluated with an index that does NOT contain that target as a
    # feature; otherwise the metric is circular (an index built on school_grade trivially
    # returns same-grade schools). The circular numbers are kept, clearly labelled.
    ablations = {
        "grade_agreement": [f for f in features if f != "school_grade"],
        "level_jaccard": [f for f in features if f not in LEVELS],
        "city_agreement": features,  # city is never a feature
    }
    metrics: dict[str, float] = {"n_schools": len(df), "k": k}
    for key, feats in ablations.items():
        model, rand, majority = cross_validated_scores(clean, df, feats, log_features, metric, k,
                                                       cfg["cv_folds"], seed)  # fmt: skip
        metrics[f"{key}_at_k"] = float(np.mean([s_[key] for s_ in model]))
        metrics[f"{key}_at_k_std"] = float(np.std([s_[key] for s_ in model]))
        metrics[f"baseline_random_{key}_at_k"] = float(np.mean([s_[key] for s_ in rand]))
        metrics[f"baseline_majority_{key}_at_k"] = float(np.mean([s_[key] for s_ in majority]))
    circular, _, _ = cross_validated_scores(clean, df, features, log_features, metric, k,
                                            cfg["cv_folds"], seed)  # fmt: skip
    metrics["circular_grade_agreement_at_k"] = float(
        np.mean([s_["grade_agreement"] for s_ in circular])
    )
    metrics["circular_level_jaccard_at_k"] = float(
        np.mean([s_["level_jaccard"] for s_ in circular])
    )
    for key in ("grade_agreement", "level_jaccard"):
        metrics[f"{key}_lift_vs_majority"] = (
            metrics[f"{key}_at_k"] / metrics[f"baseline_majority_{key}_at_k"]
        )
    log.info("school knn: %s", {k_: round(v, 3) for k_, v in metrics.items()})

    # The served index must contain every school, so the final fit uses all rows;
    # the metrics above come from held-out folds.
    prep, nn = fit_index(x, features, log_features, metric)
    catalog = {
        "names": df["School_name"].tolist(),
        "city": df["city"].tolist(),
        "zipcode": df["zipcode"].astype(int).tolist(),
        "school_grade": df["school_grade"].astype(int).tolist(),
        "total_students": df["total_students"].astype(int).tolist(),
        "levels": [
            [lvl for lvl, col in LEVEL_COLUMNS.items() if row[col] == 1]
            for _, row in df[LEVELS].iterrows()
        ],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact = out_dir / "model.skops"
    sio.dump(
        {
            "prep": prep,
            "nn": nn,
            "x": x,
            "feature_names": features,
            "log_features": log_features,
            "catalog": catalog,
        },
        artifact,
    )
    spec = {
        "schools": sorted(catalog["names"]),
        "cities": sorted(set(catalog["city"])),
        "levels": list(LEVEL_COLUMNS),
        "grades": {"5": "A", "4": "B", "3": "C", "2": "D", "1": "F"},
    }
    params = {"seed": seed, "k": k, "metric": metric, "features": features,
              "log_features": log_features, "cv_folds": cfg["cv_folds"],
              "sentinels": sentinels,
              "estimator": "SimpleImputer+StandardScaler+NearestNeighbors"}  # fmt: skip
    extra = {
        "feature_spec": spec,
        "reference_profile": reference_profile(clean, features, ["city"]),
        "data_stats": {"rows": len(df), "placeholder_values_set_missing": missing},
        "artifact_format": "skops",
        "evaluation_note": (
            "Proxy metrics on held-out folds: share of the k recommended schools with the same "
            "state grade, the same city, and Jaccard overlap of grade levels served. Each is "
            "computed with an index that excludes that attribute from its features (so it is "
            "not circular), against random and 'always recommend typical schools' baselines. "
            "There is no user-feedback ground truth."
        ),
    }
    return TrainResult(artifact_path=artifact, params=params, metrics=metrics, extra=extra)
