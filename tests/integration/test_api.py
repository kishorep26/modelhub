import shutil
import time
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from modelhub.db import PredictionLog
from modelhub.monitoring import drift as D
from modelhub.serving import metrics as M
from modelhub.serving.app import create_app
from modelhub.tenants import car_price as T
from modelhub.training.pipelines.car_price import load_dataset
from tests.conftest import ADMIN_KEY, FAST, PREDICT_KEY, ROOT, make_settings

P = {"X-API-Key": PREDICT_KEY}
A = {"X-API-Key": ADMIN_KEY}
CAR = {"make": "bmw", "body_style": "sedan", "drive_wheels": "rwd", "wheel_base": 103.5,
       "length": 189.0, "width": 66.9, "height": 55.7, "curb_weight": 3230,
       "num_of_cylinders": 6, "engine_size": 209, "horsepower": 182, "city_mpg": 16,
       "highway_mpg": 22}  # fmt: skip
SCHOOL = "Accelerated Learning Center"
PREDICT = "/models/car-price/versions/production/predict"


def flush(client: TestClient) -> None:
    client.app.state.modelhub.log_writer.flush()  # type: ignore[attr-defined]


def test_probes(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["status"] == "ok"
    assert set(ready.json()["models_loaded"]) == {"car-price:v1", "school-recommender:v1"}


def test_catalog_and_version_metadata(client: TestClient) -> None:
    models = {m["name"]: m for m in client.get("/models").json()}
    assert models["car-price"]["aliases"] == {"production": 1}
    v = client.get("/models/car-price/versions/production").json()
    assert v["version"] == 1 and len(v["data_sha256"]) == 64 and v["git_sha"]
    assert v["artifact_uri"].startswith(f"file://sha256/{v['artifact_sha256']}/")
    assert v["runtime"]["scikit-learn"] and v["permutation_importance"]
    schema = client.get("/models/school-recommender/schema").json()
    assert "school_name" in schema["input"]["properties"]


def test_predict_requires_api_key(client: TestClient) -> None:
    assert client.post("/models/car-price/versions/1/predict", json=CAR).status_code == 401


def test_car_prediction_with_explanation_is_additive(client: TestClient) -> None:
    r = client.post(f"{PREDICT}?explain=true", json=CAR, headers=P)
    assert r.status_code == 200, r.text
    body = r.json()
    pred = body["prediction"]
    assert body["version"] == 1 and r.headers["x-request-id"] == body["request_id"]
    total = pred["base_value"] + sum(c["contribution"] for c in pred["contributions"])
    assert total == pytest.approx(pred["predicted_price"], abs=0.005)  # exact before rounding
    assert 5_000 < pred["predicted_price"] < 46_000


def test_validation_errors_are_422_with_item_locations(client: TestClient) -> None:
    r = client.post("/models/car-price/versions/1/predict", json={**CAR, "make": "tesla"},
                    headers=P)  # fmt: skip
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["make"]


@pytest.mark.parametrize(
    ("patch", "field"), [({"make": "renault"}, "make"), ({"engine_type": "dohcv"}, "engine_type")]
)
def test_categories_unseen_in_training_split_are_rejected(
    client: TestClient, patch: dict[str, str], field: str
) -> None:
    """Regression: these pass the schema Literal but the encoder never saw them."""
    r = client.post(PREDICT, json={**CAR, **patch}, headers=P)
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == [field]
    assert r.json()["detail"][0]["type"] == "unseen_category"


@pytest.mark.parametrize("ref", ["%C2%B2", "99999999999999999999999", "0", "staging", "canary"])
def test_bad_refs_are_404_not_500(client: TestClient, ref: str) -> None:
    r = client.post(f"/models/car-price/versions/{ref}/predict", json=CAR, headers=P)
    assert r.status_code == 404


def test_unknown_model_is_404(client: TestClient) -> None:
    assert client.post("/models/nope/versions/1/predict", json={}, headers=P).status_code == 404
    assert client.get("/models/nope/aliases/history", headers=P).status_code == 404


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


def test_unknown_school_is_a_client_error(client: TestClient) -> None:
    r = client.post("/models/school-recommender/versions/1/predict", json={"school_name": "Nope"},
                    headers=P)  # fmt: skip
    assert r.status_code == 422 and r.json()["detail"][0]["type"] == "unknown_school"


def test_read_endpoints_that_leak_operational_data_need_auth(client: TestClient) -> None:
    assert client.get("/monitoring/summary").status_code == 401
    assert client.get("/models/car-price/aliases/history").status_code == 401
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers=P).status_code == 401  # predict role isn't enough
    assert client.get("/metrics", headers=A).status_code == 200


@pytest.mark.parametrize("hours", [0, -5, 721, 10**12])
def test_summary_window_is_bounded(client: TestClient, hours: int) -> None:
    assert client.get(f"/monitoring/summary?hours={hours}", headers=P).status_code == 422


