"""Vercel-style serving: no lifespan, inline logging, DB-backed rate limits, cron."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from modelhub.config import Settings
from modelhub.db import PredictionLog, RateLimitBucket
from modelhub.serving.app import create_app
from tests.conftest import ADMIN_KEY, PREDICT_KEY, make_settings

P = {"X-API-Key": PREDICT_KEY}
A = {"X-API-Key": ADMIN_KEY}
CAR = {"make": "toyota", "wheel_base": 95.7, "length": 166.3, "width": 64.4, "height": 53.0,
       "curb_weight": 2081, "engine_size": 98, "city_mpg": 30, "highway_mpg": 37}  # fmt: skip
PREDICT = "/models/car-price/versions/production/predict"


@pytest.fixture(autouse=True)
def _fresh_buckets(platform: dict[str, Any]) -> None:
    with platform["db"].session() as s:  # buckets are durable by design; isolate tests
        s.query(RateLimitBucket).delete()


def serverless(platform: dict[str, Any], **kw: Any) -> Settings:
    base: dict[str, Any] = {"serverless": True, "rate_limit_backend": "database",
                            "cron_secret": "s3cret"}  # fmt: skip
    return make_settings(platform, **{**base, **kw})


def test_starts_lazily_without_lifespan_and_logs_inline(platform: dict[str, Any]) -> None:
    app = create_app(serverless(platform))
    c = TestClient(app)  # not used as a context manager: no lifespan events at all
    assert app.state.modelhub.ready is False
    assert c.get("/healthz").status_code == 200 and app.state.modelhub.ready is False
    r = c.post(PREDICT, json=CAR, headers=P)
    assert r.status_code == 200 and app.state.modelhub.ready is True
    rid = r.json()["request_id"]
    with platform["db"].session() as s:  # written inside the request, no flush needed
        n = s.scalar(select(PredictionLog.id).where(PredictionLog.model_name == "car-price")
                     .order_by(PredictionLog.created_at.desc()).limit(1))  # fmt: skip
    assert n is not None and rid
    assert app.state.modelhub.log_writer._thread is None  # no background thread


def test_cold_instance_answers_registry_reads_without_loading_models(
    platform: dict[str, Any],
) -> None:
    app = create_app(serverless(platform))
    c = TestClient(app)
    cache = app.state.modelhub.cache
    models = c.get("/models", headers=P)
    assert models.status_code == 200 and {m["name"] for m in models.json()} == {
        "car-price", "school-recommender"}  # fmt: skip
    assert c.get("/models/car-price/versions/production", headers=P).status_code == 200
    assert cache.loaded() == [], "a catalog read must not download or deserialize a model"
    ready = c.get("/readyz").json()
    assert ready["status"] == "ok" and ready["models_loaded"] == []  # lazy, not degraded
    # the first prediction loads just the model it needs
    assert c.post(PREDICT, json=CAR, headers=P).status_code == 200
    assert [name for name, _ in cache.loaded()] == ["car-price"]


def test_warm_loads_the_production_models_ahead_of_the_first_prediction(
    platform: dict[str, Any],
) -> None:
    app = create_app(serverless(platform))
    c = TestClient(app)
    assert c.post("/warm").status_code == 401  # needs a key, like every other route
    r = c.post("/warm", headers=P)
    assert r.status_code == 200
    assert set(r.json()["models_loaded"]) == {"car-price:v1", "school-recommender:v1"}
    assert c.post("/warm", headers=P).json() == r.json()  # idempotent
    assert len(app.state.modelhub.cache.loaded()) == 2


def test_database_rate_limit_is_shared_across_instances(platform: dict[str, Any]) -> None:
    settings = serverless(platform, rate_limit_burst=2, rate_limit_per_minute=1,
                          trusted_proxy_keys=[])  # fmt: skip
    a, b = TestClient(create_app(settings)), TestClient(create_app(settings))
    codes = [a.post(PREDICT, json=CAR, headers=P).status_code,
             b.post(PREDICT, json=CAR, headers=P).status_code,
             a.post(PREDICT, json=CAR, headers=P).status_code]  # fmt: skip
    assert codes == [200, 200, 429], "an in-process limiter would have allowed all three"


def test_per_client_limits_for_the_proxy_key(platform: dict[str, Any]) -> None:
    settings = serverless(platform, client_rate_limit_burst=2, client_rate_limit_per_minute=1,
                          rate_limit_burst=100)  # fmt: skip
    c = TestClient(create_app(settings))

    def call(ip: str, headers: dict[str, str] = P) -> int:
        return c.post(
            PREDICT, json=CAR, headers={**headers, "X-ModelHub-Client-IP": ip}
        ).status_code

    assert [call("203.0.113.7") for _ in range(3)] == [200, 200, 429]
    assert call("198.51.100.4") == 200  # a different visitor has their own bucket
    # Only trusted proxy keys may name a client: the admin key's header is ignored.
    assert [call("203.0.113.7", A) for _ in range(3)] == [200, 200, 200]


def test_cron_requires_the_secret(platform: dict[str, Any]) -> None:
    c = TestClient(create_app(serverless(platform)))
    assert c.get("/cron/daily").status_code == 401
    assert c.get("/cron/daily", headers={"Authorization": "Bearer nope"}).status_code == 401
    r = c.get("/cron/daily", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    body = r.json()
    assert set(body["drift"]) == {"car-price", "school-recommender"}
    assert "prediction_logs_pruned" in body and "rate_limit_buckets_pruned" in body


def test_cron_disabled_without_a_secret(platform: dict[str, Any]) -> None:
    c = TestClient(create_app(serverless(platform, cron_secret=None)))
    assert c.get("/cron/daily", headers={"Authorization": "Bearer "}).status_code == 401


def test_admin_drift_endpoint(platform: dict[str, Any]) -> None:
    c = TestClient(create_app(serverless(platform)))
    assert c.post("/admin/drift/car-price", headers=P).status_code == 403
    r = c.post("/admin/drift/car-price?hours=1", headers=A)
    assert r.status_code == 200 and r.json()["model_name"] == "car-price"
    assert c.post("/admin/drift/nope", headers=A).status_code == 404


@pytest.mark.parametrize(
    "kw",
    [{"env": "prod"},  # dev pepper
     {"env": "prod", "key_pepper": "x" * 32, "auth_disabled": True},
     {"env": "prod", "key_pepper": "x" * 32, "bootstrap_api_keys": "web:dev-key:predict"}],
)  # fmt: skip
def test_production_refuses_unsafe_settings(kw: dict[str, Any]) -> None:
    with pytest.raises(RuntimeError, match="unsafe production settings"):
        Settings(_env_file=None, database_url="sqlite://", **kw).check_production()
