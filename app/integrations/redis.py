"""
Asynchronous Redis integration for DailyDrop.

Preserves:
- Atomic Lua scripts (`_LUA_DECREMENT_STOCK`, `_LUA_ROLLBACK_STOCK`) for sub-millisecond
  flash-sale inventory reservation and rollback.
- Catalog & analytics cache-aside helpers.
- Traffic pulse counter and health check (`ping`).
- Clean lifespan initialization and shutdown.
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any, Dict, Optional, Tuple

from redis.asyncio import ConnectionPool, Redis

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# Atomic stock decrement Lua script:
# Returns:
#   1  -> Decrement successful
#   0  -> Insufficient stock (out of stock)
#  -1  -> Key does not exist in Redis (requires hydration from DB)
_LUA_DECREMENT_STOCK = """
local current = redis.call('get', KEYS[1])
if not current then
    return -1
end
local stock = tonumber(current)
local qty = tonumber(ARGV[1])
if stock >= qty then
    redis.call('decrby', KEYS[1], qty)
    return 1
else
    return 0
end
"""

# Atomic stock rollback / release Lua script:
_LUA_ROLLBACK_STOCK = """
local exists = redis.call('exists', KEYS[1])
if exists == 1 then
    redis.call('incrby', KEYS[1], ARGV[1])
    return 1