def test_promote_rollback_flow(client: TestClient, platform: dict[str, Any]) -> None:
    from modelhub.training.runner import run

    v2 = run(ROOT / "configs/car_price.yaml", out_root=platform["tmp"],
             registry=platform["registry"], alias="staging",
             overrides={**FAST, "model": {"n_estimators": 40}})["version"]  # fmt: skip
    assert v2 == 2
    url = "/models/car-price/aliases/production"
    assert client.post(url, json={"version": 2}, headers=P).status_code == 403
    assert client.post(url, json={"version": 99}, headers=A).status_code == 404
    assert client.post(url, json={"version": 2}, headers=A).status_code == 200
    assert client.post(url, json={"version": 2}, headers=A).status_code == 409  # no-op
    assert client.post(PREDICT, json=CAR, headers=P).json()["version"] == 2
    assert client.post(f"{url}/rollback", headers=A).json()["version"] == 1
    assert client.post(PREDICT, json=CAR, headers=P).json()["version"] == 1
    assert client.post(f"{url}/rollback", headers=A).status_code == 409  # nothing to undo
    history = client.get("/models/car-price/aliases/history", headers=A).json()
    assert [h["action"] for h in history[:2]] == ["rollback", "promote"]
    assert history[0]["actor"] == "ops"
    redacted = client.get("/models/car-price/aliases/history", headers=P).json()
    assert "actor" not in redacted[0]


def test_alias_never_moves_onto_a_broken_artifact(
    client: TestClient, platform: dict[str, Any]
) -> None:
    """Regression: promote to a tampered version moved the alias and every production
    predict returned 500; rollback onto a missing file returned 200, then 500s."""
    state = client.app.state.modelhub  # type: ignore[attr-defined]
    reg = platform["registry"]
    v2 = reg.get_version("car-price", 2)
    path = reg.store.get_local_path(v2.artifact_uri)
    backup = path.read_bytes()
    state.cache._cache.pop(("car-price", 2), None)
    try:
        path.write_bytes(backup + b"tampered")
        r = client.post("/models/car-price/aliases/production", json={"version": 2}, headers=A)
        assert r.status_code == 409 and "sha256 mismatch" in r.json()["detail"]
        assert reg.resolve("car-price", "production") == 1
        assert client.post(PREDICT, json=CAR, headers=P).status_code == 200

        path.write_bytes(backup)
        assert client.post("/models/car-price/aliases/production", json={"version": 2},
                           headers=A).status_code == 200  # fmt: skip
        v1_path = reg.store.get_local_path(reg.get_version("car-price", 1).artifact_uri)
        v1_backup = v1_path.read_bytes()
        state.cache._cache.pop(("car-price", 1), None)
        v1_path.unlink()
        try:
            r = client.post("/models/car-price/aliases/production/rollback", headers=A)
            assert r.status_code == 409
            assert reg.resolve("car-price", "production") == 2
            assert client.post(PREDICT, json=CAR, headers=P).status_code == 200
        finally:
            v1_path.write_bytes(v1_backup)
        assert client.post("/models/car-price/aliases/production/rollback",
                           headers=A).json()["version"] == 1  # fmt: skip
    finally:
        path.write_bytes(backup)


def test_unloadable_version_is_503_not_500(client: TestClient, platform: dict[str, Any]) -> None:
    state = client.app.state.modelhub  # type: ignore[attr-defined]
    path = platform["registry"].store.get_local_path(
        platform["registry"].get_version("car-price", 2).artifact_uri
    )
    moved = path.with_suffix(".bak")
    state.cache._cache.pop(("car-price", 2), None)
    shutil.move(path, moved)
    try:
        r = client.post("/models/car-price/versions/2/predict", json=CAR, headers=P)
        assert r.status_code == 503
    finally:
        shutil.move(moved, path)


def test_predictions_are_logged_and_summarised(client: TestClient, platform: dict) -> None:
    client.post("/models/car-price/versions/1/predict", json=CAR, headers=P)
    flush(client)
    with platform["db"].session() as s:
        logs = s.scalars(select(PredictionLog).where(PredictionLog.model_name == "car-price")).all()
    assert logs and all(log.api_key_name == "web" for log in logs)
    assert logs[0].features and "engine_size" in logs[0].features[0]
    summary = client.get("/monitoring/summary", headers=P).json()["models"]
    assert summary["car-price"]["requests"] >= 1
    assert summary["school-recommender"]["errors"] == 0  # unknown-school 422 isn't an error


def test_summary_latency_averages_across_status_groups(client: TestClient, platform: dict) -> None:
    """Regression: avg_latency_ms was overwritten by whichever status group came last."""
    with platform["db"].session() as s:
        for status, ms in (("ok", 10.0), ("ok", 10.0), ("error", 40.0)):
            s.add(PredictionLog(model_name="summary-test", version=1, n_items=1,
                                latency_ms=ms, status=status))  # fmt: skip
    v = client.get("/monitoring/summary", headers=P).json()["models"]["summary-test"]
    assert v["versions"]["1"]["avg_latency_ms"] == 20.0
    assert v["versions"]["1"]["requests"] == 3 and v["error_rate"] == pytest.approx(1 / 3, 1e-3)


