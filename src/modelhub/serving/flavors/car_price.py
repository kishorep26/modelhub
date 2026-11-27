from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sklearn.pipeline import Pipeline

from modelhub.explain import ForestExplainer, grouped_contributions, original_feature_groups
from modelhub.serving.flavors.base import safe_load
from modelhub.tenants.car_price import (
    CarFeatures,
    CarPrediction,
    FeatureContribution,
    api_name,
    to_frame,
)


class LoadedCarPrice:
    input_model: type[BaseModel] = CarFeatures
    output_model: type[BaseModel] = CarPrediction

    def __init__(self, pipeline: Pipeline) -> None:
        self.pipeline = pipeline
        self.pre = pipeline.named_steps["pre"]
        self.forest = pipeline.named_steps["model"]
        self.groups = original_feature_groups(self.pre)
        self.explainer = ForestExplainer(self.forest)

    def predict(self, items: list[Any], explain: bool) -> list[BaseModel]:
        frame = to_frame(items)
        preds = self.pipeline.predict(frame)
        if not explain:
            return [CarPrediction(predicted_price=round(float(p), 2)) for p in preds]
        base, contrib = self.explainer.contributions(self.pre.transform(frame))
        out: list[BaseModel] = []
        for p, b, row in zip(preds, base, grouped_contributions(contrib, self.groups), strict=True):
            ranked = sorted(row.items(), key=lambda kv: -abs(kv[1]))
            out.append(
                CarPrediction(
                    predicted_price=round(float(p), 2),
                    base_value=round(float(b), 2),
                    contributions=[
                        FeatureContribution(feature=api_name(f), contribution=round(v, 2))
                        for f, v in ranked
                    ],
                )
            )
        return out

    def numeric_outputs(self, outputs: list[BaseModel]) -> list[float]:
        return [o.predicted_price for o in outputs if isinstance(o, CarPrediction)]

    def drift_inputs(self, items: list[Any]) -> list[dict[str, Any]]:
        return [it.model_dump() for it in items]


class CarPriceFlavor:
    input_model: type[BaseModel] = CarFeatures
    output_model: type[BaseModel] = CarPrediction

    def load(self, path: Path, metadata: dict[str, Any]) -> LoadedCarPrice:
        bundle = safe_load(path)
        return LoadedCarPrice(bundle["pipeline"])
