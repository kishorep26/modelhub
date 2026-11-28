"""Car-price tenant: feature contract + API schemas."""

from __future__ import annotations

from typing import Any, Literal, get_args, get_type_hints

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

WORD_TO_NUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "twelve": 12}

# dataset column -> API field name
NUMERIC = {
    "symboling": "symboling",
    "normalized-losses": "normalized_losses",
    "num-of-doors": "num_of_doors",
    "wheel-base": "wheel_base",
    "length": "length",
    "width": "width",
    "height": "height",
    "curb-weight": "curb_weight",
    "num-of-cylinders": "num_of_cylinders",
    "engine-size": "engine_size",
    "bore": "bore",
    "stroke": "stroke",
    "compression-ratio": "compression_ratio",
    "horsepower": "horsepower",
    "peak-rpm": "peak_rpm",
    "city-mpg": "city_mpg",
    "highway-mpg": "highway_mpg",
}
CATEGORICAL = {
    "make": "make",
    "fuel-type": "fuel_type",
    "aspiration": "aspiration",
    "body-style": "body_style",
    "drive-wheels": "drive_wheels",
    "engine-location": "engine_location",
    "engine-type": "engine_type",
    "fuel-system": "fuel_system",
}
TARGET = "price"
FEATURES = list(NUMERIC) + list(CATEGORICAL)

Make = Literal[
    "alfa-romero", "audi", "bmw", "chevrolet", "dodge", "honda", "isuzu", "jaguar", "mazda",
    "mercedes-benz", "mercury", "mitsubishi", "nissan", "peugot", "plymouth", "porsche",
    "renault", "saab", "subaru", "toyota", "volkswagen", "volvo",
]  # fmt: skip


class CarFeatures(BaseModel):
    """One car. Optional numeric fields are imputed (training-set median) if omitted."""

    model_config = ConfigDict(extra="forbid")

    make: Make
    fuel_type: Literal["gas", "diesel"] = "gas"
    aspiration: Literal["std", "turbo"] = "std"
    body_style: Literal["convertible", "hardtop", "hatchback", "sedan", "wagon"] = "sedan"
    drive_wheels: Literal["4wd", "fwd", "rwd"] = "fwd"
    engine_location: Literal["front", "rear"] = "front"
    engine_type: Literal["dohc", "dohcv", "l", "ohc", "ohcf", "ohcv", "rotor"] = "ohc"
    fuel_system: Literal["1bbl", "2bbl", "4bbl", "idi", "mfi", "mpfi", "spdi", "spfi"] = "mpfi"

    symboling: int = Field(0, ge=-3, le=3, description="Insurance risk rating")
    normalized_losses: float | None = Field(None, ge=0, le=400)
    num_of_doors: Literal[2, 4] | None = None
    wheel_base: float = Field(..., ge=60, le=150, description="inches")
    length: float = Field(..., ge=100, le=250, description="inches")
    width: float = Field(..., ge=50, le=90, description="inches")
    height: float = Field(..., ge=40, le=70, description="inches")
    curb_weight: float = Field(..., ge=1000, le=5000, description="lbs")
    num_of_cylinders: Literal[2, 3, 4, 5, 6, 8, 12] = 4
    engine_size: float = Field(..., ge=50, le=400, description="cubic inches")
    bore: float | None = Field(None, ge=2, le=5)
    stroke: float | None = Field(None, ge=2, le=5)
    compression_ratio: float = Field(9.0, ge=5, le=25)
    horsepower: float | None = Field(None, ge=30, le=400)
    peak_rpm: float | None = Field(None, ge=3000, le=8000)
    city_mpg: float = Field(..., ge=5, le=70)
    highway_mpg: float = Field(..., ge=5, le=70)


class FeatureContribution(BaseModel):
    feature: str
    contribution: float


class CarPrediction(BaseModel):
    currency: Literal["USD"] = "USD"
    predicted_price: float = Field(..., description="Rounded to cents")
    # Saabas decomposition, returned unrounded: base_value + sum(contributions) equals the
    # model's unrounded prediction (to ~1e-6); predicted_price is that value rounded to cents.
    base_value: float | None = None
    contributions: list[FeatureContribution] | None = None


# --- model input encoding (numpy only: pandas is not installed in the serving bundle) ---
NUM_IDX = list(range(len(NUMERIC)))
CAT_IDX = list(range(len(NUMERIC), len(FEATURES)))


def _vocab() -> dict[str, list[str]]:
    """Fixed string -> integer code per categorical column, from the schema's Literals
    (sorted, so one-hot columns come out in the same order as encoding the strings)."""
    hints = get_type_hints(CarFeatures)
    return {col: sorted(get_args(hints[api])) for col, api in CATEGORICAL.items()}


VOCAB = _vocab()
_CODES = {col: {v: float(i) for i, v in enumerate(vals)} for col, vals in VOCAB.items()}


def encode_records(records: list[dict[str, Any]]) -> np.ndarray:
    """Dataset-column records -> float matrix in FEATURES order.

    Numeric columns stay numeric (None/NaN -> NaN, imputed by the pipeline); categorical
    columns become their code in VOCAB (unknown -> -1, which the one-hot step ignores).
    """
    out = np.full((len(records), len(FEATURES)), np.nan)
    for i, rec in enumerate(records):
        for j, col in enumerate(NUMERIC):
            value = rec.get(col)
            if value is not None:
                out[i, j] = float(value)
        for j, col in zip(CAT_IDX, CATEGORICAL, strict=True):
            out[i, j] = _CODES[col].get(str(rec.get(col)), -1.0)
    return out


def encode_items(items: list[CarFeatures]) -> np.ndarray:
    names = {**NUMERIC, **CATEGORICAL}
    return encode_records(
        [{col: it.model_dump()[api] for col, api in names.items()} for it in items]
    )


def api_name(column: str) -> str:
    return {**NUMERIC, **CATEGORICAL}.get(column, column)
