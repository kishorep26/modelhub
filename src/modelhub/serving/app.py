"""FastAPI application: registry browsing, prediction, alias management, monitoring."""

import logging
import math
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import BackgroundTasks, Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, text

from modelhub import __version__
from modelhub.config import Settings, get_settings
from modelhub.db import Database, DriftReport, PredictionLog
from modelhub.registry import ALIASES, NotFound, Registry, RegistryError, VersionInfo
from modelhub.serving import metrics as M
from modelhub.serving.flavors import FLAVORS
from modelhub.serving.flavors.school_knn import UnknownSchool
from modelhub.serving.model_cache import ModelCache, Served
from modelhub.serving.security import KeyStore, Principal, RateLimiter
from modelhub.serving.telemetry import setup_tracing
from modelhub.storage import LocalArtifactStore

log = logging.getLogger("modelhub.api")
tracer = trace.get_tracer(__name__)


class PromoteRequest(BaseModel):
    version: int = Field(..., ge=1)


class BatchRequest(BaseModel):
    items: list[dict[str, Any]] = Field(..., min_length=1)


class State:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings.database_url)
        self.registry = Registry(self.db, LocalArtifactStore(settings.artifact_root))
        self.cache = ModelCache(self.registry, alias_ttl_seconds=settings.alias_cache_seconds)
        self.keys = KeyStore(self.db)
        self.limiter = RateLimiter(settings.rate_limit_per_minute, settings.rate_limit_burst)
        self.ready = False


