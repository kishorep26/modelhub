"""FastAPI application: registry browsing, prediction, alias management, monitoring."""

import hmac
import logging
import math
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from modelhub import __version__
from modelhub.config import Settings, get_settings
from modelhub.db import Database, DriftReport, PredictionLog, make_database
from modelhub.monitoring.drift import run_drift_check
from modelhub.registry import ALIASES, Conflict, NotFound, Registry, RegistryError, VersionInfo
from modelhub.serving import metrics as M
from modelhub.serving.flavors import FLAVORS
from modelhub.serving.model_cache import (
    ModelCache,
    ModelUnavailable,
    RegistryUnavailable,
    Served,
)
from modelhub.serving.prediction_log import PredictionLogWriter
from modelhub.serving.security import (
    DatabaseRateLimiter,
    KeyStore,
    Principal,
    RateLimiter,
    client_bucket_key,
)
from modelhub.serving.telemetry import setup_tracing
from modelhub.storage import make_store

log = logging.getLogger("modelhub.api")
tracer = trace.get_tracer(__name__)

MAX_SUMMARY_HOURS = 720  # 30 days


class PromoteRequest(BaseModel):
    version: int = Field(..., ge=1, le=2**31 - 1)


class BatchRequest(BaseModel):
    items: list[dict[str, Any]] = Field(..., min_length=1)


