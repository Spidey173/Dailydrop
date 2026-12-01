"""
Tests for shared Redis analytics caching in OrderService:
- Cache miss followed by cache hit (second call does not hit DB/repository)
- TTL set on cached Redis key from Config.ANALYTICS_CACHE_TTL
- Explicit JSON round-trip for Decimal, datetime, date, and tuple values
- Graceful fallback when Redis is unavailable or raises an error
- Graceful fallback when cached Redis value is corrupt JSON
"""

from datetime import date, datetime, timezone
from decimal import Decimal
import logging

from core.config import Config
from services import order_service
from services.order_service import OrderService, _analytics_cache_key
from services.redis_service import RedisService


class _InMemoryRedisStub:
    """Minimal Redis stub used only if no Redis server is available in standalone unit runs."""

    def __init__(self):
        self.store = {}
        self.ttls = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key] = value
        self.ttls[key] = ex if ex is not None else -1
        return True

    def ttl(self, key):
        return self.ttls.get(key, -2)

    def delete(self, *keys):
        for k in keys:
            self.store.pop(k, None)
            self.ttls.pop(k, None)
        return len(keys)

    def scan_iter(self, match=None):
        prefix = (match or "").rstrip("*")
        return [k for k in list(self.store.keys()) if k.startswith(prefix)]


def _ensure_redis_client(monkeypatch):
    client = RedisService.get_client()
    if client is None:
        client = _InMemoryRedisStub()
        monkeypatch.setattr(RedisService, "get_client", classmethod(lambda cls: client))
    return client


def test_analytics_cache_miss_then_hit_and_ttl(monkeypatch):
    """First call computes and caches with TTL; second call hits Redis without calling repository."""
    client = _ensure_redis_client(monkeypatch)
    key = _analytics_cache_key("unified", days=30)
    client.delete(key)

    sample_payload = {
        "stats": {"total_orders": 5, "total_revenue": Decimal("1234.50")},
        "generated_at": datetime(2026, 12, 1, 10, 30, 0, tzinfo=timezone.utc),
        "report_date": date(2026, 12, 1),
        "bounds": (1, 30),
    }

    calls = {"count": 0}

    def fake_get_unified_analytics(days=30):
        calls["count"] += 1
        return sample_payload

    monkeypatch.setattr(order_service, "get_unified_analytics", fake_get_unified_analytics)

    # 1. Cache miss -> computes and stores in Redis
    first = OrderService.get_analytics(days=30)
    assert calls["count"] == 1
    assert first == sample_payload

    # TTL must be set on the Redis key matching Config.ANALYTICS_CACHE_TTL
    ttl = client.ttl(key)
    assert 0 < ttl <= Config.ANALYTICS_CACHE_TTL

    # 2. Cache hit -> does NOT call get_unified_analytics again, and preserves exact types
    second = OrderService.get_analytics(days=30)
    assert calls["count"] == 1
    assert second == sample_payload
    assert isinstance(second["stats"]["total_revenue"], Decimal)
    assert isinstance(second["generated_at"], datetime)
    assert isinstance(second["report_date"], date)
    assert isinstance(second["bounds"], tuple)


def test_analytics_cache_redis_down_fallback(monkeypatch, caplog):
    """When Redis is unavailable or raises, OrderService logs a warning and computes normally."""
    expected = {"stats": {"total_orders": 3, "total_revenue": 450.0}}
    monkeypatch.setattr(order_service, "get_unified_analytics", lambda days=30: expected)

    # Case 1: RedisService.get_client() returns None
    monkeypatch.setattr(RedisService, "get_client", classmethod(lambda cls: None))
    with caplog.at_level(logging.WARNING, logger="services.order_service"):
        result = OrderService.get_analytics(days=30)
    assert result == expected
    assert "Redis unavailable" in caplog.text

    # Case 2: Redis client raises ConnectionError on get/set
    class _BrokenRedis:
        def get(self, key):
            raise ConnectionError("Redis connection refused")

        def set(self, key, value, ex=None):
            raise ConnectionError("Redis connection refused")

    caplog.clear()
    monkeypatch.setattr(RedisService, "get_client", classmethod(lambda cls: _BrokenRedis()))
    with caplog.at_level(logging.WARNING, logger="services.order_service"):
        result2 = OrderService.get_analytics(days=30)
    assert result2 == expected
    assert "Redis read failed" in caplog.text


def test_analytics_cache_corrupt_value_falls_back_to_recompute(monkeypatch, caplog):
    """A corrupt non-JSON value in Redis triggers a warning and falls back to recomputing."""
    client = _ensure_redis_client(monkeypatch)
    key = _analytics_cache_key("unified", days=30)
    client.set(key, "{not valid json!!!", ex=60)

    expected = {"stats": {"total_orders": 7, "total_revenue": Decimal("999.95")}}
    calls = {"count": 0}

    def fake_get_unified_analytics(days=30):
        calls["count"] += 1
        return expected

    monkeypatch.setattr(order_service, "get_unified_analytics", fake_get_unified_analytics)

    with caplog.at_level(logging.WARNING, logger="services.order_service"):
        result = OrderService.get_analytics(days=30)

    assert calls["count"] == 1
    assert result == expected
    assert "Corrupt analytics cache value" in caplog.text

    # Subsequent call should now hit the freshly written valid cache entry
    second = OrderService.get_analytics(days=30)
    assert calls["count"] == 1
    assert second == expected
