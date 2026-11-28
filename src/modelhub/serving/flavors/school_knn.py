from __future__ import annotations

from typing import Any

import numpy as np
from pydantic import BaseModel

from modelhub.serving.flavors.base import check_compatibility, safe_loads
from modelhub.tenants.schools import (
    LEVEL_COLUMNS,
    SchoolMatch,
    SchoolQuery,
    SchoolRecommendations,
    SimilarFeature,
    log_transform,
)


class UnknownSchool(ValueError):
    pass


class LoadedSchoolKnn:
    input_model: type[BaseModel] = SchoolQuery
    output_model: type[BaseModel] = SchoolRecommendations

    def __init__(self, bundle: dict[str, Any]) -> None:
        self.prep = bundle["prep"]
        self.nn = bundle["nn"]
        self.x = np.asarray(bundle["x"], dtype=float)
        self.features: list[str] = list(bundle["feature_names"])
        self.log_features: list[str] = list(bundle["log_features"])
        self.catalog: dict[str, list[Any]] = bundle["catalog"]
        self.z = self.prep.transform(log_transform(self.x, self.features, self.log_features))
        self.index = {n.lower(): i for i, n in enumerate(self.catalog["names"])}
        self.n = len(self.catalog["names"])

    def _eligible(self, q: SchoolQuery) -> np.ndarray:
        mask = np.ones(self.n, dtype=bool)
        f = q.filters
        if f.city:
            mask &= np.array([c.lower() == f.city.lower() for c in self.catalog["city"]])
        if f.min_grade:
            mask &= np.array(self.catalog["school_grade"]) >= f.min_grade
        for level in f.levels:
            mask &= np.array([level in lv for lv in self.catalog["levels"]])
        return mask

    def _one(self, q: SchoolQuery, explain: bool) -> SchoolRecommendations:
        i = self.index.get(q.school_name.strip().lower())
        if i is None:
            raise UnknownSchool(f"unknown school: {q.school_name!r}")
        mask = self._eligible(q)
        mask[i] = False  # never recommend the query school to itself
        # Exact search over all 220 schools, then filter: cheap at this size and avoids
        # "not enough neighbours survived the filter" edge cases of filtering after top-k.
        dist, idx = self.nn.kneighbors(self.z[[i]], n_neighbors=self.n)
        matches: list[SchoolMatch] = []
        for d, j in zip(dist[0], idx[0], strict=True):
            if not mask[j]:
                continue
            most_similar = None
            if explain:
                gaps = np.abs(self.z[i] - self.z[j])
                # Skip uninformative ties (both zero) and the grade-level flags, which are
                # better expressed as filters; rank the rest by standardised closeness.
                trivial = (self.x[i] == 0) & (self.x[j] == 0)
                trivial |= np.isnan(self.x[i]) | np.isnan(self.x[j])  # unknown in source data
                trivial |= np.array([f.endswith("_school") for f in self.features])
                gaps = np.where(trivial, np.inf, gaps)
                most_similar = [
                    SimilarFeature(
                        feature=self.features[f],
                        query_value=float(self.x[i, f]),
                        match_value=float(self.x[j, f]),
                    )
                    for f in np.argsort(gaps)[:5]
                    if np.isfinite(gaps[f])
                ]
            matches.append(
                SchoolMatch(
                    school_name=self.catalog["names"][j],
                    city=self.catalog["city"][j],
                    zipcode=int(self.catalog["zipcode"][j]),
                    school_grade=int(self.catalog["school_grade"][j]),
                    levels=list(self.catalog["levels"][j]),
                    total_students=int(self.catalog["total_students"][j]),
                    distance=round(float(d), 4),
                    similarity=round(1.0 / (1.0 + float(d)), 4),
                    most_similar_on=most_similar,
                )
            )
            if len(matches) == q.k:
                break
        return SchoolRecommendations(
            query_school=self.catalog["names"][i],
            matches=matches,
            candidates_after_filters=int(mask.sum()),
        )

    def check(self, items: list[Any]) -> list[dict[str, Any]]:
        """Unknown school names are a client error (422), not a server/model error."""
        return [
            {
                "item": i,
                "loc": ["school_name"],
                "msg": f"unknown school: {q.school_name!r}",
                "type": "unknown_school",
            }
            for i, q in enumerate(items)
            if q.school_name.strip().lower() not in self.index
        ]

    def predict(self, items: list[Any], explain: bool) -> list[BaseModel]:
        return [self._one(q, explain) for q in items]

    def numeric_outputs(self, outputs: list[BaseModel]) -> list[float]:
        # Distance to the top match: a rising trend means queries land in sparse regions.
        return [
            o.matches[0].distance
            for o in outputs
            if isinstance(o, SchoolRecommendations) and o.matches
        ]

    def drift_inputs(self, items: list[Any]) -> list[dict[str, Any]]:
        rows = []
        for q in items:
            i = self.index.get(q.school_name.strip().lower())
            if i is not None:
                rows.append(
                    {f: float(self.x[i, k]) for k, f in enumerate(self.features)
                     if not np.isnan(self.x[i, k])}
                )  # fmt: skip
        return rows


class SchoolKnnFlavor:
    input_model: type[BaseModel] = SchoolQuery
    output_model: type[BaseModel] = SchoolRecommendations

    def load(self, data: bytes, metadata: dict[str, Any]) -> LoadedSchoolKnn:
        check_compatibility("school_knn", metadata)
        return LoadedSchoolKnn(safe_loads(data, "school-recommender artifact"))


__all__ = ["LEVEL_COLUMNS", "SchoolKnnFlavor", "UnknownSchool"]
