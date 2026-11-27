from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from modelhub.db import PredictionLog
from modelhub.monitoring.drift import run_drift_check
from modelhub.serving.app import create_app
from tests.conftest import ADMIN_KEY, PREDICT_KEY, make_settings

P = {"X-API-Key": PREDICT_KEY}
A = {"X-API-Key": ADMIN_KEY}
CAR = {"make": "bmw", "body_style": "sedan", "drive_wheels": "rwd", "wheel_base": 103.5,
       "length": 189.0, "width": 66.9, "height": 55.7, "curb_weight": 3230,
       "num_of_cylinders": 6, "engine_size": 209, "horsepower": 182, "city_mpg": 16,
       "highway_mpg": 22}  # fmt: skip
SCHOOL = "Accelerated Learning Center"


def test_probes(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert set(ready.json()["models_loaded"]) == {"car-price:v1", "school-recommender:v1"}


def test_catalog_and_version_metadata(client: TestClient) -> None:
    models = {m["name"]: m for m in client.get("/models").json()}
    assert models["car-price"]["aliases"] == {"production": 1}
    v = client.get("/models/car-price/versions/production").json()
    assert v["version"] == 1 and len(v["data_sha256"]) == 64 and v["git_sha"]
    assert "feature_spec" in v and v["permutation_importance"]
    schema = client.get("/models/school-recommender/schema").json()
    assert "school_name" in schema["input"]["properties"]


def test_predict_requires_api_key(client: TestClient) -> None:
    r = client.post("/models/car-price/versions/1/predict", json=CAR)
    assert r.status_code == 401


def test_car_prediction_with_explanation_is_additive(client: TestClient) -> None:
    r = client.post("/models/car-price/versions/production/predict?explain=true", json=CAR,
                    headers=P)  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    pred = body["prediction"]
    assert body["version"] == 1 and r.headers["x-request-id"] == body["request_id"]
    total = pred["base_value"] + sum(c["contribution"] for c in pred["contributions"])
    assert total == pytest.approx(pred["predicted_price"], abs=1.0)  # rounding only
    assert 5_000 < pred["predicted_price"] < 46_000


def test_validation_errors_are_422_with_item_locations(client: TestClient) -> None:
    r = client.post("/models/car-price/versions/1/predict", json={**CAR, "make": "tesla"},
                    headers=P)  # fmt: skip
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["make"]


def test_unknown_model_or_version_is_404(client: TestClient) -> None:
    assert client.post("/models/nope/versions/1/predict", json={}, headers=P).status_code == 404
    r = client.post("/models/car-price/versions/staging/predict", json=CAR, headers=P)
    assert r.status_code == 404


def test_batch_prediction(client: TestClient) -> None:
    items = [CAR, {**CAR, "make": "toyota", "engine_size": 98, "horsepower": 70}]
    r = client.post("/models/car-price/versions/1/predict/batch", json={"items": items}, headers=P)
    preds = r.json()["predictions"]
    assert len(preds) == 2 and preds[1]["predicted_price"] < preds[0]["predicted_price"]


def test_school_recommendations_respect_filters(client: TestClient) -> None:
    q = {"school_name": SCHOOL, "k": 4, "filters": {"levels": ["high"], "min_grade": 4}}
    r = client.post("/models/school-recommender/versions/production/predict?explain=true",
                    json=q, headers=P)  # fmt: skip
    rec = r.json()["prediction"]
    assert len(rec["matches"]) == 4
    assert all("high" in m["levels"] and m["school_grade"] >= 4 for m in rec["matches"])
    assert SCHOOL not in [m["school_name"] for m in rec["matches"]]
    distances = [m["distance"] for m in rec["matches"]]
    assert distances == sorted(distances)
    assert rec["matches"][0]["most_similar_on"]


def test_unknown_school_is_404(client: TestClient) -> None:
    r = client.post("/models/school-recommender/versions/1/predict", json={"school_name": "Nope"},
                    headers=P)  # fmt: skip
    assert r.status_code == 404


def test_promote_rollback_requires_admin_and_switches_traffic(
    client: TestClient, platform: dict[str, Any]
) -> None:
    from modelhub.training.runner import run
    from tests.conftest import FAST, ROOT

    v2 = run(ROOT / "configs/car_price.yaml", out_root=platform["tmp"],
             registry=platform["registry"], alias="staging",
             overrides={**FAST, "model": {"n_estimators": 40}})["version"]  # fmt: skip
    assert v2 == 2
    url = "/models/car-price/aliases/production"
    assert client.post(url, json={"version": 2}, headers=P).status_code == 403
    assert client.post(url, json={"version": 99}, headers=A).status_code == 404
    assert client.post(url, json={"version": 2}, headers=A).status_code == 200
    r = client.post("/models/car-price/versions/production/predict", json=CAR, headers=P)
    assert r.json()["version"] == 2
    rb = client.post(f"{url}/rollback", headers=A)
    assert rb.json()["version"] == 1
    r = client.post("/models/car-price/versions/production/predict", json=CAR, headers=P)
    assert r.json()["version"] == 1
    history = client.get("/models/car-price/aliases/history").json()
    assert [h["action"] for h in history[:2]] == ["rollback", "promote"]
    assert history[0]["actor"] == "ops"


def test_predictions_are_logged_and_summarised(client: TestClient, platform: dict) -> None:
    client.post("/models/car-price/versions/1/predict", json=CAR, headers=P)
    with platform["db"].session() as s:
        logs = s.scalars(select(PredictionLog).where(PredictionLog.model_name == "car-price")).all()
    assert logs and all(log.api_key_name == "web" for log in logs)
    assert logs[0].features and "engine_size" in logs[0].features[0]
    summary = client.get("/monitoring/summary").json()["models"]
    assert summary["car-price"]["requests"] >= 1
    assert summary["school-recommender"]["errors"] >= 1  # the unknown-school 404 above


def test_metrics_endpoint_exposes_prediction_counters(client: TestClient) -> None:
    text = client.get("/metrics").text
    assert 'modelhub_predictions_total{model="car-price"' in text
    assert "modelhub_http_request_duration_seconds_bucket" in text


def test_drift_job_flags_shifted_traffic(client: TestClient, platform: dict) -> None:
    # 40 identical, very powerful cars: engine_size/horsepower are far outside training mass.
    items = [{**CAR, "engine_size": 320, "horsepower": 280}] * 40
    client.post("/models/car-price/versions/1/predict/batch", json={"items": items}, headers=P)
    report = run_drift_check(platform["db"], platform["registry"], "car-price", hours=1)
    assert report.n_samples >= 40
    assert "engine_size" in report.drifted
    latest = client.get("/models/car-price/drift").json()
    assert latest["n_samples"] == report.n_samples


def test_rate_limiting_returns_429_with_retry_after(platform: dict) -> None:
    settings = make_settings(platform, rate_limit_per_minute=60, rate_limit_burst=2)
    with TestClient(create_app(settings)) as c:
        codes = [
            c.post("/models/car-price/versions/1/predict", json=CAR, headers=P).status_code
            for _ in range(3)
        ]
        assert codes == [200, 200, 429]
        r = c.post("/models/car-price/versions/1/predict", json=CAR, headers=P)
        assert int(r.headers["retry-after"]) >= 1


def test_batch_size_limit(platform: dict) -> None:
    with TestClient(create_app(make_settings(platform, max_batch_size=2))) as c:
        r = c.post("/models/car-price/versions/1/predict/batch", json={"items": [CAR] * 3},
                   headers=P)  # fmt: skip
        assert r.status_code == 413
