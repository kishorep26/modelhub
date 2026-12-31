"""Runtime configuration (12-factor: everything comes from env vars / .env)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Accept the `postgres://` / `postgresql://` URLs that Neon and the Vercel integration
    hand out and select the psycopg 3 driver. psycopg is libpq-based, so `sslmode`,
    `channel_binding` etc. are passed through unchanged. Other URLs (sqlite) are untouched."""
    parts = urlsplit(url.strip())
    if parts.scheme in ("postgres", "postgresql", "postgresql+psycopg2"):
        parts = parts._replace(scheme="postgresql+psycopg")
    query = urlencode(parse_qsl(parts.query, keep_blank_values=True))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MODELHUB_", env_file=".env", extra="ignore", populate_by_name=True
    )

    env: Literal["dev", "prod"] = "dev"

    # On Vercel + Neon the integration injects DATABASE_URL (pooled, "-pooler" host) and
    # DATABASE_URL_UNPOOLED; both are accepted as fallbacks and normalised to psycopg.
    database_url: str = Field(
        "postgresql+psycopg://modelhub:modelhub@localhost:5432/modelhub",
        validation_alias=AliasChoices("MODELHUB_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL"),
    )
    # DDL (alembic) goes over a direct connection, not through Neon's pgbouncer.
    migration_database_url: str | None = Field(
        None,
        validation_alias=AliasChoices(
            "MODELHUB_MIGRATION_DATABASE_URL", "DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING"
        ),
    )
    # Serverless: no client-side pool kept between invocations; Neon's pooler pools.
    db_null_pool: bool = False
    # Dev/tests create tables on startup; production schemas are managed by alembic only.
    auto_create_schema: bool = True

    # Artifact storage. "vercel_blob" uses a private Vercel Blob store (BLOB_READ_WRITE_TOKEN
    # or BLOB_STORE_ID + OIDC on Vercel); verified bytes are cached under blob_cache_dir.
    # "s3" is any S3-compatible object store (AWS S3, MinIO, R2); credentials come from
    # boto3's default chain. It is what a multi-replica (Kubernetes) deployment uses.
    storage_backend: Literal["local", "vercel_blob", "s3"] = "local"
    artifact_root: Path = Path("artifacts")
    blob_prefix: str = "modelhub"  # key prefix for both object-store backends
    blob_cache_dir: Path = Path("/tmp/modelhub-artifacts")
    s3_bucket: str = ""
    s3_endpoint_url: str | None = None  # e.g. http://minio:9000; unset for AWS S3
    s3_region: str | None = None
    s3_path_style: bool = False  # MinIO needs path-style addressing

    # Serverless mode (Vercel Functions): no lifespan or background threads are relied on.
    # Startup work happens lazily on the first request; prediction logs are written inline.
    serverless: bool = False

    # Comma-separated bootstrap keys, format "name:secret:role" (role = admin|predict).
    # Keys are hashed before being stored; the plaintext is never persisted.
    bootstrap_api_keys: str = ""
    auth_disabled: bool = False

    # Rate limiting. "memory" is per process (fine for one container); "database" keeps the
    # token buckets in Postgres so limits hold across serverless instances.
    rate_limit_backend: Literal["memory", "database"] = "memory"
    rate_limit_per_minute: int = 120
    rate_limit_burst: int = 30
    # Keys allowed to act for many end users (the web app's proxy key). For these, requests
    # are additionally limited per end-user IP, taken from the X-ModelHub-Client-IP header
    # (which only these keys may set) and stored only as a salted hash.
    trusted_proxy_keys: list[str] = Field(default_factory=lambda: ["web"])
    client_rate_limit_per_minute: int = 20
    client_rate_limit_burst: int = 10

    max_batch_size: int = 256
    alias_cache_seconds: float = 5.0
    # Keyed hashing of API keys; must be the same for the API and the CLI. Keep it out of
    # the database (env var / secret store) so a leaked api_keys table can't be cracked.
    key_pepper: str = "modelhub-dev-pepper-change-me"
    key_cache_seconds: float = 30.0  # max time a revoked/rotated key keeps working
    # /metrics requires `Authorization: Bearer <metrics_token>`, or an admin API key.
    metrics_token: str | None = None
    # Vercel Cron sends `Authorization: Bearer $CRON_SECRET` to /cron/* endpoints.
    cron_secret: str | None = Field(
        None, validation_alias=AliasChoices("MODELHUB_CRON_SECRET", "CRON_SECRET")
    )
    prediction_log_queue_size: int = 1000
    log_retention_days: int = 30  # applied by the daily cron (and `modelhub prune-logs`)
    db_connect_timeout_seconds: int = 3
    db_pool_timeout_seconds: int = 5

    # Aliases whose models are loaded eagerly at startup (warm cache => no first-request penalty).
    preload_aliases: list[str] = Field(default_factory=lambda: ["production"])
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    log_predictions: bool = True
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "modelhub-api"

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def _normalize(cls, v: str | None) -> str | None:
        return normalize_database_url(v) if v else v

    @property
    def effective_migration_url(self) -> str:
        return self.migration_database_url or self.database_url

    def check_production(self) -> None:
        """Refuse obviously unsafe production configs at startup."""
        if self.env != "prod":
            return
        problems = []
        if self.key_pepper == "modelhub-dev-pepper-change-me":
            problems.append("MODELHUB_KEY_PEPPER is the development default")
        if self.auth_disabled:
            problems.append("MODELHUB_AUTH_DISABLED must be false")
        if any(":dev-" in spec for spec in self.bootstrap_api_keys.split(",")):
            problems.append("bootstrap API keys still use the dev-* example secrets")
        if problems:
            raise RuntimeError("unsafe production settings: " + "; ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return Settings()
