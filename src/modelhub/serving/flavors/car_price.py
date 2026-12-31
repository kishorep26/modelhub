from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from modelhub.serving.flavors.base import check_compatibility, safe_loads
from modelhub.tenants.car_price import (
    FEATURES,
    CarFeatures,
    CarPrediction,
    FeatureContribution,
    api_name,
    encode_items,
)

if TYPE_CHECKING:
    from sklearn.pipeline import Pipeline


class LoadedCarPrice:
    input_model: type[BaseModel] = CarFeatures
    output_model: type[BaseModel] = CarPrediction

    def __init__(self, pipeline: Pipeline, metadata: dict[str, Any]) -> None:
        # scikit-learn (through modelhub.explain) is imported when a model is loaded, not
        # when the app starts: see safe_loads.
        from modelhub.explain import ForestExplainer, grouped_contributions, original_feature_groups

        self.pipeline = pipeline
        # Categories seen in this version's *training split*. The schema's Literal lists
        # every value in the dataset, but e.g. a make that only appears in test rows (or
        # an engine type with no rows) would be one-hot encoded as all zeros: accepted,
        # yet unknown to the model. Those are rejected per version instead.
        spec = metadata.get("feature_spec", {}).get("categorical", {})
        self.allowed = {k: set(v["choices"]) for k, v in spec.items()}
        self.pre = pipeline.named_steps["pre"]
        self.forest = pipeline.named_steps["model"]
        self.groups = original_feature_groups(self.pre, FEATURES)
        self.explainer = ForestExplainer(self.forest)
        self._grouped_contributions = grouped_contributions

    def check(self, items: list[Any]) -> list[dict[str, Any]]:
        errors = []
        for i, it in enumerate(items):
            for field, allowed in self.allowed.items():
                value = getattr(it, field, None)
                if value is not None and value not in allowed:
                    errors.append(
                        {
                            "item": i,
                            "loc": [field],
                            "msg": f"{value!r} was not seen in this model version's training "
                            f"data; one of {sorted(allowed)}",
                            "type": "unseen_category",
                        }
                    )
        return errors

    def predict(self, items: list[Any], explain: bool) -> list[BaseModel]:
        frame = encode_items(items)
        preds = self.pipeline.predict(frame)
        if not explain:
            return [CarPrediction(predicted_price=round(float(p), 2)) for p in preds]
        base, contrib = self.explainer.contributions(self.pre.transform(frame))
        out: list[BaseModel] = []
        rows = self._grouped_contributions(contrib, self.groups)
        for p, b, row in zip(preds, base, rows, strict=True):
            ranked = sorted(row.items(), key=lambda kv: -abs(kv[1]))
            out.append(
                CarPrediction(
                    predicted_price=round(float(p), 2),
                    base_value=float(b),
                    contributions=[
                        FeatureContribution(feature=api_name(f), contribution=float(v))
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

    def load(self, data: bytes, metadata: dict[str, Any]) -> LoadedCarPrice:
        check_compatibility("car_price_rf", metadata)
        return LoadedCarPrice(safe_loads(data, "car-price artifact")["pipeline"], metadata)
