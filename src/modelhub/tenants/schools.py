"""School-recommender tenant: API schemas."""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

Level = Literal["elementary", "intermediate", "middle", "high"]
LEVEL_COLUMNS: dict[str, str] = {
    "elementary": "elementary_school",
    "intermediate": "intermediate_school",
    "middle": "middle_school",
    "high": "high_school",
}


class SchoolFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str | None = None
    levels: list[Level] = Field(default_factory=list, description="must serve ALL of these")
    min_grade: int | None = Field(None, ge=1, le=5, description="state letter grade, 5 = A")


class SchoolQuery(BaseModel):
    """Find schools similar to `school_name`, optionally restricted by hard filters."""

    model_config = ConfigDict(extra="forbid")

    school_name: str = Field(..., min_length=1, max_length=200)
    k: int = Field(5, ge=1, le=20)
    filters: SchoolFilters = Field(default_factory=SchoolFilters)


class SimilarFeature(BaseModel):
    feature: str
    query_value: float
    match_value: float


class SchoolMatch(BaseModel):
    school_name: str
    city: str
    zipcode: int
    school_grade: int
    levels: list[str]
    total_students: int
    distance: float
    similarity: float = Field(..., description="1 / (1 + distance), for display only")
    most_similar_on: list[SimilarFeature] | None = None


class SchoolRecommendations(BaseModel):
    query_school: str
    matches: list[SchoolMatch]
    candidates_after_filters: int


def log_transform(x: np.ndarray, feature_names: list[str], log_features: list[str]) -> np.ndarray:
    """log1p heavy-tailed columns so a few huge schools don't dominate euclidean distance."""
    out = x.astype(float).copy()
    for i, name in enumerate(feature_names):
        if name in log_features:
            out[:, i] = np.log1p(out[:, i])
    return out
