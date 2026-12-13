"""
Two-Tier Atomic Inventory Reservation Service.

Tier 1: Redis Lua fast-reject (`_LUA_DECREMENT_STOCK`), sorted by product_id.
Tier 2: PostgreSQL atomic `UPDATE products SET stock = stock - :qty WHERE product_id = :pid
        AND stock >= :qty RETURNING stock`, sorted by product_id to prevent deadlocks.

Guarantees:
- Concurrent purchases can NEVER oversell stock.
- Any failure in Tier 2 rolls back all Tier 1 Redis decrements immediately.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Sequence, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InsufficientStockError
from app.integrations.redis import redis_manager
from app.repositories.product_repo import ProductRepository
from app.services.pricing_service import PricedLineItem

logger = logging.getLogger(__name__)


class InventoryService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.product_repo = ProductRepository(session)

    async def reserve_stock(self, items: Sequence[PricedLineItem]) -> Dict[int, int]:
        """
        Atomically reserve stock for all items in sorted product_id order.
        Returns a mapping of {product_id: remaining_stock} from PostgreSQL.
        Must be called inside an active database transaction.
        """
        sorted_items = sorted(items, key=lambda x: x.product_id)
        redis_reserved: List[Tuple[int, int]] = []

        # Tier 1: Redis Lua fast-reject
        for item in sorted_items:
            ok, msg, _rem = await redis_manager.atomic_decrement_stock(
                item.product_id,
                item.quantity,
                fallback_db_stock=item.available_stock,
            )
            if not ok:
                await self._rollback_redis(redis_reserved)
                raise InsufficientStockError(f"{item.product_name}: {msg}")
            redis_reserved.append((item.product_id, item.quantity))

        # Tier 2: PostgreSQL atomic conditional UPDATE (authoritative lock)
        remaining_by_pid: Dict[int, int] = {}
        try:
            for item in sorted_items:
                remaining = await self.product_repo.atomic_decrement_stock(
                    item.product_id, item.quantity
                )
                if remaining is None:
                    raise InsufficientStockError(f"Insufficient stock for '{item.product_name}'.")
                remaining_by_pid[item.product_id] = remaining
        except Exception:
            await self._rollback_redis(redis_reserved)
            raise

        # Do NOT overwrite Redis with set_stock(pid, rem) or invalidate cache here:
        # Tier 1 Lua already decremented Redis atomically, and overwriting from a
        # concurrent transaction before commit risks Redis/Postgres drift and out-of-order clobbering.
        return remaining_by_pid

    async def rollback_redis_stock(self, items: Sequence[PricedLineItem]) -> None:
        """Roll back Redis stock reservations if the caller's DB transaction fails or rolls back."""
        await self._rollback_redis([(item.product_id, item.quantity) for item in items])

    async def invalidate_catalog_cache(self, product_ids: Sequence[int]) -> None:
        """Invalidate catalog caches after the stock-mutating transaction has committed."""
        keys = ["catalog:all_products", "catalog:categories"]
        keys.extend(f"catalog:product:{pid}" for pid in sorted(set(product_ids)))
        await redis_manager.delete(*keys)

    async def restore_stock(self, items: Sequence[Tuple[int, int]]) -> Dict[int, int]:
        """
        Atomically restore stock in PostgreSQL (e.g., on order cancellation).
        Accepts sequence of (product_id, quantity) and returns {product_id: new_stock}.
        Callers must invoke `restore_redis_stock` and `invalidate_catalog_cache`
        only after the database transaction commits.
        """
        restored: Dict[int, int] = {}
        for pid, qty in sorted(items, key=lambda x: x[0]):
            if pid is None or qty <= 0:
                continue
            new_stock = await self.product_repo.atomic_increment_stock(pid, qty)
            if new_stock is not None:
                restored[pid] = new_stock
        return restored

    async def restore_redis_stock(self, items: Sequence[Tuple[int, int]]) -> None:
        """Atomically increment cached Redis stock via Lua rollback after DB commit."""
        pairs = [
            (pid, qty)
            for pid, qty in sorted(items, key=lambda x: x[0])
            if pid is not None and qty > 0
        ]
        await self._rollback_redis(pairs)

    async def _rollback_redis(self, reserved: Sequence[Tuple[int, int]]) -> None:
        for pid, qty in reserved:
            await redis_manager.atomic_rollback_stock(pid, qty)
