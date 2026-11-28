"""Runtime configuration (12-factor: everything comes from env vars / .env)."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MODELHUB_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://modelhub:modelhub@localhost:5432/modelhub"
    artifact_root: Path = Path("artifacts")

    # Comma-separated bootstrap keys, format "name:secret:role" (role = admin|predict).
    # Keys are hashed before being stored; the plaintext is never persisted.
    bootstrap_api_keys: str = ""
    auth_disabled: bool = False

    rate_limit_per_minute: int = 120
    rate_limit_burst: int = 30
    max_batch_size: int = 256
    alias_cache_seconds: float = 5.0
    # Keyed hashing of API keys; must be the same for the API and the CLI. Keep it out of
    # the database (env var / secret store) so a leaked api_keys table can't be cracked.
    key_pepper: str = "modelhub-dev-pepper-change-me"
    key_cache_seconds: float = 30.0  # max time a revoked/rotated key keeps working
    # /metrics requires `Authorization: Bearer <metrics_token>`, or an admin API key.
    metrics_token: str | None = None
    prediction_log_queue_size: int = 1000
    db_connect_timeout_seconds: int = 3
    db_pool_timeout_seconds: int = 5

    # Aliases whose models are loaded eagerly at startup (warm cache => no first-request penalty).
    preload_aliases: list[str] = Field(default_factory=lambda: ["production"])
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    log_predictions: bool = True
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "modelhub-api"


@lru_cache
def get_settings() -> Settings:
    return Settings()
