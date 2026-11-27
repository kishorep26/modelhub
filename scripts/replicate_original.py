"""Re-run the ORIGINAL car-price training recipe to quantify its evaluation problems.

Original (automobile-price-prediction/train_model.py): mean-imputes the target `price`
on the full dataset before splitting, fits LabelEncoders on all rows, single 80/20 split,
RandomForest(n_estimators=100, max_depth=10, random_state=42). This script reproduces
that recipe and then scores the *same* model only on test rows whose price was real.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import LabelEncoder

WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "twelve": 12}


def main() -> None:
    df = pd.read_csv("data/automobile_raw.csv", na_values="?")
    imputed_target = df["price"].isna().to_numpy()
    for col in ["normalized-losses", "bore", "stroke", "horsepower", "peak-rpm", "price"]:
        df[col] = df[col].fillna(df[col].mean())  # leakage: stats from all rows, incl. test
    df["num-of-doors"] = df["num-of-doors"].fillna(df["num-of-doors"].mode()[0])
    df["num-of-doors"] = df["num-of-doors"].map(WORDS)
    df["num-of-cylinders"] = df["num-of-cylinders"].map(WORDS)
    feats = ["symboling", "normalized-losses", "wheel-base", "length", "width", "height",
             "curb-weight", "engine-size", "bore", "stroke", "compression-ratio", "horsepower",
             "peak-rpm", "city-mpg", "highway-mpg", "num-of-doors", "num-of-cylinders"]  # fmt: skip
    for col in ["make", "fuel-type", "aspiration", "body-style", "drive-wheels",
                "engine-location", "engine-type", "fuel-system"]:  # fmt: skip
        df[col] = LabelEncoder().fit_transform(df[col])
        feats.append(col)
    x, y = df[feats], df["price"].to_numpy()
    idx = np.arange(len(df))
    x_tr, x_te, y_tr, y_te, _, i_te = train_test_split(x, y, idx, test_size=0.2, random_state=42)
    m = RandomForestRegressor(n_estimators=100, random_state=42, max_depth=10).fit(x_tr, y_tr)
    pred = m.predict(x_te)
    real = ~imputed_target[i_te]
    print(f"original recipe: train_r2={m.score(x_tr, y_tr):.4f} test_r2={r2_score(y_te, pred):.4f}")
    print(f"test rows with fabricated (mean-imputed) price: {int((~real).sum())} of {len(i_te)}")
    print(
        f"same model, real-price test rows only: r2={r2_score(y_te[real], pred[real]):.4f} "
        f"mae={mean_absolute_error(y_te[real], pred[real]):.0f}"
    )


if __name__ == "__main__":
    main()
