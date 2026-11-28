import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from modelhub.tenants import car_price as T
from modelhub.tenants.car_price import CarFeatures, encode_items
from modelhub.tenants.schools import SchoolQuery

CAR = {"make": "toyota", "wheel_base": 95.7, "length": 166.3, "width": 64.4, "height": 53.0,
       "curb_weight": 2081, "engine_size": 98, "city_mpg": 30, "highway_mpg": 37}  # fmt: skip


def test_car_defaults_and_frame_columns() -> None:
    row = encode_items([CarFeatures.model_validate(CAR)])[0]
    fuel = T.FEATURES.index("fuel-type")
    assert row[fuel] == T.VOCAB["fuel-type"].index("gas")
    assert np.isnan(row[T.FEATURES.index("horsepower")])  # optional -> imputed by the pipeline


def test_serving_encoding_matches_training_encoding() -> None:
    """Training encodes DataFrame records, serving encodes validated items; same matrix."""
    from modelhub.training.pipelines.car_price import load_dataset

    df, _ = load_dataset("data/automobile_raw.csv", ["?"])
    records = [
        {str(k): v for k, v in r.items()} for r in df[T.FEATURES].head(40).to_dict("records")
    ]
    ints = ("num-of-doors", "num-of-cylinders", "symboling")
    items = [
        CarFeatures.model_validate(
            {
                T.api_name(c): None if pd.isna(v) else (int(v) if c in ints else v)
                for c, v in r.items()
            }
        )
        for r in records
    ]
    np.testing.assert_array_equal(T.encode_records(records), encode_items(items))


@pytest.mark.parametrize(
    "patch", [{"make": "tesla"}, {"width": 500}, {"unknown_field": 1}, {"num_of_doors": 3}]
)
def test_car_rejects_bad_input(patch: dict) -> None:
    with pytest.raises(ValidationError):
        CarFeatures.model_validate({**CAR, **patch})


def test_school_query_bounds() -> None:
    with pytest.raises(ValidationError):
        SchoolQuery.model_validate({"school_name": "x", "k": 50})
    with pytest.raises(ValidationError):
        SchoolQuery.model_validate({"school_name": "x", "filters": {"levels": ["college"]}})
