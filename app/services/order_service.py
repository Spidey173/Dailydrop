"""
Order Management & Delivery Tracking Service.

Preserves:
- Strict ownership checks (users can only inspect/cancel their own orders; admins can inspect all).
- Forward-only order state machine (`VALID_TRANSITIONS`) with `FOR UPDATE` row locking to prevent
  backward transitions and concurrent double-stock-restoration on cancellation.
- Automatic atomic stock restoration (PostgreSQL + Redis) when an order is cancelled.
- Live delivery progress calculation and delivery-sync completion.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, ConflictError, NotFoundError, ValidationError
from app.integrations.redis import redis_manager
from app.models.order import Order
from app.repositories.order_repo import OrderRepository
from app.repositories.outbox_repo import OutboxRepository
from app.services.inventory_service import InventoryService

VALID_ORDER_STATUSES = {
    "Paid",
    "Processing",
    "Packed",
    "Shipped",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
}
TERMINAL_ORDER_STATUSES = {"Delivered", "Cancelled"}

VALID_TRANSITIONS: Dict[str, Set[str]] = {
    "Paid": {"Processing", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Processing": {"Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Packed": {"Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Shipped": {"Out for Delivery", "Delivered", "Cancelled"},
    "Out for Delivery": {"Delivered", "Cancelled"},
    "Delivered": set(),
    "Cancelled": set(),
}


def compute_order_tracking(order: Any) -> Dict[str, Any]:
    """Compute delivery tracking metadata compatible with both API responses and orders.html."""
    duration = float(getattr(order, "delivery_duration_minutes", None) or 15.0)
    status = str(getattr(order, "status", "Processing") or "Processing")
    order_dt = getattr(order, "order_date", None)
    now = datetime.now(timezone.utc)
    if order_dt is None:
        order_dt = now
    elif isinstance(order_dt, str):
        try:
            order_dt = datetime.fromisoformat(order_dt.replace("Z", "+00:00"))
        except ValueError:
            order_dt = now
    if order_dt.tzinfo is None:
        order_dt = order_dt.replace(tzinfo=timezone.utc)

    elapsed_minutes = max(0.0, (now - order_dt).total_seconds() / 60.0)
    remaining_minutes = max(0, int(math.ceil(duration - elapsed_minutes)))

    status_progress = {
        "Paid": 15,
        "Processing": 30,
        "Packed": 50,
        "Shipped": 70,
        "Out for Delivery": 85,
        "Delivered": 100,
        "Cancelled": 0,
    }
    progress_percent = status_progress.get(status, 25)
    is_delivered = status == "Delivered"
    if status in TERMINAL_ORDER_STATUSES:
        remaining_minutes = 0

    stage_index = {
        "Paid": 0,
        "Processing": 0,
        "Packed": 1,
        "Shipped": 1,
        "Out for Delivery": 2,
        "Delivered": 3,
        "Cancelled": 0,
    }.get(status, 0)

    return {
        "status": status,
        "display_status": status,
        "delivery_duration_minutes": int(math.ceil(duration)),
        "elapsed_minutes": round(elapsed_minutes, 2),
        "remaining_minutes": remaining_minutes,
        "remaining_seconds": (
            int(max(0.0, (duration - elapsed_minutes) * 60.0))
            if status not in TERMINAL_ORDER_STATUSES
            else 0
        ),
        "progress_percent": progress_percent,
        "stage_index": stage_index,
        "is_delivered": is_delivered,
        "city": str(getattr(order, "city", None) or "Bangalore"),
    }


class OrderService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.order_repo = OrderRepository(session)
        self.outbox_repo = OutboxRepository(session)
        self.inventory_service = InventoryService(session)

    async def get_order(
        self, order_id: int, *, requesting_user_id: int, is_admin: bool = False
    ) -> Order:
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(f"Order {order_id} not found.", code="ORDER_NOT_FOUND")
        if not is_admin and order.user_id != requesting_user_id:
            raise AuthorizationError("You do not have permission to view this order.")
        return order

    async def list_user_orders(self, user_id: int) -> List[Order]:
        return await self.order_repo.list_by_user(user_id)

    async def list_all_orders(
        self, *, page: int = 1, per_page: int = 50, status: Optional[str] = None
    ) -> Tuple[List[Order], Dict[str, Any]]:
        orders, total = await self.order_repo.list_all_paginated(
            page=page, per_page=per_page, status=status
        )
        total_pages = math.ceil(total / per_page) if per_page > 0 else 0
        pagination = {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
        }
        return orders, pagination

    async def get_order_status_tracking(
        self, order_id: int, *, requesting_user_id: int, is_admin: bool = False
    ) -> Dict[str, Any]:
        order = await self.get_order(
            order_id, requesting_user_id=requesting_user_id, is_admin=is_admin
        )
        tracking = compute_order_tracking(order)
        return {
            "success": True,
            "order_id": order.order_id,
            "status": order.status,
            "delivery_duration_minutes": tracking["delivery_duration_minutes"],
            "elapsed_minutes": tracking["elapsed_minutes"],
            "remaining_minutes": tracking["remaining_minutes"],
            "progress_percent": tracking["progress_percent"],
            "payment_method": order.payment_method,
        }

    async def update_order_status(self, order_id: int, new_status: str) -> Order:
        if new_status not in VALID_ORDER_STATUSES:
            raise ValidationError(
                f"Invalid order status '{new_status}'.", code="INVALID_ORDER_STATUS"
            )

        # Acquire row-level lock to serialize concurrent status updates / cancellations
        order = await self.order_repo.get_by_id(order_id, for_update=True)
        if order is None:
            raise NotFoundError(f"Order {order_id} not found.", code="ORDER_NOT_FOUND")

        if order.status == new_status:
            return order

        if order.status in TERMINAL_ORDER_STATUSES:
            raise ConflictError(
                f"Order {order_id} is in terminal state '{order.status}' and cannot transition to '{new_status}'.",
                code="TERMINAL_ORDER_STATE",
            )

        allowed = VALID_TRANSITIONS.get(order.status, set())
        if new_status not in allowed:
            raise ConflictError(
                f"Invalid order transition from '{order.status}' to '{new_status}'.",
                code="INVALID_STATUS_TRANSITION",
            )

        previous_status = order.status
        updated = await self.order_repo.update_status(order_id, new_status)
        assert updated is not None

        # Restore PostgreSQL stock atomically inside the transaction when cancelling
        restore_pairs: list[tuple[int, int]] = []
        restored_pids: list[int] = []
        if new_status == "Cancelled" and previous_status != "Cancelled":
            restore_pairs = [
                (item.product_id, item.quantity)
                for item in updated.items
                if item.product_id is not None
            ]
            if restore_pairs:
                restored_map = await self.inventory_service.restore_stock(restore_pairs)
                restored_pids = list(restored_map.keys())

        await self.outbox_repo.enqueue_event(
            event_type="ORDER_STATUS_UPDATED",
            aggregate_type="Order",
            aggregate_id=str(order_id),
            payload={
                "order_id": order_id,
                "previous_status": previous_status,
                "new_status": new_status,
            },
        )
        await self.session.commit()

        # Sync Redis stock atomically and invalidate caches only after DB commit
        if restore_pairs:
            await self.inventory_service.restore_redis_stock(restore_pairs)
        if restored_pids:
            await self.inventory_service.invalidate_catalog_cache(restored_pids)
        await redis_manager.invalidate_analytics()
        return updated

    async def cancel_user_order(
        self, order_id: int, *, requesting_user_id: int, is_admin: bool = False
    ) -> Order:
        order = await self.get_order(
            order_id, requesting_user_id=requesting_user_id, is_admin=is_admin
        )
        if order.status in TERMINAL_ORDER_STATUSES:
            raise ConflictError(
                f"Order {order_id} is already '{order.status}' and cannot be cancelled.",
                code="TERMINAL_ORDER_STATE",
            )
        return await self.update_order_status(order_id, "Cancelled")

    async def sync_order_delivery(
        self, order_id: int, *, requesting_user_id: int, is_admin: bool = False
    ) -> Dict[str, Any]:
        """Auto-transition an order to Delivered once its delivery window has elapsed."""
        order = await self.get_order(
            order_id, requesting_user_id=requesting_user_id, is_admin=is_admin
        )
        tracking = compute_order_tracking(order)
        if (
            order.status not in TERMINAL_ORDER_STATUSES
            and tracking["elapsed_minutes"] >= tracking["delivery_duration_minutes"]
        ):
            order = await self.update_order_status(order_id, "Delivered")
            tracking = compute_order_tracking(order)
        return {
            "success": True,
            "order_id": order.order_id,
            "status": order.status,
            "delivery_duration_minutes": tracking["delivery_duration_minutes"],
            "elapsed_minutes": tracking["elapsed_minutes"],
            "remaining_minutes": tracking["remaining_minutes"],
            "progress_percent": tracking["progress_percent"],
            "payment_method": order.payment_method,
        }
