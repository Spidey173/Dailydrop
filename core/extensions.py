"""
Flask extensions initialized independently to prevent circular imports.
"""

import os
import logging
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from core.config import sanitize_redis_url

logger = logging.getLogger(__name__)

csrf = CSRFProtect()


def _get_limiter_storage() -> str:
    """
    Determine the storage backend for Flask-Limiter.
    Uses Redis in development and production (failing fast if misconfigured);
    uses memory:// only when FLASK_ENV == 'testing'.
    """
    flask_env = os.getenv("FLASK_ENV", "development").lower()
    if flask_env == "testing":
        return "memory://"

    raw_uri = os.getenv("RATELIMIT_STORAGE_URI") or os.getenv("REDIS_URL") or "redis://127.0.0.1:6379/0"
    clean = sanitize_redis_url(raw_uri)
    if not clean.startswith(("redis://", "rediss://")):
        raise ValueError(
            f"Invalid rate limiter storage URI '{clean}'. Redis (redis:// or rediss://) is required outside testing."
        )
    return clean


_is_testing = os.getenv("FLASK_ENV", "development").lower() == "testing"

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri=_get_limiter_storage(),
    in_memory_fallback_enabled=False,
    swallow_errors=_is_testing,
)