def test_metrics_endpoint_exposes_prediction_counters(client: TestClient) -> None:
    text = client.get("/metrics", headers=A).text
    assert 'modelhub_predictions_total{model="car-price"' in text
    assert "modelhub_http_request_duration_seconds_bucket" in text


def _dataset_items(n: int, seed: int, scale: float = 1.0) -> list[dict[str, Any]]:
    cars, _ = load_dataset(ROOT / "data/automobile_raw.csv", ["?"])
    cars = cars[cars["make"] != "renault"]  # only in the test split -> rejected (422) by v1
    items = []
    for _, row in cars.sample(n, replace=True, random_state=seed).iterrows():
        item = {T.api_name(c): row[c] for c in T.FEATURES if not pd.isna(row[c])}
        for key in ("num_of_doors", "num_of_cylinders", "symboling"):
            if key in item:
                item[key] = int(item[key])
        if scale != 1.0:
            item["engine_size"] = min(400, item["engine_size"] * scale)
            item["curb_weight"] = min(5000, item["curb_weight"] * scale)
        items.append(item)
    return items


def test_drift_flags_shifted_traffic_but_not_ordinary_traffic(platform: dict) -> None:
    """Regression: replaces "40 identical extreme cars". Real rows: no drift expected;
    the same rows with engine size and curb weight scaled by 1.4: drift expected."""
    settings = make_settings(platform, rate_limit_burst=1000, rate_limit_per_minute=100000)
    for scale, expect_drift in ((1.0, False), (1.4, True)):
        with platform["db"].session() as s:  # fresh window per scenario
            s.query(PredictionLog).filter(PredictionLog.model_name == "car-price").delete()
        with TestClient(create_app(settings)) as c:
            for chunk in np.array_split(np.arange(250), 2):
                items = _dataset_items(
                    len(chunk), seed=int(chunk[0]) + int(scale * 100), scale=scale
                )
                r = c.post(PREDICT + "/batch", json={"items": items}, headers=P)
                assert r.status_code == 200, r.text
            flush(c)
        report = D.run_drift_check(platform["db"], platform["registry"], "car-price", hours=1)
        assert report.n_samples == 250
        flagged = set(report.drifted)
        if expect_drift:
            assert {"engine_size", "curb_weight"} <= flagged
        else:
            assert flagged == set(), report.features


def test_db_outage_degrades_instead_of_failing(platform: dict) -> None:
    """Regression: after the alias TTL every alias predict was 500, unknown keys were 500,
    and /readyz returned 503 (pulling the only Fly machine)."""
    settings = make_settings(platform, alias_cache_seconds=0.05)
    with TestClient(create_app(settings), raise_server_exceptions=False) as c:
        state = c.app.state.modelhub  # type: ignore[attr-defined]
        assert c.post(PREDICT, json=CAR, headers=P).status_code == 200  # warms key + alias
        real = state.db._sessionmaker
        stale_before = M.STALE_ALIAS.labels("car-price")._value.get()

        def down(*args: object, **kwargs: object) -> None:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

        state.db._sessionmaker = down
        try:
            time.sleep(0.1)  # alias TTL expired
            assert c.post(PREDICT, json=CAR, headers=P).status_code == 200
            assert c.post(PREDICT, json=CAR, headers={"X-API-Key": "zzz"}).status_code == 503
            ready = c.get("/readyz")
            assert ready.status_code == 200 and ready.json()["status"] == "degraded"
            assert M.STALE_ALIAS.labels("car-price")._value.get() > stale_before
        finally:
            state.db._sessionmaker = real


def test_rate_limiting_returns_429_with_retry_after(platform: dict) -> None:
    settings = make_settings(platform, rate_limit_per_minute=60, rate_limit_burst=2)
    with TestClient(create_app(settings)) as c:
        codes = [c.post("/models/car-price/versions/1/predict", json=CAR, headers=P).status_code
                 for _ in range(3)]  # fmt: skip
        assert codes == [200, 200, 429]
        r = c.post("/models/car-price/versions/1/predict", json=CAR, headers=P)
        assert int(r.headers["retry-after"]) >= 1
        # a batch costing more than the whole burst can never succeed: 413, not 429
        r = c.post("/models/car-price/versions/1/predict/batch", json={"items": [CAR] * 30},
                   headers=P)  # fmt: skip
        assert r.status_code == 413


def test_batch_size_limit(platform: dict) -> None:
    with TestClient(create_app(make_settings(platform, max_batch_size=2))) as c:
        r = c.post("/models/car-price/versions/1/predict/batch", json={"items": [CAR] * 3},
                   headers=P)  # fmt: skip
        assert r.status_code == 413


def test_auth_disabled_never_grants_admin(platform: dict) -> None:
    with TestClient(create_app(make_settings(platform, auth_disabled=True))) as c:
        assert c.post("/models/car-price/versions/1/predict", json=CAR).status_code == 200
        r = c.post("/models/car-price/aliases/production", json={"version": 2})
        assert r.status_code == 403
