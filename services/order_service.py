"""
Order service managing checkout, order history retrieval, status updates, and analytics.
"""

from datetime import datetime
from decimal import Decimal
import json
import logging
from typing import Optional, List, Dict, Any, Tuple

from core.cache_codec import (
    analytics_cache_key as _analytics_cache_key,
    get_cached_analytics,
    invalidate_analytics_cache,
    set_cached_analytics,
)
from core.database import get_db_connection, DatabaseError, is_transient_db_error
from core.utils import validate_order_data, sanitize_string
from repositories.analytics_repository import clear_analytics_cache, get_unified_analytics, get_customer_audiences
from repositories.order_repository import get_all_orders_with_user_info, get_orders_paginated
from services.currency_service import CurrencyService
from services.delivery_tracking_service import (
    SCHEDULE_PROFILES,
    DeliveryTrackingService,
    resolve_delivery_city_and_sla,
)
from services.order_status_service import (
    VALID_ORDER_STATUSES,
    VALID_TRANSITIONS,
    OrderStatusService,
)

logger = logging.getLogger(__name__)


class RetryableOrderError(Exception):
    """Raised when order creation fails due to a transient database or pool error."""


class OrderCreateResult(tuple):
    """3-tuple (success, message, order_id) carrying a `retryable` attribute for transient failures."""

    retryable: bool

    def __new__(cls, success: bool, message: str, order_id: Optional[int], retryable: bool = False):
        inst = super().__new__(cls, (success, message, order_id))
        inst.retryable = retryable
        return inst


def is_transient_order_error(exc: BaseException) -> bool:
    """Return True if exc or its cause/context chain is a transient DB/pool failure."""
    if is_transient_db_error(exc):
        return True
    cur: Optional[BaseException] = exc
    for _ in range(6):
        if cur is None:
            break
        if isinstance(cur, RetryableOrderError):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _get_cached_analytics(key: str) -> Optional[Any]:
    return get_cached_analytics(key, log=logger)


def _set_cached_analytics(key: str, value: Any) -> None:
    set_cached_analytics(key, value, log=logger)


def _invalidate_analytics_redis_cache() -> None:
    invalidate_analytics_cache(log=logger)


