"""Pydantic v2 Settings configuration for DailyDrop FastAPI backend."""

from __future__ import annotations

from functools import lru_cache
import secrets
from typing import List, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_EPHEMERAL_DEV_KEY = secrets.token_hex(32)


def is_weak_key(value: str) -> bool:
    cleaned = (value or "").strip()
    return len(cleaned) < 32 or len(set(cleaned)) < 8


def sanitize_redis_url(raw_url: Optional[str]) -> str:
    return (raw_url or "redis://localhost:6379/0").strip().strip("'\"")


def to_async_postgres_url(url: str) -> str:
    for prefix in ("postgresql+psycopg2://", "postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


def to_sync_postgres_url(url: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix) :]
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_ENV: str = "development"
    APP_NAME: str = "DailyDrop API"
    APP_VERSION: str = "1.0.0"
    DEBUG: Optional[bool] = None
    TESTING: bool = False
    PORT: int = 8000
    SECRET_KEY: str = ""
    JWT_SECRET_KEY: Optional[str] = None
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    SESSION_COOKIE_SECURE: bool = False
    CSRF_ENABLED: bool = True
    CORS_ORIGINS: str = "http://localhost:8000"
    DATABASE_URL: str = ""
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    DB_ECHO: bool = False
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_SOCKET_TIMEOUT: float = 1.0
    CACHE_CATALOG_TTL: int = 600
    ANALYTICS_CACHE_TTL: int = 120
    IDEMPOTENCY_TTL: int = 86400
    RATE_LIMIT_ENABLED: bool = True
    UPLOAD_FOLDER: str = "static/uploads"
    MAX_FILE_SIZE: int = 5 * 1024 * 1024
    DISABLE_FILE_UPLOADS: bool = False
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""
    DEMO_PAYMENTS: bool = False
    OTEL_ENABLED: bool = False
    OTEL_SERVICE_NAME: str = "dailydrop-api"
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    METRICS_TOKEN: str = ""

    @model_validator(mode="after")
    def _populate_defaults(self) -> "Settings":
        if not self.is_production and not self.SECRET_KEY:
            self.SECRET_KEY = _EPHEMERAL_DEV_KEY
        return self

    @property
    def env(self) -> str:
        return (self.APP_ENV or "development").strip().lower()

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_testing(self) -> bool:
        return self.TESTING or self.env == "testing"

    @property
    def is_debug(self) -> bool:
        return self.DEBUG if self.DEBUG is not None else self.env == "development"

    @property
    def jwt_signing_key(self) -> str:
        return (self.JWT_SECRET_KEY or self.SECRET_KEY or "").strip()

    @property
    def clean_redis_url(self) -> str:
        return sanitize_redis_url(self.REDIS_URL)

    @property
    def async_database_url(self) -> str:
        return to_async_postgres_url(self.DATABASE_URL)

    @property
    def sync_database_url(self) -> str:
        return to_sync_postgres_url(self.DATABASE_URL)

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    def validate_startup(self) -> bool:
        if self.is_testing:
            return True
        if self.JWT_ALGORITHM not in {"HS256", "HS384", "HS512"}:
            raise ValueError(f"Unsupported JWT_ALGORITHM '{self.JWT_ALGORITHM}'.")
        if self.is_production:
            if is_weak_key(self.SECRET_KEY) or is_weak_key(self.jwt_signing_key):
                raise ValueError(
                    "Production requires strong SECRET_KEY and JWT_SECRET_KEY (>= 32 chars)."
                )
            if not self.DATABASE_URL:
                raise ValueError("Production requires DATABASE_URL.")
            if not self.clean_redis_url.startswith(("redis://", "rediss://")):
                raise ValueError("Production requires a valid REDIS_URL.")
            if not self.RAZORPAY_WEBHOOK_SECRET.strip():
                raise ValueError("Production requires RAZORPAY_WEBHOOK_SECRET.")
            if (
                self.RAZORPAY_KEY_SECRET
                and self.RAZORPAY_WEBHOOK_SECRET.strip() == self.RAZORPAY_KEY_SECRET.strip()
            ):
                raise ValueError(
                    "RAZORPAY_WEBHOOK_SECRET must be distinct from RAZORPAY_KEY_SECRET."
                )
            if self.DEMO_PAYMENTS:
                raise ValueError("DEMO_PAYMENTS must be false in production.")
        return True


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