class State:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = make_database(settings)
        self.registry = Registry(self.db, make_store(settings))
        self.cache = ModelCache(self.registry, alias_ttl_seconds=settings.alias_cache_seconds)
        self.keys = KeyStore(self.db, settings.key_pepper, settings.key_cache_seconds)
        self.limiter: RateLimiter | DatabaseRateLimiter
        self.client_limiter: RateLimiter | DatabaseRateLimiter
        if settings.rate_limit_backend == "database":
            self.limiter = DatabaseRateLimiter(
                self.db, settings.rate_limit_per_minute, settings.rate_limit_burst
            )
            self.client_limiter = DatabaseRateLimiter(
                self.db, settings.client_rate_limit_per_minute, settings.client_rate_limit_burst
            )
        else:
            self.limiter = RateLimiter(settings.rate_limit_per_minute, settings.rate_limit_burst)
            self.client_limiter = RateLimiter(
                settings.client_rate_limit_per_minute, settings.client_rate_limit_burst
            )
        self.log_writer = PredictionLogWriter(self.db, settings.prediction_log_queue_size)
        self.ready = False
        self._start_lock = threading.Lock()

    def ensure_started(self) -> None:
        """Idempotent startup. Called from the lifespan (containers) and lazily from the
        first request (serverless, where the platform may not run ASGI lifespan events)."""
        if self.ready:
            return
        with self._start_lock:
            if self.ready:
                return
            s = self.settings
            if s.auto_create_schema:
                self.db.create_all()
            for spec in filter(None, (x.strip() for x in s.bootstrap_api_keys.split(","))):
                name, secret, role = spec.split(":", 2)
                # insert-if-absent: a restart must not undo a CLI rotation/revocation
                self.keys.ensure(name, role, secret)
            # A container warms the cache here, so its first prediction doesn't pay for the
            # artifact download and deserialisation. A serverless cold start does not: most
            # first requests are registry reads (the catalog page), and loading every
            # production model before answering one made a cold visit take about 10 s.
            # There a model loads on its first prediction, or earlier through POST /warm.
            if not s.serverless:
                self.preload()
                self.log_writer.start()
            self.ready = True
            log.info("modelhub api ready; loaded=%s", self.cache.loaded())

    def preload(self) -> list[tuple[str, int]]:
        """Load the model behind every preload alias (a no-op for ones already cached).

        A broken artifact must not stop the process: it is logged and reported by /readyz.
        """
        for m in self.registry.list_models():
            for alias in self.settings.preload_aliases:
                if alias in m["aliases"]:
                    try:
                        self.cache.get(m["name"], alias)
                    except (ModelUnavailable, RegistryUnavailable) as e:
                        log.error("could not preload %s@%s: %s", m["name"], alias, e)
        loaded = self.cache.loaded()
        M.MODELS_LOADED.set(len(loaded))
        return loaded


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
        for key in ("feature_spec", "permutation_importance", "data_stats", "evaluation_note",
                    "runtime"):  # fmt: skip
            d[key] = v.extra.get(key)
    return d


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.check_production()
    state = State(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.serverless:
            await run_in_threadpool(state.ensure_started)
        yield
        state.ready = False
        state.log_writer.stop()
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

    @app.exception_handler(SQLAlchemyError)
    async def database_down(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        M.DB_UNAVAILABLE.labels(request.url.path.split("/")[1] or "root").inc()
        log.error("database error on %s: %s", request.url.path, type(exc).__name__)
        return JSONResponse({"detail": "database unavailable"}, status_code=503)

    @app.exception_handler(RegistryUnavailable)
    async def registry_down(request: Request, exc: RegistryUnavailable) -> JSONResponse:
        M.DB_UNAVAILABLE.labels("registry").inc()
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.middleware("http")
    async def observe(request: Request, call_next: Callable[[Request], Any]) -> Response:
        if not state.ready and request.url.path != "/healthz":
            try:
                await run_in_threadpool(state.ensure_started)
            except SQLAlchemyError as e:  # e.g. Neon waking up / unreachable: retry later
                log.error("startup deferred: %s", type(e).__name__)
                return JSONResponse({"detail": "starting: database unavailable"}, 503)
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
            # Local demos only: anonymous callers may predict, never move aliases.
            return Principal(name="anonymous", role="predict")
        p = state.keys.authenticate(x_api_key)  # DB down + uncached key -> 503 handler
        if p is None:
            raise HTTPException(401, "missing or invalid X-API-Key")
        return p

    def admin(p: Annotated[Principal, Depends(principal)]) -> Principal:
        if p.role != "admin":
            raise HTTPException(403, "admin role required")
        return p

    def rate_limit(p: Principal, cost: float, request: Request) -> None:
        """Per-key bucket; plus, for the web app's proxy key, a per-end-user bucket keyed on
        the client IP it forwards (a header only trusted proxy keys may set)."""
        buckets: list[tuple[RateLimiter | DatabaseRateLimiter, str]] = [(state.limiter, p.name)]
        client_ip = request.headers.get("x-modelhub-client-ip", "").strip()[:64]
        if p.name in settings.trusted_proxy_keys and client_ip:
            buckets.append(
                (state.client_limiter, client_bucket_key(p.name, client_ip, settings.key_pepper))
            )
        for limiter, key in buckets:
            if cost > limiter.burst:
                raise HTTPException(
                    413,
                    f"request costs {cost:g} rate-limit tokens but the burst is "
                    f"{limiter.burst:g}; split the batch",
                )
            try:
                ok, retry = limiter.acquire(key, cost)
            except SQLAlchemyError:
                # Fail open: a database hiccup should not take the demo down; counted.
                M.RATE_LIMIT_ERRORS.inc()
                continue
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
        except ModelUnavailable as e:
            raise HTTPException(503, f"model artifact unavailable: {e}") from e
        M.MODELS_LOADED.set(len(state.cache.loaded()))
        return served

    def require_model(name: str) -> None:
        if name not in {m["name"] for m in state.registry.list_models()}:
            raise HTTPException(404, f"model {name} not found")

    # ---------------- probes ----------------
    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is up and the event loop responds."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    def readyz() -> JSONResponse:
        """Readiness. 503 only until startup has finished.

        A database outage is reported as `degraded` with 200: cached models and aliases
        keep serving, and with a single always-on machine (see deploy/fly.toml) failing
        this check would take the only instance out of rotation and turn a partial
        outage into a full one. In serverless mode models load on first use, so an empty
        `models_loaded` is normal there and not a fault.
        """
        checks: dict[str, Any] = {"startup_complete": state.ready}
        try:
            with state.db.session() as s:
                s.execute(text("SELECT 1"))
            checks["database"] = True
        except SQLAlchemyError as e:
            checks["database"] = False
            checks["database_error"] = type(e).__name__
        checks["models_loaded"] = [f"{n}:v{v}" for n, v in state.cache.loaded()]
        healthy = checks["database"] and (bool(checks["models_loaded"]) or settings.serverless)
        checks["status"] = "ok" if healthy else "degraded"
        return JSONResponse(checks, status_code=200 if state.ready else 503)

    @app.post("/warm", tags=["ops"])
    def warm(p: Annotated[Principal, Depends(principal)]) -> dict[str, list[str]]:
        """Load the production models now, if this instance hasn't yet. Idempotent.

        For serverless deployments, which skip the startup preload: the web app calls this
        when a visitor arrives, so a cold instance loads the model while they fill in the
        form and not after they press Predict.
        """
        return {"models_loaded": [f"{n}:v{v}" for n, v in state.preload()]}

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def prometheus_metrics(
        authorization: Annotated[str | None, Header()] = None,
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> Response:
        """Prometheus scrape: `Authorization: Bearer <MODELHUB_METRICS_TOKEN>` or an admin key."""
        token = settings.metrics_token
        bearer = (authorization or "").removeprefix("Bearer ").strip()
        if not (token and bearer and hmac.compare_digest(bearer, token)):
            p = None if settings.auth_disabled else state.keys.authenticate(x_api_key)
            if p is None or p.role != "admin":
                raise HTTPException(401, "metrics require a bearer token or an admin key")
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
    def alias_history(
        name: str, p: Annotated[Principal, Depends(principal)]
    ) -> list[dict[str, Any]]:
        """Alias moves. `actor` (an API key name) is only shown to admin keys."""
        require_model(name)
        events = state.registry.alias_history(name)
        if p.role != "admin":
            for e in events:
                e.pop("actor", None)
        return events

    # ---------------- registry (write, admin) ----------------
    def _check_alias(alias: str) -> None:
        if alias not in ALIASES:
            raise HTTPException(400, f"unknown alias {alias!r}; expected one of {ALIASES}")

    def _preload(name: str, version: int, action: str) -> None:
        """Verify + deserialize the target before any alias moves, so a bad artifact can
        never become what `production` points at."""
        try:
            state.cache.load(name, version)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except ModelUnavailable as e:
            raise HTTPException(409, f"refusing to {action}: {e}") from e

    @app.post("/models/{name}/aliases/{alias}", tags=["registry"])
    def promote(
        name: str, alias: str, body: PromoteRequest, p: Annotated[Principal, Depends(admin)]
    ) -> dict[str, Any]:
        _check_alias(alias)
        _preload(name, body.version, "promote")
        try:
            state.registry.set_alias(name, alias, body.version, actor=p.name)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except RegistryError as e:  # Conflict or no-op promote
            raise HTTPException(409, str(e)) from e
        finally:
            state.cache.invalidate_alias(name, alias)
        return {"model_name": name, "alias": alias, "version": body.version}

    @app.post("/models/{name}/aliases/{alias}/rollback", tags=["registry"])
    def rollback(name: str, alias: str, p: Annotated[Principal, Depends(admin)]) -> dict[str, Any]:
        _check_alias(alias)
        try:
            current, target = state.registry.rollback_target(name, alias)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except RegistryError as e:
            raise HTTPException(409, str(e)) from e
        _preload(name, target, "roll back")
        try:
            version = state.registry.rollback(name, alias, actor=p.name, expected_current=current)
        except Conflict as e:
            raise HTTPException(409, str(e)) from e
        finally:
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
        if not errors:
            errors = served.model.check(items)  # version-specific (e.g. unseen categories)
        if errors:
            M.PREDICTION_ERRORS.labels(served.info.model_name, "validation").inc()
            raise HTTPException(422, errors)
        return items

    def _run(
        request: Request, served: Served, raw: list[dict[str, Any]], explain: bool, p: Principal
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
            except Exception as e:
                M.PREDICTION_ERRORS.labels(info.model_name, "internal").inc()
                _log(served, p, items, [], start, "error", type(e).__name__)
                log.exception("prediction failed")
                raise HTTPException(500, "prediction failed") from e
        elapsed = time.perf_counter() - start
        M.INFERENCE_LATENCY.labels(info.model_name, str(info.version)).observe(elapsed)
        M.PREDICTIONS.labels(info.model_name, str(info.version)).inc(len(items))
        for value in served.model.numeric_outputs(outputs):
            M.PREDICTION_VALUE.labels(info.model_name).observe(value)
        _log(served, p, items, outputs, start, "ok", None)
        return outputs, request.state.request_id

    def _log(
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
        if settings.serverless:
            state.log_writer.write_now(row)
        else:
            state.log_writer.submit(row)

    @app.post("/models/{name}/versions/{ref}/predict", tags=["predict"])
    def predict(
        name: str,
        ref: str,
        request: Request,
        p: Annotated[Principal, Depends(principal)],
        payload: Annotated[dict[str, Any], Body(description="One item; see /models/{name}/schema")],
        explain: bool = False,
    ) -> dict[str, Any]:
        rate_limit(p, 1, request)
        served = resolve(name, ref)
        outputs, rid = _run(request, served, [payload], explain, p)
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
        p: Annotated[Principal, Depends(principal)],
        explain: bool = False,
    ) -> dict[str, Any]:
        if len(body.items) > settings.max_batch_size:
            raise HTTPException(413, f"batch too large (max {settings.max_batch_size})")
        rate_limit(p, max(1.0, len(body.items) / 10), request)  # batches cost 1 token per 10 items
        served = resolve(name, ref)
        outputs, rid = _run(request, served, body.items, explain, p)
        return {
            "model_name": name,
            "version": served.info.version,
            "request_id": rid,
            "predictions": [o.model_dump(exclude_none=True) for o in outputs],
        }

    # ---------------- monitoring ----------------
    @app.get("/monitoring/summary", tags=["monitoring"])
    def monitoring_summary(
        p: Annotated[Principal, Depends(principal)],
        hours: Annotated[int, Query(ge=1, le=MAX_SUMMARY_HOURS)] = 24,
    ) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(hours=hours)
        with state.db.session() as s:
            rows = s.execute(
                select(
                    PredictionLog.model_name,
                    PredictionLog.version,
                    PredictionLog.status,
                    func.count(),
                    func.sum(PredictionLog.n_items),
                    func.sum(PredictionLog.latency_ms),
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
        for model_name, version, status, n_req, n_items, sum_ms, max_ms in rows:
            m = per_model.setdefault(
                model_name, {"requests": 0, "errors": 0, "items": 0, "versions": {}}
            )
            m["requests"] += n_req
            m["items"] += int(n_items or 0)
            if status == "error":
                m["errors"] += n_req
            # Accumulate across status groups (ok + error) instead of overwriting.
            vv = m["versions"].setdefault(
                str(version), {"requests": 0, "_sum_ms": 0.0, "max_latency_ms": 0.0}
            )
            vv["requests"] += n_req
            vv["_sum_ms"] += float(sum_ms or 0.0)
            vv["max_latency_ms"] = round(max(vv["max_latency_ms"], float(max_ms or 0.0)), 2)
        for name, m in per_model.items():
            for vv in m["versions"].values():
                vv["avg_latency_ms"] = round(vv.pop("_sum_ms") / vv["requests"], 2)
            m["error_rate"] = round(m["errors"] / m["requests"], 4) if m["requests"] else 0.0
            lat = sorted(latencies.get(name, []))
            if lat:
                m["p50_latency_ms"] = round(lat[len(lat) // 2], 2)
                m["p95_latency_ms"] = round(lat[min(len(lat) - 1, int(len(lat) * 0.95))], 2)
            m["recent_outputs"] = values.get(name, [])[:200]
        return {"window_hours": hours, "models": per_model}

    @app.get("/models/{name}/drift", tags=["monitoring"])
    def latest_drift(name: str, p: Annotated[Principal, Depends(principal)]) -> dict[str, Any]:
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

    # ---------------- jobs (admin / Vercel Cron) ----------------
    def _drift_all(hours: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for m in state.registry.list_models():
            if "production" not in m["aliases"]:
                continue
            r = run_drift_check(state.db, state.registry, m["name"], hours)
            out[m["name"]] = {"n_samples": r.n_samples, "drifted": r.drifted,
                              "features_scored": len(r.features)}  # fmt: skip
        return out

    @app.post("/admin/drift/{name}", tags=["jobs"])
    def run_drift(
        name: str,
        p: Annotated[Principal, Depends(admin)],
        hours: Annotated[int, Query(ge=1, le=MAX_SUMMARY_HOURS)] = 24,
    ) -> dict[str, Any]:
        """On-demand drift check for one model's production version (admin only)."""
        require_model(name)
        try:
            r = run_drift_check(state.db, state.registry, name, hours)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        return {"model_name": name, "version": r.version, "n_samples": r.n_samples,
                "drifted": r.drifted, "features": r.features}  # fmt: skip

    @app.get("/cron/daily", tags=["jobs"], include_in_schema=False)
    def cron_daily(authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        """Vercel Cron (GET, `Authorization: Bearer $CRON_SECRET`): drift checks for every
        production model, prediction-log retention, and stale rate-limit bucket cleanup."""
        secret = settings.cron_secret
        bearer = (authorization or "").removeprefix("Bearer ").strip()
        if not (secret and bearer and hmac.compare_digest(bearer, secret)):
            raise HTTPException(401, "cron secret required")
        cutoff = datetime.now(UTC) - timedelta(days=settings.log_retention_days)
        with state.db.session() as s:
            pruned = s.execute(delete(PredictionLog).where(PredictionLog.created_at < cutoff))
        buckets = state.limiter.prune() if isinstance(state.limiter, DatabaseRateLimiter) else 0
        return {
            "drift": _drift_all(24),
            "prediction_logs_pruned": int(getattr(pruned, "rowcount", 0) or 0),
            "rate_limit_buckets_pruned": buckets,
        }

    return app


__all__ = ["Database", "create_app"]