class OrderService:
    """Service providing order placement, history tracking, and sales analytics."""

    @staticmethod
    def create_order(
        user_id: int,
        full_name: str,
        phone_number: str,
        address: str,
        products: Any,
        total_amount: float,
        payment_method: str = "COD",
        payment_id: Optional[str] = None,
        status: str = "Processing",
        city: Optional[str] = None,
        use_snapshot_prices: bool = False,
        raise_on_transient: bool = False,
    ) -> Tuple[bool, str, Optional[int]]:
        """
        Validate and save a customer order by orchestrating modular domain services:
          1. CatalogValidationService: Validates catalog products & computes authoritative pricing
          2. InventoryReservationService: Executes Redis Lua (<1ms fast reject) & PostgreSQL ACID reservation
          3. OrderPersistenceService: Persists order master record and normalized order_items
          4. PaymentService: Verifies payment context & amounts
          5. OutboxService: Atomically records ORDER_CREATED event in the same transaction

        Returns:
            Tuple of (success, message, order_id).
        """
        full_name = sanitize_string(full_name)
        address = sanitize_string(address)

        # Resolve delivery city: explicit param, or intelligent extraction from address string
        resolved_city, delivery_duration = resolve_delivery_city_and_sla(address=address, city=city)

        is_valid, error_msg = validate_order_data(full_name, phone_number, address, products)
        if not is_valid:
            return False, error_msg or "Invalid order data", None

        try:
            dec_total = CurrencyService.to_decimal(total_amount)
            if dec_total <= Decimal("0.00"):
                return False, "Invalid total amount", None
            total_amount = float(dec_total)
        except (ValueError, TypeError):
            return False, "Invalid total amount format", None

        # Parse products list
        try:
            items_list = json.loads(products) if isinstance(products, str) else list(products)
        except Exception:
            return False, "Invalid products format", None

        if not items_list:
            return False, "Cart cannot be empty", None

        from repositories.product_repository import clear_product_cache
        from services.catalog_validation_service import CatalogValidationService
        from services.inventory_reservation_service import InventoryReservationService
        from services.order_persistence_service import OrderPersistenceService
        from services.outbox_service import OutboxService

        redis_decrements: Dict[int, int] = {}

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    # 1. Catalog Validation & Authoritative Pricing
                    cart_res = CatalogValidationService.validate_and_resolve_cart(
                        cursor, items_list, use_snapshot_prices=use_snapshot_prices
                    )
                    valid, err, resolved_items, item_quantities, authoritative_total = cart_res[:5]
                    item_stocks = getattr(cart_res, "item_stocks", {})
                    item_names = getattr(cart_res, "item_names", {})
                    if not valid:
                        conn.rollback()
                        return OrderCreateResult(False, err or "Catalog validation failed", None, retryable=False)

                    # 2. Inventory Reservation (Redis Lua Fast-Reject + PostgreSQL Atomic Lock)
                    res_ok, res_err, redis_decrements = InventoryReservationService.reserve_inventory(
                        cursor=cursor,
                        conn=conn,
                        item_quantities=item_quantities,
                        item_stocks=item_stocks,
                        item_names=item_names,
                    )
                    if not res_ok:
                        return OrderCreateResult(
                            False, res_err or "Inventory reservation failed", None, retryable=False
                        )

                    # 3. Order Master & Item Persistence
                    products_json = json.dumps(resolved_items)
                    order_id = OrderPersistenceService.persist_order(
                        cursor=cursor,
                        conn=conn,
                        user_id=user_id,
                        full_name=full_name,
                        phone_number=phone_number,
                        address=address,
                        products_json=products_json,
                        authoritative_total=authoritative_total,
                        status=status,
                        payment_method=payment_method,
                        payment_id=payment_id,
                        city=resolved_city,
                        delivery_duration_minutes=delivery_duration,
                    )

                    OrderPersistenceService.persist_order_items(
                        cursor=cursor, order_id=order_id, resolved_items=resolved_items
                    )

                    # 4. Transactional Outbox Pattern: Atomic event registration
                    customer_email: Optional[str] = None
                    if user_id:
                        cursor.execute("SELECT email FROM users WHERE id = %s", (user_id,))
                        user_row = cursor.fetchone()
                        if user_row:
                            customer_email = user_row["email"] if isinstance(user_row, dict) else user_row[0]

                    outbox_payload = {
                        "order_id": order_id,
                        "user_id": user_id,
                        "email": customer_email,
                        "full_name": full_name,
                        "phone_number": phone_number,
                        "address": address,
                        "city": resolved_city,
                        "delivery_duration_minutes": delivery_duration,
                        "total_amount": authoritative_total,
                        "payment_method": payment_method,
                        "payment_id": payment_id,
                        "status": status,
                        "products": resolved_items,
                    }
                    OutboxService.record_event(
                        cursor=cursor,
                        event_type="ORDER_CREATED",
                        aggregate_type="order",
                        aggregate_id=order_id,
                        payload=outbox_payload,
                    )

            # Post-commit cache clearing & asynchronous outbox relay
            clear_product_cache()
            clear_analytics_cache()
            _invalidate_analytics_redis_cache()

            try:
                OutboxService.relay_events(limit=10)
            except Exception as relay_err:
                logger.warning(f"Could not immediately relay outbox events: {relay_err}")

            logger.info(
                f"Order #{order_id} ({payment_method}) placed successfully with {len(resolved_items)} items for user #{user_id}"
            )
            return OrderCreateResult(True, "Order placed successfully", order_id, retryable=False)

        except (DatabaseError, Exception) as e:
            InventoryReservationService.rollback_reservations(redis_decrements)
            if is_transient_order_error(e):
                logger.warning(f"Transient database error saving order: {e}")
                if raise_on_transient:
                    raise RetryableOrderError(str(e)) from e
                return OrderCreateResult(False, "Temporary database error. Please retry.", None, retryable=True)
            logger.error(f"Error saving order: {e}")
            return OrderCreateResult(False, "Failed to save order to database", None, retryable=False)

    SCHEDULE_PROFILES = SCHEDULE_PROFILES

    @classmethod
    def get_delivery_tracking(
        cls, order_date: Any, current_status: str = "Processing", order_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Delegate delivery timeline computation to DeliveryTrackingService."""
        return DeliveryTrackingService.get_delivery_tracking(
            order_date=order_date,
            current_status=current_status,
            order_id=order_id,
        )

    @staticmethod
    def get_order_by_id(order_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve a single order by order_id."""
        from psycopg2.extras import RealDictCursor

        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SELECT * FROM orders WHERE order_id = %s", (order_id,))
                    row = cursor.fetchone()
                    return dict(row) if row else None
        except DatabaseError as e:
            logger.error(f"Error fetching order #{order_id}: {e}")
            return None

    @classmethod
    def get_user_orders(cls, user_id: int) -> List[Dict[str, Any]]:
        """Retrieve order history for a customer with normalized order_items, sequential numbering, and live tracking."""
        from psycopg2.extras import RealDictCursor

        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    try:
                        cursor.execute(
                            """
                            SELECT *,
                                   ROW_NUMBER() OVER (ORDER BY order_date ASC, order_id ASC) AS user_order_number
                            FROM orders
                            WHERE user_id = %s
                            ORDER BY order_date DESC, order_id DESC
                            """,
                            (user_id,),
                        )
                        order_rows = cursor.fetchall()
                    except Exception:
                        conn.rollback()
                        cursor.execute(
                            "SELECT * FROM orders WHERE user_id = %s ORDER BY order_date DESC, order_id DESC",
                            (user_id,),
                        )
                        order_rows = cursor.fetchall()

            order_ids = [dict(o)["order_id"] for o in order_rows]
            items_by_order: Dict[int, List[Dict[str, Any]]] = {}
            if order_ids:
                try:
                    with get_db_connection() as conn:
                        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                            format_strings = ",".join(["%s"] * len(order_ids))
                            cursor.execute(
                                f"""
                                SELECT id, order_id, product_id, product_name as name, price, quantity, image_path, subtotal
                                FROM order_items
                                WHERE order_id IN ({format_strings})
                                ORDER BY id ASC
                            """,
                                tuple(order_ids),
                            )
                            for row in cursor.fetchall():
                                item_d = dict(row)
                                img = item_d.get("image_path") or "/static/logo1.webp"
                                item_d["image"] = img
                                item_d["image_path"] = img
                                item_d["price"] = float(item_d["price"])
                                item_d["subtotal"] = float(item_d["subtotal"])
                                items_by_order.setdefault(item_d["order_id"], []).append(item_d)
                except Exception as e:
                    logger.warning(f"Could not load order_items for user orders: {e}")

            total_orders = len(order_rows)
            parsed_orders = []
            for idx, order in enumerate(order_rows):
                order_dict = dict(order)
                oid = order_dict["order_id"]
                if order_dict.get("user_order_number") is None:
                    order_dict["user_order_number"] = total_orders - idx

                # Prioritize normalized relational items; fallback to JSON string if needed
                if oid in items_by_order and items_by_order[oid]:
                    order_dict["products"] = items_by_order[oid]
                else:
                    try:
                        order_dict["products"] = json.loads(order_dict["products_ordered"])
                    except Exception:
                        order_dict["products"] = []
                    for p in order_dict["products"]:
                        if isinstance(p, dict):
                            img = p.get("image") or p.get("image_path") or "/static/logo1.webp"
                            p["image"] = img
                            p["image_path"] = img

                if isinstance(order_dict.get("order_date"), str):
                    try:
                        order_dict["order_date"] = datetime.fromisoformat(order_dict["order_date"])
                    except Exception:
                        pass

                # Enrich with client-side demo simulation tracking without mutating real order state
                raw_status = order_dict.get("status", "Processing")
                order_dict["real_status"] = raw_status
                tracking = cls.get_delivery_tracking(order_dict.get("order_date"), raw_status, order_id=oid)
                order_dict["tracking"] = tracking
                parsed_orders.append(order_dict)
            return parsed_orders
        except DatabaseError as e:
            logger.error(f"Error fetching orders for user #{user_id}: {e}")
            return []

    @staticmethod
    def get_all_orders() -> List[Dict[str, Any]]:
        """Retrieve all orders with user info for admin dashboard."""
        try:
            return get_all_orders_with_user_info()
        except DatabaseError as e:
            logger.error(f"Error fetching all orders: {e}")
            return []

    @staticmethod
    def get_orders_paginated(limit: int = 50, offset: int = 0) -> Tuple[List[Dict[str, Any]], int]:
        """Retrieve paginated orders with user info and total count for admin orders view."""
        try:
            return get_orders_paginated(limit=limit, offset=offset)
        except DatabaseError as e:
            logger.error(f"Error fetching paginated orders: {e}")
            return [], 0

    VALID_ORDER_STATUSES = VALID_ORDER_STATUSES
    VALID_TRANSITIONS = VALID_TRANSITIONS

    @classmethod
    def update_status(
        cls, order_id: int, status: str, expected_current_status: Optional[str] = None
    ) -> Tuple[bool, str]:
        """Delegate atomic order state transitions to OrderStatusService."""
        return OrderStatusService.update_status(
            order_id=order_id,
            status=status,
            expected_current_status=expected_current_status,
        )

    @staticmethod
    def get_analytics(days: int = 30) -> Dict[str, Any]:
        """Retrieve full administrative analytics backed by shared Redis cache."""
        cache_key = _analytics_cache_key("unified", days=days)
        cached = _get_cached_analytics(cache_key)
        if isinstance(cached, dict):
            return cached

        try:
            result = get_unified_analytics(days=days)
            if isinstance(result, dict) and result:
                _set_cached_analytics(cache_key, result)
            return result
        except DatabaseError as e:
            logger.error(f"Error retrieving analytics: {e}")
            return {}

    @staticmethod
    def get_customer_audiences(days: int = 30) -> List[Dict[str, Any]]:
        """Retrieve customer audience profiles scored by RFM segmentation backed by shared Redis cache."""
        cache_key = _analytics_cache_key("customer_audiences", days=days)
        cached = _get_cached_analytics(cache_key)
        if isinstance(cached, list):
            return cached

        try:
            result = get_customer_audiences(days=days)
            if isinstance(result, list):
                _set_cached_analytics(cache_key, result)
            return result
        except DatabaseError as e:
            logger.error(f"Error retrieving customer audiences: {e}")
            return []
