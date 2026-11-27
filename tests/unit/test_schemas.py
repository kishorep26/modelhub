import pytest
from pydantic import ValidationError

from modelhub.tenants.car_price import CarFeatures, to_frame
from modelhub.tenants.schools import SchoolQuery

CAR = {"make": "toyota", "wheel_base": 95.7, "length": 166.3, "width": 64.4, "height": 53.0,
       "curb_weight": 2081, "engine_size": 98, "city_mpg": 30, "highway_mpg": 37}  # fmt: skip


def test_car_defaults_and_frame_columns() -> None:
    frame = to_frame([CarFeatures.model_validate(CAR)])
    assert frame.loc[0, "fuel-type"] == "gas"
    assert frame["horsepower"].isna().all()  # optional -> imputed by the pipeline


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
