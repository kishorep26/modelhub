"""Car-price training pipeline (RandomForest on the UCI Automobile data)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import skops.io as sio
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import RidgeCV
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import GroupKFold, GroupShuffleSplit, cross_validate
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from modelhub.tenants import car_price as T
from modelhub.training.common import TrainResult, reference_profile
from modelhub.training.validation import automobile_raw_schema

log = logging.getLogger(__name__)


def load_dataset(path: str | Path, na_values: list[str]) -> tuple[pd.DataFrame, dict[str, int]]:
    raw = pd.read_csv(path, na_values=na_values)
    df = automobile_raw_schema.validate(raw)
    stats = {"rows_raw": len(df), "rows_missing_target_dropped": int(df[T.TARGET].isna().sum())}
    # Rows without a price are unusable for supervised training. (The original project
    # mean-imputed the *target*, which fabricates labels and inflates test scores.)
    df = df.dropna(subset=[T.TARGET]).reset_index(drop=True)
    for col in ("num-of-doors", "num-of-cylinders"):
        df[col] = df[col].map(T.WORD_TO_NUM).astype(float)
    stats["rows_used"] = len(df)
    return df, stats


def duplicate_groups(x: pd.DataFrame) -> np.ndarray:
    """Rows with identical features share a group so they never straddle train/test."""
    return pd.util.hash_pandas_object(x, index=False).to_numpy()


def make_preprocessor(scale: bool) -> ColumnTransformer:
    num_steps: list[tuple[str, Any]] = [("impute", SimpleImputer(strategy="median"))]
    if scale:
        num_steps.append(("scale", StandardScaler()))
    return ColumnTransformer(
        [
            # Integer column indices: the model is trained (and served) on the numpy matrix
            # from T.encode_records, so the serving bundle doesn't need pandas.
            ("num", Pipeline(num_steps), T.NUM_IDX),
            (
                "cat",
                OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                T.CAT_IDX,
            ),
        ],
        verbose_feature_names_out=False,
    )


def make_models(cfg: dict[str, Any], seed: int) -> dict[str, Pipeline]:
    p = cfg["model"]
    rf = RandomForestRegressor(
        n_estimators=p["n_estimators"],
        max_depth=p["max_depth"],
        min_samples_leaf=p["min_samples_leaf"],
        max_features=p["max_features"],
        random_state=seed,
        n_jobs=1,  # deterministic and friendly to small CI runners
    )
    return {
        "random_forest": Pipeline([("pre", make_preprocessor(scale=False)), ("model", rf)]),
        "ridge": Pipeline(
            [
                ("pre", make_preprocessor(scale=True)),
                ("model", RidgeCV(alphas=np.logspace(-2, 3, 20))),
            ]
        ),
        "dummy_median": Pipeline(
            [("pre", make_preprocessor(scale=False)), ("model", DummyRegressor(strategy="median"))]
        ),
    }


def train(cfg: dict[str, Any], out_dir: Path) -> TrainResult:
    seed = int(cfg["seed"])
    df, data_stats = load_dataset(cfg["data"]["path"], cfg["data"].get("na_values", ["?"]))
    x, y = df[T.FEATURES], df[T.TARGET].to_numpy()
    groups = duplicate_groups(x)

    splitter = GroupShuffleSplit(n_splits=1, test_size=cfg["split"]["test_size"], random_state=seed)
    train_idx, test_idx = next(splitter.split(x, y, groups))
    x_tr, x_te, y_tr, y_te = x.iloc[train_idx], x.iloc[test_idx], y[train_idx], y[test_idx]
    # Model inputs: the same float matrix the serving flavor builds (no pandas at serving).
    xm = T.encode_records([{str(k): v for k, v in r.items()} for r in x.to_dict("records")])
    xm_tr, xm_te = xm[train_idx], xm[test_idx]

    models = make_models(cfg, seed)
    cv = GroupKFold(n_splits=cfg["cv_folds"], shuffle=True, random_state=seed)
    metrics: dict[str, float] = {"n_train": len(x_tr), "n_test": len(x_te)}
    for name, model in models.items():
        res = cross_validate(
            model, xm_tr, y_tr, groups=groups[train_idx], cv=cv,
            scoring={"r2": "r2", "mae": "neg_mean_absolute_error"},
        )  # fmt: skip
        model.fit(xm_tr, y_tr)
        pred = model.predict(xm_te)
        prefix = "" if name == "random_forest" else f"baseline_{name}_"
        metrics[f"{prefix}cv_r2_mean"] = float(res["test_r2"].mean())
        metrics[f"{prefix}cv_r2_std"] = float(res["test_r2"].std())
        metrics[f"{prefix}cv_mae_mean"] = float(-res["test_mae"].mean())
        metrics[f"{prefix}test_r2"] = float(r2_score(y_te, pred))
        metrics[f"{prefix}test_mae"] = float(mean_absolute_error(y_te, pred))
        metrics[f"{prefix}test_rmse"] = float(root_mean_squared_error(y_te, pred))
        log.info("%-14s cv_r2=%.3f test_r2=%.3f test_mae=%.0f", name,
                 metrics[f"{prefix}cv_r2_mean"], metrics[f"{prefix}test_r2"],
                 metrics[f"{prefix}test_mae"])  # fmt: skip

    # Pessimistic bound: hold out whole manufacturers. The default split only keeps *exact*
    # duplicate rows together; most test cars still have a near-twin (same make, engine,
    # wheelbase) in training, so the headline numbers describe "price a variant of a model
    # line we've seen", not "price a brand we've never seen". This estimate is very
    # sensitive to which makes share a fold, so it is repeated over 5 fold assignments
    # (full dataset, fresh models) and reported as pooled out-of-fold R²/MAE + worst fold.
    for name in ("random_forest", "ridge"):
        pooled_r2, maes, worst = [], [], np.inf
        for rep in range(5):
            folds = GroupKFold(n_splits=cfg["cv_folds"], shuffle=True, random_state=rep)
            oof = np.empty_like(y, dtype=float)
            for tr_i, te_i in folds.split(x, y, df["make"].to_numpy()):
                m = clone(models[name]).fit(xm[tr_i], y[tr_i])
                oof[te_i] = m.predict(xm[te_i])
                worst = min(worst, float(r2_score(y[te_i], oof[te_i])))
            pooled_r2.append(float(r2_score(y, oof)))
            maes.append(float(mean_absolute_error(y, oof)))
        prefix = "" if name == "random_forest" else f"baseline_{name}_"
        metrics[f"{prefix}cv_by_make_r2_pooled"] = float(np.mean(pooled_r2))
        metrics[f"{prefix}cv_by_make_r2_pooled_min"] = float(np.min(pooled_r2))
        metrics[f"{prefix}cv_by_make_r2_worst_fold"] = worst
        metrics[f"{prefix}cv_by_make_mae"] = float(np.mean(maes))
    log.info("held-out-make CV (5 repeats): forest pooled r2=%.3f (min %.3f, worst fold %.2f, "
             "mae %.0f); ridge pooled r2=%.3f",
             metrics["cv_by_make_r2_pooled"], metrics["cv_by_make_r2_pooled_min"],
             metrics["cv_by_make_r2_worst_fold"], metrics["cv_by_make_mae"],
             metrics["baseline_ridge_cv_by_make_r2_pooled"])  # fmt: skip

    metrics["test_mae_vs_dummy_ratio"] = (
        metrics["test_mae"] / metrics["baseline_dummy_median_test_mae"]
    )
    best = models["random_forest"]
    metrics["train_r2"] = float(r2_score(y_tr, best.predict(xm_tr)))

    perm = permutation_importance(
        best, xm_te, y_te, n_repeats=cfg["explain"]["permutation_repeats"],
        random_state=seed, scoring="neg_mean_absolute_error",
    )  # fmt: skip
    ranked = sorted(
        zip(T.FEATURES, perm.importances_mean, perm.importances_std, strict=True),
        key=lambda t: -float(t[1]),
    )
    importances = [
        {"feature": T.api_name(c), "importance": float(m), "std": float(sd)} for c, m, sd in ranked
    ]

    out_dir.mkdir(parents=True, exist_ok=True)
    artifact = out_dir / "model.skops"
    sio.dump({"pipeline": best}, artifact)

    num_cols, cat_cols = list(T.NUMERIC), list(T.CATEGORICAL)
    spec = {
        "numeric": {
            T.api_name(c): {
                "min": float(x_tr[c].min()),
                "max": float(x_tr[c].max()),
                "median": float(x_tr[c].median()),
            }
            for c in num_cols
        },
        "categorical": {
            T.api_name(c): {
                # training split only: the serving layer rejects anything else (422)
                "choices": sorted(x_tr[c].unique().tolist()),
                "mode": str(x_tr[c].mode()[0]),
            }
            for c in cat_cols
        },
        "target": {"name": "price", "unit": "USD", "min": float(y.min()), "max": float(y.max())},
    }
    profile = reference_profile(
        x_tr.rename(columns=T.api_name),
        [T.api_name(c) for c in num_cols],
        [T.api_name(c) for c in cat_cols],
    )
    profile["prediction"] = reference_profile(
        pd.DataFrame({"prediction": best.predict(xm_tr)}), ["prediction"], []
    )["numeric"]["prediction"]

    params = {"seed": seed, "estimator": "RandomForestRegressor", **cfg["model"],
              "split": cfg["split"], "cv_folds": cfg["cv_folds"]}  # fmt: skip
    extra = {
        "data_stats": data_stats,
        "feature_spec": spec,
        "permutation_importance": importances,
        "reference_profile": profile,
        "artifact_format": "skops",
    }
    return TrainResult(artifact_path=artifact, params=params, metrics=metrics, extra=extra)