def _version_dict(v: VersionInfo, full: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "model_name": v.model_name,
        "version": v.version,
        "flavor": v.flavor,
        "aliases": list(v.aliases),
        "metrics": v.metrics,
        "params": v.params,
        "data_sha256": v.data_sha256,
        "git_sha": v.git_sha,
        "artifact_uri": v.artifact_uri,
        "artifact_sha256": v.artifact_sha256,
        "created_at": v.created_at,
    }
    if full:
        d["feature_spec"] = v.extra.get("feature_spec")
        d["permutation_importance"] = v.extra.get("permutation_importance")
        d["data_stats"] = v.extra.get("data_stats")
        d["evaluation_note"] = v.extra.get("evaluation_note")
    return d


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    state = State(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        state.db.create_all()
        for spec in filter(None, (s.strip() for s in settings.bootstrap_api_keys.split(","))):
            name, secret, role = spec.split(":", 2)
            state.keys.create(name, role, secret)
        # Warm the cache so the first real request doesn't pay deserialisation cost.
        for m in state.registry.list_models():
            for alias in settings.preload_aliases:
                if alias in m["aliases"]:
                    state.cache.get(m["name"], alias)
        M.MODELS_LOADED.set(len(state.cache.loaded()))
        state.ready = True
        log.info("modelhub api ready; loaded=%s", state.cache.loaded())
        yield
        state.ready = False
        state.db.engine.dispose()

    app = FastAPI(
        title="ModelHub API",
        version=__version__,
        description="Model registry + serving. Predict endpoints accept a version number "
        "or an alias (`production`, `staging`).",
        lifespan=lifespan,
    )
    app.state.modelhub = state
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["X-API-Key", "Content-Type"],
    )
    setup_tracing(app, settings)

    @app.middleware("http")
    async def observe(request: Request, call_next: Callable[[Request], Any]) -> Response:
        rid = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = rid
        start = time.perf_counter()
        status = 500
        try:
            response: Response = await call_next(request)
            status = response.status_code
            response.headers["x-request-id"] = rid
            return response
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", "unmatched")
            M.HTTP_LATENCY.labels(request.method, path, str(status)).observe(
                time.perf_counter() - start
            )

    # ---------------- dependencies ----------------
    def principal(x_api_key: Annotated[str | None, Header()] = None) -> Principal:
        if settings.auth_disabled:
            return Principal(name="anonymous", role="admin")
        p = state.keys.authenticate(x_api_key)
        if p is None:
            raise HTTPException(401, "missing or invalid X-API-Key")
        return p

    def admin(p: Annotated[Principal, Depends(principal)]) -> Principal:
        if p.role != "admin":
            raise HTTPException(403, "admin role required")
        return p

    def rate_limit(p: Principal, cost: float) -> None:
        ok, retry = state.limiter.acquire(p.name, cost)
        if not ok:
            M.RATE_LIMITED.inc()
            raise HTTPException(
                429, "rate limit exceeded", headers={"Retry-After": str(math.ceil(retry))}
            )

    def resolve(name: str, ref: str) -> Served:
        try:
            served = state.cache.get(name, ref)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        M.MODELS_LOADED.set(len(state.cache.loaded()))
        return served

    # ---------------- probes ----------------
    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is up and the event loop responds."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    def readyz() -> JSONResponse:
        """Readiness: DB reachable and production models loaded."""
        checks: dict[str, Any] = {"startup_complete": state.ready}
        try:
            with state.db.session() as s:
                s.execute(text("SELECT 1"))
            checks["database"] = True
        except Exception as e:  # pragma: no cover - exercised manually
            checks["database"] = False
            checks["database_error"] = type(e).__name__
        checks["models_loaded"] = [f"{n}:v{v}" for n, v in state.cache.loaded()]
        ok = checks["startup_complete"] and checks["database"]
        return JSONResponse(checks, status_code=200 if ok else 503)

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def prometheus_metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # ---------------- registry (read) ----------------
    @app.get("/models", tags=["registry"])
    def list_models() -> list[dict[str, Any]]:
        out = state.registry.list_models()
        for m in out:
            prod = m["aliases"].get("production")
            m["production_metrics"] = (
                state.registry.get_version(m["name"], prod).metrics if prod else None
            )
        return out

    @app.get("/models/{name}/versions", tags=["registry"])
    def list_versions(name: str) -> list[dict[str, Any]]:
        try:
            return [_version_dict(v) for v in state.registry.list_versions(name)]
        except NotFound as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/models/{name}/versions/{ref}", tags=["registry"])
    def get_version(name: str, ref: str) -> dict[str, Any]:
        try:
            return _version_dict(state.registry.get_version(name, ref), full=True)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/models/{name}/schema", tags=["registry"])
    def model_schema(name: str) -> dict[str, Any]:
        """JSON Schemas of the request item and response item for this model."""
        models = {m["name"]: m for m in state.registry.list_models()}
        if name not in models:
            raise HTTPException(404, f"model {name} not found")
        flavor = FLAVORS[models[name]["flavor"]]
        return {
            "input": flavor.input_model.model_json_schema(),
            "output": flavor.output_model.model_json_schema(),
        }

    @app.get("/models/{name}/aliases/history", tags=["registry"])
    def alias_history(name: str) -> list[dict[str, Any]]:
        return state.registry.alias_history(name)

    # ---------------- registry (write, admin) ----------------
    @app.post("/models/{name}/aliases/{alias}", tags=["registry"])
    def promote(
        name: str, alias: str, body: PromoteRequest, p: Annotated[Principal, Depends(admin)]
    ) -> dict[str, Any]:
        try:
            state.registry.set_alias(name, alias, body.version, actor=p.name)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except RegistryError as e:
            raise HTTPException(400, str(e)) from e
        state.cache.invalidate_alias(name, alias)
        state.cache.get(name, alias)  # pre-load so the switch is instant for callers
        return {"model_name": name, "alias": alias, "version": body.version}

    @app.post("/models/{name}/aliases/{alias}/rollback", tags=["registry"])
    def rollback(name: str, alias: str, p: Annotated[Principal, Depends(admin)]) -> dict[str, Any]:
        try:
            version = state.registry.rollback(name, alias, actor=p.name)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except RegistryError as e:
            raise HTTPException(409, str(e)) from e
        state.cache.invalidate_alias(name, alias)
        return {"model_name": name, "alias": alias, "version": version}

    # ---------------- prediction ----------------
    def _validate(served: Served, raw: list[dict[str, Any]]) -> list[Any]:
        items: list[Any] = []
        errors: list[dict[str, Any]] = []
        for i, r in enumerate(raw):
            try:
                items.append(served.model.input_model.model_validate(r))
            except ValidationError as e:
                errors.extend(
                    {"item": i, "loc": err["loc"], "msg": err["msg"], "type": err["type"]}
                    for err in e.errors(include_url=False, include_context=False)
                )
        if errors:
            M.PREDICTION_ERRORS.labels(served.info.model_name, "validation").inc()
            raise HTTPException(422, errors)
        return items

    def _run(
        request: Request,
        background: BackgroundTasks,
        served: Served,
        raw: list[dict[str, Any]],
        explain: bool,
        p: Principal,
    ) -> tuple[list[BaseModel], str]:
        info = served.info
        items = _validate(served, raw)
        start = time.perf_counter()
        with tracer.start_as_current_span("model.predict") as span:
            span.set_attribute("model.name", info.model_name)
            span.set_attribute("model.version", info.version)
            span.set_attribute("batch.size", len(items))
            try:
                outputs = served.model.predict(items, explain)
            except UnknownSchool as e:
                M.PREDICTION_ERRORS.labels(info.model_name, "unknown_entity").inc()
                _log(background, served, p, items, [], start, "error", str(e))
                raise HTTPException(404, str(e)) from e
            except Exception as e:
                M.PREDICTION_ERRORS.labels(info.model_name, "internal").inc()
                _log(background, served, p, items, [], start, "error", type(e).__name__)
                log.exception("prediction failed")
                raise HTTPException(500, "prediction failed") from e
        elapsed = time.perf_counter() - start
        M.INFERENCE_LATENCY.labels(info.model_name, str(info.version)).observe(elapsed)
        M.PREDICTIONS.labels(info.model_name, str(info.version)).inc(len(items))
        for value in served.model.numeric_outputs(outputs):
            M.PREDICTION_VALUE.labels(info.model_name).observe(value)
        _log(background, served, p, items, outputs, start, "ok", None)
        return outputs, request.state.request_id

    def _log(
        background: BackgroundTasks,
        served: Served,
        p: Principal,
        items: list[Any],
        outputs: list[BaseModel],
        start: float,
        status: str,
        error: str | None,
    ) -> None:
        if not settings.log_predictions:
            return
        row = PredictionLog(
            model_name=served.info.model_name,
            version=served.info.version,
            api_key_name=p.name,
            n_items=len(items),
            latency_ms=(time.perf_counter() - start) * 1000,
            status=status,
            inputs=[i.model_dump(mode="json") for i in items],
            features=served.model.drift_inputs(items),
            outputs=[o.model_dump(mode="json", exclude_none=True) for o in outputs],
            error=error,
        )

        def write() -> None:
            try:
                with state.db.session() as s:
                    s.add(row)
            except Exception:  # logging must never break serving
                log.exception("failed to write prediction log")

        if status == "ok":
            background.add_task(write)
        else:
            write()  # error responses skip background tasks, so log synchronously

    @app.post("/models/{name}/versions/{ref}/predict", tags=["predict"])
    def predict(
        name: str,
        ref: str,
        request: Request,
        background: BackgroundTasks,
        p: Annotated[Principal, Depends(principal)],
        payload: Annotated[dict[str, Any], Body(description="One item; see /models/{name}/schema")],
        explain: bool = False,
    ) -> dict[str, Any]:
        rate_limit(p, 1)
        served = resolve(name, ref)
        outputs, rid = _run(request, background, served, [payload], explain, p)
        return {
            "model_name": name,
            "version": served.info.version,
            "request_id": rid,
            "prediction": outputs[0].model_dump(exclude_none=True),
        }

    @app.post("/models/{name}/versions/{ref}/predict/batch", tags=["predict"])
    def predict_batch(
        name: str,
        ref: str,
        body: BatchRequest,
        request: Request,
        background: BackgroundTasks,
        p: Annotated[Principal, Depends(principal)],
        explain: bool = False,
    ) -> dict[str, Any]:
        if len(body.items) > settings.max_batch_size:
            raise HTTPException(413, f"batch too large (max {settings.max_batch_size})")
        rate_limit(p, max(1.0, len(body.items) / 10))  # batches cost 1 token per 10 items
        served = resolve(name, ref)
        outputs, rid = _run(request, background, served, body.items, explain, p)
        return {
            "model_name": name,
            "version": served.info.version,
            "request_id": rid,
            "predictions": [o.model_dump(exclude_none=True) for o in outputs],
        }

    # ---------------- monitoring ----------------
    @app.get("/monitoring/summary", tags=["monitoring"])
    def monitoring_summary(hours: int = 24) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(hours=hours)
        with state.db.session() as s:
            rows = s.execute(
                select(
                    PredictionLog.model_name,
                    PredictionLog.version,
                    PredictionLog.status,
                    func.count(),
                    func.sum(PredictionLog.n_items),
                    func.avg(PredictionLog.latency_ms),
                    func.max(PredictionLog.latency_ms),
                )
                .where(PredictionLog.created_at >= since)
                .group_by(PredictionLog.model_name, PredictionLog.version, PredictionLog.status)
            ).all()
            recent = s.scalars(
                select(PredictionLog)
                .where(PredictionLog.created_at >= since)
                .order_by(PredictionLog.created_at.desc())
                .limit(500)
            ).all()
            latencies: dict[str, list[float]] = {}
            values: dict[str, list[float]] = {}
            for r in recent:
                latencies.setdefault(r.model_name, []).append(r.latency_ms)
                for o in r.outputs or []:
                    if "predicted_price" in o:
                        values.setdefault(r.model_name, []).append(o["predicted_price"])
                    elif o.get("matches"):
                        values.setdefault(r.model_name, []).append(o["matches"][0]["distance"])
        per_model: dict[str, dict[str, Any]] = {}
        for model_name, version, status, n_req, n_items, avg_ms, max_ms in rows:
            m = per_model.setdefault(
                model_name, {"requests": 0, "errors": 0, "items": 0, "versions": {}}
            )
            m["requests"] += n_req
            m["items"] += int(n_items or 0)
            if status == "error":
                m["errors"] += n_req
            vv = m["versions"].setdefault(str(version), {"requests": 0, "avg_latency_ms": 0.0})
            vv["requests"] += n_req
            vv["avg_latency_ms"] = round(float(avg_ms), 2)
            vv["max_latency_ms"] = round(float(max_ms), 2)
        for name, m in per_model.items():
            m["error_rate"] = round(m["errors"] / m["requests"], 4) if m["requests"] else 0.0
            lat = sorted(latencies.get(name, []))
            if lat:
                m["p50_latency_ms"] = round(lat[len(lat) // 2], 2)
                m["p95_latency_ms"] = round(lat[min(len(lat) - 1, int(len(lat) * 0.95))], 2)
            m["recent_outputs"] = values.get(name, [])[:200]
        return {"window_hours": hours, "models": per_model}

    @app.get("/models/{name}/drift", tags=["monitoring"])
    def latest_drift(name: str) -> dict[str, Any]:
        with state.db.session() as s:
            r = s.scalar(
                select(DriftReport)
                .where(DriftReport.model_name == name)
                .order_by(DriftReport.id.desc())
                .limit(1)
            )
            if r is None:
                raise HTTPException(404, "no drift report yet; run `modelhub drift`")
            return {
                "model_name": r.model_name,
                "version": r.version,
                "window_start": r.window_start.isoformat(),
                "window_end": r.window_end.isoformat(),
                "n_samples": r.n_samples,
                "features": r.features,
                "drifted": r.drifted,
                "created_at": r.created_at.isoformat(),
            }

    _ = ALIASES  # exported for docs; aliases are validated by the registry
    return app
