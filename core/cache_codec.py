"""
Shared Redis analytics cache and explicit JSON codec helpers.
Supports round-tripping Decimal, datetime, date, and tuple values without pickle.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import logging
from typing import Any, Optional

from core.config import Config
from services.redis_service import RedisService

_default_logger = logging.getLogger(__name__)


def encode_cache_value(obj: Any) -> Any:
    """Convert Decimal, datetime, date, and tuple values into JSON-safe tagged dicts."""
    if isinstance(obj, Decimal):
        return {"__type__": "decimal", "value": str(obj)}
    if isinstance(obj, datetime):
        return {"__type__": "datetime", "value": obj.isoformat()}
    if isinstance(obj, date):
        return {"__type__": "date", "value": obj.isoformat()}
    if isinstance(obj, tuple):
        return {"__type__": "tuple", "value": [encode_cache_value(v) for v in obj]}
    if isinstance(obj, list):
        return [encode_cache_value(v) for v in obj]
    if isinstance(obj, dict):
        return {str(k): encode_cache_value(v) for k, v in obj.items()}
    return obj


def decode_cache_value(obj: Any) -> Any:
    """Restore tagged Decimal, datetime, date, and tuple values after JSON decoding."""
    if isinstance(obj, list):
        return [decode_cache_value(v) for v in obj]
    if isinstance(obj, dict):
        if set(obj.keys()) == {"__type__", "value"}:
            kind = obj["__type__"]
            val = obj["value"]
            if kind == "decimal":
                return Decimal(val)
            if kind == "datetime":
                return datetime.fromisoformat(val)
            if kind == "date":
                return date.fromisoformat(val)
            if kind == "tuple":
                return tuple(decode_cache_value(v) for v in val)
        return {k: decode_cache_value(v) for k, v in obj.items()}
    return obj


def analytics_cache_key(name: str, **params: Any) -> str:
    """Build a namespaced Redis key for analytics responses."""
    if not params:
        return f"analytics:{name}"
    suffix = ":".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    return f"analytics:{name}:{suffix}"


def get_cached_analytics(key: str, log: Optional[logging.Logger] = None) -> Optional[Any]:
    """Fetch and deserialize a cached analytics payload from Redis, returning None on miss or error."""
    active_logger = log or _default_logger
    try:
        client = RedisService.get_client()
    except Exception as e:
        active_logger.warning(f"Redis unavailable while reading analytics cache ({key}): {e}")
        return None

    if client is None:
        active_logger.warning(f"Redis unavailable; bypassing analytics cache read for {key}.")
        return None

    try:
        raw = client.get(key)
    except Exception as e:
        active_logger.warning(f"Redis read failed for analytics key {key}: {e}")
        return None

    if raw is None:
        return None

    try:
        decoded = json.loads(raw)
        return decode_cache_value(decoded)
    except (ValueError, TypeError, InvalidOperation) as e:
        active_logger.warning(f"Corrupt analytics cache value for {key}; recomputing: {e}")
        return None


def set_cached_analytics(key: str, value: Any, log: Optional[logging.Logger] = None) -> None:
    """Serialize and store an analytics payload in Redis with configured TTL."""
    active_logger = log or _default_logger
    try:
        client = RedisService.get_client()
    except Exception as e:
        active_logger.warning(f"Redis unavailable while writing analytics cache ({key}): {e}")
        return

    if client is None:
        return

    ttl = int(getattr(Config, "ANALYTICS_CACHE_TTL", 120))
    try:
        serialized = json.dumps(encode_cache_value(value))
        client.set(key, serialized, ex=ttl)
    except Exception as e:
        active_logger.warning(f"Redis write failed for analytics key {key}: {e}")


def invalidate_analytics_cache(log: Optional[logging.Logger] = None) -> None:
    """Invalidate all analytics:* keys in Redis when orders or related data change."""
    active_logger = log or _default_logger
    try:
        client = RedisService.get_client()
        if client is None:
            return
        keys = list(client.scan_iter(match="analytics:*"))
        if keys:
            client.delete(*keys)
    except Exception as e:
        active_logger.warning(f"Failed to invalidate analytics keys in Redis: {e}")
