"""Redis-backed async rate limiting dependency with in-memory fallback."""

from __future__ import annotations

import asyncio
from collections import defaultdict
import time
from typing import Callable, Dict, List

from fastapi import Request

from app.core.config import get_settings
from app.core.exceptions import RateLimitError
from app.integrations.redis import redis_manager

_MEMORY_LOCK = asyncio.Lock()
_MEMORY_BUCKETS: Dict[str, List[float]] = defaultdict(list)


def clear_memory_rate_limits() -> None:
    _MEMORY_BUCKETS.clear()


def rate_limit(max_requests: int, window_seconds: int, scope: str) -> Callable:
    """FastAPI dependency factory enforcing per-IP rate limits on sensitive endpoints."""

    async def _dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.RATE_LIMIT_ENABLED or settings.is_testing:
            return

        client_ip = request.client.host if request.client else "unknown"
        key = f"rl:{scope}:{client_ip}"
        client = redis_manager.client

        if client is not None:
            try:
                pipe = client.pipeline()
                pipe.incr(key)
                pipe.expire(key, window_seconds)
                count, _ = await pipe.execute()
                if int(count) > max_requests:
                    raise RateLimitError(
                        f"Too many requests. Please wait {window_seconds} seconds and try again."
                    )
                return
            except RateLimitError:
                raise
            except Exception:
                pass

        # In-memory sliding window fallback
        now = time.time()
        cutoff = now - window_seconds
        async with _MEMORY_LOCK:
            timestamps = [t for t in _MEMORY_BUCKETS[key] if t > cutoff]
            if len(timestamps) >= max_requests:
                _MEMORY_BUCKETS[key] = timestamps
                raise RateLimitError(
                    f"Too many requests. Please wait {window_seconds} seconds and try again."
                )
            timestamps.append(now)
            _MEMORY_BUCKETS[key] = timestamps

    return _dependency
