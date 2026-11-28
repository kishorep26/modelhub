"""Send realistic demo traffic (rows from the datasets) to a running API.

Usage: python scripts/load_demo_traffic.py [base_url] [api_key]
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

import pandas as pd

from modelhub.tenants import car_price as T
from modelhub.training.pipelines.car_price import load_dataset


def post(url: str, key: str, payload: object) -> tuple[int, float]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json", "x-api-key": key},
        method="POST",
    )
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
            return r.status, time.perf_counter() - start
    except urllib.error.HTTPError as e:
        with e:
            return e.code, time.perf_counter() - start


PACE_SECONDS = 0.55  # stay under the default 120 requests/minute rate limit


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    key = sys.argv[2] if len(sys.argv) > 2 else "dev-predict-key-change-me"
    cars, _ = load_dataset("data/automobile_raw.csv", ["?"])
    # The API rejects categories the production version never saw in training (422).
    with urllib.request.urlopen(f"{base}/models/car-price/versions/production", timeout=10) as r:
        spec = json.load(r)["feature_spec"]["categorical"]
    for col, api in T.CATEGORICAL.items():
        cars = cars[cars[col].isin(spec[api]["choices"])]
    items = []
    for _, row in cars.sample(60, random_state=0).iterrows():
        item = {T.api_name(c): row[c] for c in T.FEATURES if not pd.isna(row[c])}
        for k in ("num_of_doors", "num_of_cylinders", "symboling"):
            if k in item:
                item[k] = int(item[k])
        items.append(item)
    codes: dict[int, int] = {}
    latencies = []
    for item in items:
        code, dt = post(f"{base}/models/car-price/versions/production/predict", key, item)
        codes[code] = codes.get(code, 0) + 1
        latencies.append(dt)
        time.sleep(PACE_SECONDS)
    schools = pd.read_csv("data/phoenix_schools.csv")["School_name"].str.strip()
    for name in schools.sample(40, random_state=0):
        code, dt = post(
            f"{base}/models/school-recommender/versions/production/predict?explain=true",
            key,
            {"school_name": name, "k": 5},
        )
        codes[code] = codes.get(code, 0) + 1
        latencies.append(dt)
        time.sleep(PACE_SECONDS)
    latencies.sort()
    print(f"status codes: {codes}")
    print(
        f"client-side latency p50={latencies[len(latencies) // 2] * 1000:.1f}ms "
        f"p95={latencies[int(len(latencies) * 0.95)] * 1000:.1f}ms"
    )


if __name__ == "__main__":
    main()
