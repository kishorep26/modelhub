"""Data contracts for the raw training data (pandera).

Training fails fast if the CSV drifts from what the pipeline was written against.
"""

from __future__ import annotations

import pandera.pandas as pa

NUM_WORDS = ["two", "three", "four", "five", "six", "eight", "twelve"]

automobile_raw_schema = pa.DataFrameSchema(
    {
        "symboling": pa.Column(int, pa.Check.in_range(-3, 3)),
        "normalized-losses": pa.Column(float, pa.Check.in_range(0, 400), nullable=True),
        "make": pa.Column(str),
        "fuel-type": pa.Column(str, pa.Check.isin(["gas", "diesel"])),
        "aspiration": pa.Column(str, pa.Check.isin(["std", "turbo"])),
        "num-of-doors": pa.Column(str, pa.Check.isin(["two", "four"]), nullable=True),
        "body-style": pa.Column(
            str, pa.Check.isin(["convertible", "hardtop", "hatchback", "sedan", "wagon"])
        ),
        "drive-wheels": pa.Column(str, pa.Check.isin(["4wd", "fwd", "rwd"])),
        "engine-location": pa.Column(str, pa.Check.isin(["front", "rear"])),
        "wheel-base": pa.Column(float, pa.Check.in_range(60, 150)),
        "length": pa.Column(float, pa.Check.in_range(100, 250)),
        "width": pa.Column(float, pa.Check.in_range(50, 90)),
        "height": pa.Column(float, pa.Check.in_range(40, 70)),
        "curb-weight": pa.Column(int, pa.Check.in_range(1000, 5000)),
        "engine-type": pa.Column(str),
        "num-of-cylinders": pa.Column(str, pa.Check.isin(NUM_WORDS)),
        "engine-size": pa.Column(int, pa.Check.in_range(50, 400)),
        "fuel-system": pa.Column(str),
        "bore": pa.Column(float, pa.Check.in_range(2, 5), nullable=True),
        "stroke": pa.Column(float, pa.Check.in_range(2, 5), nullable=True),
        "compression-ratio": pa.Column(float, pa.Check.in_range(5, 25)),
        "horsepower": pa.Column(float, pa.Check.in_range(30, 400), nullable=True),
        "peak-rpm": pa.Column(float, pa.Check.in_range(3000, 8000), nullable=True),
        "city-mpg": pa.Column(int, pa.Check.in_range(5, 70)),
        "highway-mpg": pa.Column(int, pa.Check.in_range(5, 70)),
        # Target may be missing in the raw file; those rows are dropped, never imputed.
        "price": pa.Column(float, pa.Check.gt(0), nullable=True),
    },
    strict=True,
    coerce=True,
)

_pct = pa.Check.in_range(0, 100)
schools_raw_schema = pa.DataFrameSchema(
    {
        "School_name": pa.Column(str, unique=True),
        "city": pa.Column(str),
        "zipcode": pa.Column(int, pa.Check.in_range(85000, 86599)),
        "elementary_school": pa.Column(int, pa.Check.isin([0, 1])),
        "intermediate_school": pa.Column(int, pa.Check.isin([0, 1])),
        "middle_school": pa.Column(int, pa.Check.isin([0, 1])),
        "high_school": pa.Column(int, pa.Check.isin([0, 1])),
        "school_grade": pa.Column(int, pa.Check.in_range(1, 5)),
        "title_i_status": pa.Column(int, pa.Check.isin([0, 1])),
        "total_students": pa.Column(int, pa.Check.gt(0)),
        "african_american_percent": pa.Column(float, _pct),
        "hispanic_percent": pa.Column(float, _pct),
        "native_american_percent": pa.Column(float, _pct),
        "white_percent": pa.Column(float, _pct),
        "multiple_race_percent": pa.Column(float, _pct),
        "asian_percent": pa.Column(float, _pct),
        "pacific_islander_percent": pa.Column(float, _pct),
        "proficiency_pts": pa.Column(float, pa.Check.ge(0)),
        "Grad_Rate_pts": pa.Column(float, pa.Check.ge(0)),
        "Dropout_rate": pa.Column(float, _pct),
        "CCRI_points": pa.Column(float, pa.Check.ge(0)),
        "promotion_rate": pa.Column(float, _pct),
        "No_of_students_adv_placement_course": pa.Column(float, pa.Check.ge(0)),
        "Students_with_Chronic_Absenteeism": pa.Column(float, pa.Check.ge(0)),
        "crime_rate": pa.Column(float, pa.Check.ge(0)),
        "total_students_bullied": pa.Column(float, pa.Check.ge(0)),
        "total_per_pupil_expenditure": pa.Column(float, pa.Check.gt(0)),
    },
    strict=False,  # the file has extra raw-count / expenditure-breakdown columns we ignore
    coerce=True,
)
