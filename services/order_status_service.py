"""
Order status transition service enforcing the order state machine and row-level locking.
"""

import logging
from typing import Dict, List, Optional, Set, Tuple

from core.cache_codec import invalidate_analytics_cache
from core.database import DatabaseError, get_db_connection
from repositories.analytics_repository import clear_analytics_cache

logger = logging.getLogger(__name__)

VALID_ORDER_STATUSES: List[str] = [
    "Paid",
    "Processing",
    "Packed",
    "Shipped",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
]

VALID_TRANSITIONS: Dict[str, Set[str]] = {
    "Paid": {"Processing", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Processing": {"Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Packed": {"Shipped", "Out for Delivery", "Delivered", "Cancelled"},
    "Shipped": {"Out for Delivery", "Delivered", "Cancelled"},
    "Out for Delivery": {"Delivered", "Cancelled"},
    "Delivered": set(),  # Terminal state: cannot change
    "Cancelled": set(),  # Terminal state: cannot change
}


class OrderStatusService:
    """Handles atomic order state machine transitions and cache invalidation."""

    VALID_ORDER_STATUSES = VALID_ORDER_STATUSES
    VALID_TRANSITIONS = VALID_TRANSITIONS

    @classmethod
    def update_status(
        cls, order_id: int, status: str, expected_current_status: Optional[str] = None
    ) -> Tuple[bool, str]:
        """
        Atomically update status of an order within a single transaction with row-level locking.
        Guarantees strict state transitions and prevents race conditions under concurrent requests.
        """
        if status not in cls.VALID_ORDER_STATUSES:
            return False, f"Invalid status '{status}'. Must be one of: {', '.join(cls.VALID_ORDER_STATUSES)}"

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT status FROM orders WHERE order_id = %s FOR UPDATE", (order_id,))
                    row = cursor.fetchone()
                    if not row:
                        return False, f"Order #{order_id} not found"
                    curr_status = row["status"] if isinstance(row, dict) else row[0]

                    if curr_status == status:
                        return True, f"Order #{order_id} is already in {status} state"

                    if expected_current_status and curr_status != expected_current_status:
                        return (
                            False,
                            f"Conflict: Order #{order_id} status changed to '{curr_status}' by another request.",
                        )

                    if curr_status in ["Delivered", "Cancelled"]:
                        return False, f"Cannot change status of a {curr_status} order to {status}."

                    allowed_targets = cls.VALID_TRANSITIONS.get(curr_status, set())
                    if status not in allowed_targets:
                        return False, f"Invalid status transition from '{curr_status}' to '{status}'"

                    cursor.execute("UPDATE orders SET status = %s WHERE order_id = %s", (status, order_id))
                    if cursor.rowcount == 0:
                        return False, f"Order #{order_id} not found"

            clear_analytics_cache()
            invalidate_analytics_cache(log=logger)
            return True, f"Order #{order_id} status updated to {status}"
        except DatabaseError as e:
            logger.error(f"Error updating status for order #{order_id}: {e}")
            return False, "Failed to update order status"