end
return 0
"""


async def _ping_client(client: Redis) -> bool:
    """Ping an async Redis client regardless of sync/async stub union typing."""
    ping_res = client.ping()
    if inspect.isawaitable(ping_res):
        return bool(await ping_res)
    return bool(ping_res)


class AsyncRedisManager:
    """Manages an async Redis connection pool, Lua scripts, and cache helpers."""

    def __init__(self) -> None:
        self._pool: Optional[ConnectionPool] = None
        self._client: Optional[Redis] = None
        self._decr_script: Any = None
        self._rollback_script: Any = None

    @property
    def client(self) -> Optional[Redis]:
        return self._client

    async def init(self, settings: Optional[Settings] = None) -> Optional[Redis]:
        """Initialize the async Redis client and register Lua scripts."""
        cfg = settings or get_settings()
        redis_url = cfg.clean_redis_url
        if not redis_url:
            return None

        if self._client is not None:
            return self._client

        try:
            self._pool = ConnectionPool.from_url(
                redis_url,
                socket_timeout=cfg.REDIS_SOCKET_TIMEOUT,
                socket_connect_timeout=cfg.REDIS_SOCKET_TIMEOUT,
                max_connections=30,
                decode_responses=True,
            )
            client = Redis(connection_pool=self._pool)
            await _ping_client(client)
            self._decr_script = client.register_script(_LUA_DECREMENT_STOCK)
            self._rollback_script = client.register_script(_LUA_ROLLBACK_STOCK)
            self._client = client
            logger.info("Connected to async Redis successfully.")
            return self._client
        except Exception as exc:
            logger.warning("Async Redis unavailable during init (%s).", exc)
            await self.close()
            return None

    async def close(self) -> None:
        """Close the async Redis client and disconnect its pool."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:
                logger.debug("Error closing async Redis client: %s", exc)
            self._client = None
            self._decr_script = None
            self._rollback_script = None
        if self._pool is not None:
            try:
                await self._pool.disconnect()
            except Exception as exc:
                logger.debug("Error disconnecting async Redis pool: %s", exc)
            self._pool = None

    async def ping(self) -> bool:
        """Check live connectivity to Redis."""
        if self._client is None:
            return False
        try:
            return await _ping_client(self._client)
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Flash-Sale Atomic Inventory Lua Scripts
    # ------------------------------------------------------------------

    @staticmethod
    def stock_key(product_id: int) -> str:
        return f"stock:product:{product_id}"

    async def set_stock(self, product_id: int, stock: int, ttl: int = 86400) -> bool:
        if self._client is None:
            return False
        try:
            await self._client.set(self.stock_key(product_id), int(stock), ex=ttl)
            return True
        except Exception as exc:
            logger.warning("Redis set_stock failed for product %s: %s", product_id, exc)
            return False

    async def get_stock(self, product_id: int) -> Optional[int]:
        if self._client is None:
            return None
        try:
            val = await self._client.get(self.stock_key(product_id))
            return int(val) if val is not None else None
        except Exception as exc:
            logger.warning("Redis get_stock failed for product %s: %s", product_id, exc)
            return None

    async def atomic_decrement_stock(
        self, product_id: int, quantity: int, fallback_db_stock: Optional[int] = None
    ) -> Tuple[bool, str, int]:
        """
        Execute sub-millisecond atomic inventory decrement via Lua script.
        Returns (success, message, remaining_stock).
        """
        if self._client is None or self._decr_script is None:
            return True, "Redis bypassed", -1

        key = self.stock_key(product_id)
        try:
            result = await self._decr_script(keys=[key], args=[quantity])

            if result == -1:
                if fallback_db_stock is not None:
                    await self._client.set(key, int(fallback_db_stock), nx=True, ex=86400)
                    result = await self._decr_script(keys=[key], args=[quantity])
                else:
                    return True, "Cache miss; deferred to DB", -1

            current = await self._client.get(key)
            rem = int(current) if current is not None else 0
            if result == 1:
                return True, "Stock decremented successfully", rem
            return False, f"Insufficient stock. Only {rem} left.", rem
        except Exception as exc:
            logger.warning("Redis atomic_decrement_stock error for product %s: %s", product_id, exc)
            return True, "Redis error; fell back to DB lock", -1

    async def atomic_rollback_stock(self, product_id: int, quantity: int) -> bool:
        """Atomically restore/release stock on failed transactions or cancellation."""
        if self._client is None or self._rollback_script is None:
            return False
        key = self.stock_key(product_id)
        try:
            await self._rollback_script(keys=[key], args=[quantity])
            return True
        except Exception as exc:
            logger.warning("Redis rollback stock error for product %s: %s", product_id, exc)
            return False

    # ------------------------------------------------------------------
    # Cache-Aside & Telemetry Helpers
    # ------------------------------------------------------------------

    async def get_json(self, key: str) -> Optional[Any]:
        if self._client is None:
            return None
        try:
            raw = await self._client.get(key)
            return json.loads(raw) if raw else None
        except Exception as exc:
            logger.debug("Redis get_json miss/error for %s: %s", key, exc)
            return None

    async def set_json(self, key: str, value: Any, ttl: Optional[int] = None) -> bool:
        if self._client is None:
            return False
        ttl_val = ttl if ttl is not None else get_settings().CACHE_CATALOG_TTL
        try:
            await self._client.set(key, json.dumps(value, default=str), ex=ttl_val)
            return True
        except Exception as exc:
            logger.warning("Redis set_json failed for %s: %s", key, exc)
            return False

    async def delete(self, *keys: str) -> bool:
        if self._client is None or not keys:
            return False
        try:
            await self._client.delete(*keys)
            return True
        except Exception as exc:
            logger.warning("Redis delete failed for %s: %s", keys, exc)
            return False

    async def invalidate_catalog(self, product_id: Optional[int] = None) -> None:
        keys = ["catalog:all_products", "catalog:categories"]
        if product_id is not None:
            keys.append(f"catalog:product:{product_id}")
        await self.delete(*keys)

    async def invalidate_analytics(self) -> None:
        await self.delete(
            "analytics:overview",
            "analytics:inventory_health",
            "analytics:top_products",
            "analytics:customer_metrics",
        )

    async def record_traffic_pulse(self, bucket_key: str, ttl: int = 120) -> None:
        if self._client is None:
            return
        try:
            pipe = self._client.pipeline()
            pipe.incr(bucket_key)
            pipe.expire(bucket_key, ttl)
            await pipe.execute()
        except Exception:
            pass

    async def publish_stream_event(
        self, stream: str, fields: Dict[str, Any], *, maxlen: int = 10000
    ) -> Optional[str]:
        """Publish an outbox domain event to a bounded Redis Stream for async consumers."""
        if self._client is None:
            return None
        safe_fields: Dict[Any, Any] = {}
        for k, v in fields.items():
            if isinstance(v, (dict, list)):
                safe_fields[str(k)] = json.dumps(v, default=str)
            else:
                safe_fields[str(k)] = str(v)
        try:
            entry_id = await self._client.xadd(stream, safe_fields, maxlen=maxlen, approximate=True)
            return str(entry_id)
        except Exception as exc:
            logger.warning("Redis stream publish failed for %s: %s", stream, exc)
            return None


redis_manager = AsyncRedisManager()
