import pandas as pd
import pandera.errors
import pytest

from modelhub.training.pipelines import car_price, school_knn
from modelhub.training.validation import automobile_raw_schema


def test_real_automobile_data_passes_and_drops_missing_targets() -> None:
    df, stats = car_price.load_dataset("data/automobile_raw.csv", ["?"])
    assert stats == {"rows_raw": 205, "rows_missing_target_dropped": 4, "rows_used": 201}
    assert df["price"].notna().all()
    assert set(df["num-of-cylinders"].unique()) <= {2, 3, 4, 5, 6, 8, 12}


def test_schema_rejects_out_of_contract_rows() -> None:
    raw = pd.read_csv("data/automobile_raw.csv", na_values=["?"]).head(3)
    raw.loc[0, "fuel-type"] = "electric"
    raw.loc[1, "price"] = -5
    with pytest.raises((pandera.errors.SchemaError, pandera.errors.SchemaErrors)):
        automobile_raw_schema.validate(raw)


def test_schema_rejects_unexpected_columns() -> None:
    raw = pd.read_csv("data/automobile_raw.csv", na_values=["?"]).head(3)
    raw["leaky_column"] = 1
    with pytest.raises((pandera.errors.SchemaError, pandera.errors.SchemaErrors)):
        automobile_raw_schema.validate(raw)


def test_school_data_loads_with_unique_names() -> None:
    df = school_knn.load_dataset("data/phoenix_schools.csv")
    assert len(df) == 220
    assert df["School_name"].is_unique


def test_sentinels_become_missing() -> None:
    df = school_knn.load_dataset("data/phoenix_schools.csv")
    clean = school_knn.apply_sentinels(df, {"total_per_pupil_expenditure": 10028.44})
    assert clean["total_per_pupil_expenditure"].isna().sum() == 83
