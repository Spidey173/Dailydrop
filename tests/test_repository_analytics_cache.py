"""
Tests for shared Redis analytics caching in repositories/analytics_repository.py:
- Cache miss followed by cache hit (second call does not hit DB)
- TTL set on Redis key from Config.ANALYTICS_CACHE_TTL
- Redis-down fallback logs a warning and computes normally
- clear_analytics_cache invalidates the Redis key
"""

from contextlib import contextmanager
from decimal import Decimal
import logging

from core.cache_codec import analytics_cache_key
from core.config import Config
from repositories import analytics_repository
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


def _patch_fake_db(monkeypatch):
    """Patch analytics_repository DB calls with a deterministic counter-backed fake cursor."""
    db_calls = {"count": 0}

    class _FakeCursor:
        def __init__(self):
            self._last_sql = ""

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            self._last_sql = sql

        def fetchone(self):
            return {
                "total_orders": 2,
                "total_users": 3,
                "total_products": 10,
                "total_contacts": 1,
                "total_revenue": Decimal("500.00"),
                "sales_rows": [],
                "hourly_rows": [],
                "category_rows": [{"category": "Grocery", "cat_revenue": 500.0}],
            }

        def fetchall(self):
            if "sla_pct" in self._last_sql:
                return [
                    {
                        "city": "Bangalore",
                        "orders": 2,
                        "aov": Decimal("250.00"),
                        "avg_duration": Decimal("7.20"),
                        "sla_pct": Decimal("100.0"),
                    }
                ]
            return []

    class _FakeConn:
        def cursor(self, cursor_factory=None):
            return _FakeCursor()

    @contextmanager
    def _fake_get_db_connection():
        db_calls["count"] += 1
        yield _FakeConn()

    monkeypatch.setattr(analytics_repository, "get_db_connection", _fake_get_db_connection)
    monkeypatch.setattr(analytics_repository, "get_all_products", lambda: [])
    monkeypatch.setattr(analytics_repository, "_get_fallback_rfm_customers", lambda: [])
    return db_calls


def test_repository_analytics_cache_miss_then_hit_and_ttl(monkeypatch):
    """First call hits DB and caches with TTL; second call hits Redis and preserves Decimal values."""
    client = _ensure_redis_client(monkeypatch)
    key = analytics_cache_key("repo_unified", days=30)
    client.delete(key)

    db_calls = _patch_fake_db(monkeypatch)

    # 1. Cache miss -> queries DB and writes to Redis
    first = analytics_repository.get_unified_analytics(days=30)
    assert db_calls["count"] == 1
    assert first["stats"]["total_orders"] == 2
    assert first["stats"]["total_revenue"] == 500.0
    assert first["city_sla"][0]["aov"] == Decimal("250.00")

    ttl = client.ttl(key)
    assert 0 < ttl <= Config.ANALYTICS_CACHE_TTL

    # 2. Cache hit -> does NOT hit DB again and preserves Decimal type
    second = analytics_repository.get_unified_analytics(days=30)
    assert db_calls["count"] == 1
    assert second == first
    assert isinstance(second["city_sla"][0]["aov"], Decimal)

    # 3. clear_analytics_cache invalidates the Redis key
    analytics_repository.clear_analytics_cache()
    assert client.get(key) is None


def test_repository_analytics_cache_redis_down_fallback(monkeypatch, caplog):
    """When Redis is unavailable or raises, get_unified_analytics logs a warning and computes from DB."""
    db_calls = _patch_fake_db(monkeypatch)

    # Case 1: RedisService.get_client() returns None
    monkeypatch.setattr(RedisService, "get_client", classmethod(lambda cls: None))
    with caplog.at_level(logging.WARNING, logger="dailydrop.repositories.analytics"):
        result = analytics_repository.get_unified_analytics(days=30)
    assert db_calls["count"] == 1
    assert result["stats"]["total_orders"] == 2
    assert "Redis unavailable" in caplog.text

    # Case 2: Redis client raises ConnectionError
    class _BrokenRedis:
        def get(self, key):
            raise ConnectionError("Redis down")

        def set(self, key, value, ex=None):
            raise ConnectionError("Redis down")

    caplog.clear()
    monkeypatch.setattr(RedisService, "get_client", classmethod(lambda cls: _BrokenRedis()))
    with caplog.at_level(logging.WARNING, logger="dailydrop.repositories.analytics"):
        result2 = analytics_repository.get_unified_analytics(days=30)
    assert db_calls["count"] == 2
    assert result2["stats"]["total_orders"] == 2
    assert "Redis read failed" in caplog.text
