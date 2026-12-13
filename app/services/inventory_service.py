"""
Atomic PostgreSQL Inventory Reservation Service.

Uses conditional `UPDATE products SET stock = stock - :qty WHERE product_id = :pid
AND stock >= :qty RETURNING stock`, sorted by product_id to prevent deadlocks.
"""

from __future__ import annotations

from typing import Dict, Sequence, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InsufficientStockError
from app.repositories.product_repo import ProductRepository
from app.services.pricing_service import PricedLineItem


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
        remaining_by_pid: Dict[int, int] = {}

        for item in sorted_items:
            remaining = await self.product_repo.atomic_decrement_stock(
                item.product_id, item.quantity
            )
            if remaining is None:
                raise InsufficientStockError(f"Insufficient stock for '{item.product_name}'.")
            remaining_by_pid[item.product_id] = remaining

        return remaining_by_pid

    async def restore_stock(self, items: Sequence[Tuple[int, int]]) -> Dict[int, int]:
        """
        Atomically restore stock in PostgreSQL (e.g., on order cancellation).
        Accepts sequence of (product_id, quantity) and returns {product_id: new_stock}.
        """
        restored: Dict[int, int] = {}
        for pid, qty in sorted(items, key=lambda x: x[0]):
            if pid is None or qty <= 0:
                continue
            new_stock = await self.product_repo.atomic_increment_stock(pid, qty)
            if new_stock is not None:
                restored[pid] = new_stock
        return restored
