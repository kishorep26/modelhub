"""Per-model feature definitions + Pydantic request/response schemas.

Shared by the training pipelines and the serving flavors so the two can't drift apart.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import platform
from importlib.metadata import PackageNotFoundError, version

from pydantic import BaseModel


def _schemas() -> dict[str, tuple[type[BaseModel], type[BaseModel]]]:
    from modelhub.tenants.car_price import CarFeatures, CarPrediction
    from modelhub.tenants.schools import SchoolQuery, SchoolRecommendations

    return {
        "car_price_rf": (CarFeatures, CarPrediction),
        "school_knn": (SchoolQuery, SchoolRecommendations),
    }


def schema_fingerprint(flavor: str) -> str:
    """Hash of the request/response JSON Schemas a flavor serves.

    Recorded at registration and compared at load: an artifact trained against an older
    input contract is refused instead of being silently served under a new schema.
    """
    inp, out = _schemas()[flavor]
    doc = json.dumps(
        {"input": inp.model_json_schema(), "output": out.model_json_schema()}, sort_keys=True
    )
    return hashlib.sha256(doc.encode()).hexdigest()


def runtime_fingerprint() -> dict[str, str]:
    """Library versions an artifact was produced with (scikit-learn is checked at load).

    Packages that aren't installed are skipped: pandas exists where models are trained but
    not in the serving bundle on Vercel.
    """
    out = {"python": platform.python_version()}
    for pkg in ("scikit-learn", "numpy", "skops", "pandas"):
        with contextlib.suppress(PackageNotFoundError):
            out[pkg] = version(pkg)
    return out
