"""Metric gate: absolute floors/ceilings from the config + regression vs. reference metrics.

Used by CI: a change that makes a model worse than the committed reference (beyond a
tolerance) fails the build, just like a failing unit test.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

ABS_TOLERANCE = 0.02  # for "higher is better" metrics (R², agreement rates)
REL_TOLERANCE = 0.05  # for "lower is better" metrics (MAE, ratios)


def check(
    metrics: dict[str, float],
    gate_cfg: dict[str, Any],
    reference: dict[str, float] | None = None,
) -> list[str]:
    failures: list[str] = []
    for name, floor in gate_cfg.get("min", {}).items():
        value = metrics.get(name)
        if value is None:
            failures.append(f"{name}: missing")
        elif not math.isfinite(value):  # NaN compares False to everything and would pass
            failures.append(f"{name}={value}: not finite")
        elif value < floor:
            failures.append(f"{name}={value:.4f} below floor {floor}")
        elif reference and name in reference and value < reference[name] - ABS_TOLERANCE:
            failures.append(
                f"{name}={value:.4f} regressed vs reference {reference[name]:.4f} "
                f"(tolerance {ABS_TOLERANCE})"
            )
    for name, ceiling in gate_cfg.get("max", {}).items():
        value = metrics.get(name)
        if value is None:
            failures.append(f"{name}: missing")
        elif not math.isfinite(value):
            failures.append(f"{name}={value}: not finite")
        elif value > ceiling:
            failures.append(f"{name}={value:.4f} above ceiling {ceiling}")
        elif reference and name in reference and value > reference[name] * (1 + REL_TOLERANCE):
            failures.append(
                f"{name}={value:.4f} regressed vs reference {reference[name]:.4f} "
                f"(tolerance {REL_TOLERANCE:.0%})"
            )
    return failures


def load_reference(path: Path, model_name: str) -> dict[str, float] | None:
    if not path.exists():
        return None
    data: dict[str, dict[str, float]] = json.loads(path.read_text())
    return data.get(model_name)
