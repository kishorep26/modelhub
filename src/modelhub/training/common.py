"""Shared training utilities: config loading, lineage (data hash, git SHA), profiling."""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml


@dataclass
class TrainResult:
    """What a pipeline hands back to the runner for gating + registration."""

    artifact_path: Path
    params: dict[str, Any]
    metrics: dict[str, float]
    extra: dict[str, Any] = field(default_factory=dict)


def load_config(path: str | Path) -> dict[str, Any]:
    with Path(path).open() as f:
        cfg: dict[str, Any] = yaml.safe_load(f)
    return cfg


def sha256_bytes_of(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git_sha() -> str:
    env = os.environ.get("GIT_SHA") or os.environ.get("GITHUB_SHA")
    if env:
        return env[:40]
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return (sha[:32] + "-dirty") if dirty else sha
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def reference_profile(
    df: pd.DataFrame, numeric: list[str], categorical: list[str], bins: int = 10
) -> dict[str, Any]:
    """Training-time distribution snapshot used later by the drift job (PSI)."""
    profile: dict[str, Any] = {"numeric": {}, "categorical": {}, "n": len(df)}
    for col in numeric:
        values = df[col].dropna().to_numpy(dtype=float)
        edges = np.unique(np.quantile(values, np.linspace(0, 1, bins + 1)))
        counts, _ = np.histogram(values, bins=edges)
        profile["numeric"][col] = {
            "edges": edges.tolist(),
            "proportions": (counts / counts.sum()).tolist(),
            "mean": float(values.mean()),
            "std": float(values.std()),
            "n": len(values),
        }
    for col in categorical:
        freq = df[col].astype(str).value_counts(normalize=True)
        profile["categorical"][col] = {str(k): float(v) for k, v in freq.items()}
    return profile
