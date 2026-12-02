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
        resolved_city = (city or "").strip()
        if not resolved_city:
            addr_lower = (address or "").lower()
            if any(k in addr_lower for k in ["delhi", "noida", "gurugram", "gurgaon", "faridabad", "ghaziabad", "ncr"]):
                resolved_city = "Delhi NCR"
            elif any(k in addr_lower for k in ["mumbai", "navi mumbai", "thane", "bombay"]):
                resolved_city = "Mumbai"
            elif any(k in addr_lower for k in ["hyderabad", "secunderabad", "cyberabad"]):
                resolved_city = "Hyderabad"
            elif any(k in addr_lower for k in ["pune", "pcmc"]):
                resolved_city = "Pune"
            elif any(k in addr_lower for k in ["chennai", "madras"]):
                resolved_city = "Chennai"
            elif any(k in addr_lower for k in ["kolkata", "calcutta"]):
                resolved_city = "Kolkata"
            elif any(k in addr_lower for k in ["ahmedabad", "amdavad"]):
                resolved_city = "Ahmedabad"
            elif any(k in addr_lower for k in ["bangalore", "bengaluru", "blr"]):
                resolved_city = "Bangalore"
            else:
                resolved_city = "Bangalore"

        # Quick-Commerce Metro SLA duration assignment based on darkstore cluster density
        city_durations = {
            "Bangalore": 7.2,
            "Delhi NCR": 7.8,
            "Mumbai": 8.1,
            "Hyderabad": 7.9,
            "Pune": 8.4,
            "Chennai": 8.2,
            "Kolkata": 8.5,
            "Ahmedabad": 8.3,
        }
        delivery_duration = city_durations.get(resolved_city, 7.5)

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

    SCHEDULE_PROFILES: List[Dict[str, Any]] = [
        # Distinct fulfillment curves tailored per order (all guaranteed strictly under 10 minutes)
        {
            "pack": 1.5,
            "transit": 4.0,
            "target": 7.0,
            "pack_text": "1.5 mins",
            "transit_text": "4 mins",
            "target_text": "7 mins",
        },
        {
            "pack": 2.0,
            "transit": 5.0,
            "target": 8.0,
            "pack_text": "2 mins",
            "transit_text": "5 mins",
            "target_text": "8 mins",
        },
        {
            "pack": 1.0,
            "transit": 3.5,
            "target": 6.0,
            "pack_text": "1 min",
            "transit_text": "3.5 mins",
            "target_text": "6 mins",
        },
        {
            "pack": 2.0,
            "transit": 5.5,
            "target": 9.0,
            "pack_text": "2 mins",
            "transit_text": "5.5 mins",
            "target_text": "9 mins",
        },
        {
            "pack": 1.0,
            "transit": 4.0,
            "target": 7.0,
            "pack_text": "1 min",
            "transit_text": "4 mins",
            "target_text": "7 mins",
        },
        {
            "pack": 1.5,
            "transit": 4.5,
            "target": 8.0,
            "pack_text": "1.5 mins",
            "transit_text": "4.5 mins",
            "target_text": "8 mins",
        },
    ]

    @classmethod
    def get_delivery_tracking(
        cls, order_date: Any, current_status: str = "Processing", order_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Authoritative quick-commerce delivery tracker with varied realistic timings strictly under 10 minutes.
        Progression:
          Step 1: Order Placed   (0 -> pack_seconds)
          Step 2: Packing Items  (pack_seconds -> transit_seconds)
          Step 3: On the Way     (transit_seconds -> target_seconds)
          Step 4: Delivered      (target_seconds+ mins, guaranteed < 10 mins)
        """
        from datetime import timezone, timedelta

        # Select deterministic profile per order so repeated page views remain consistent and authentic
        if order_id is not None:
            try:
                profile_idx = abs(int(order_id)) % len(cls.SCHEDULE_PROFILES)
            except (ValueError, TypeError):
                profile_idx = 1
        else:
            profile_idx = 1  # Standard 8-min profile (< 10 mins)
        profile = cls.SCHEDULE_PROFILES[profile_idx]

        pack_seconds = profile["pack"] * 60.0
        transit_seconds = profile["transit"] * 60.0
        target_seconds = profile["target"] * 60.0
        target_mins_int = int(profile["target"]) if profile["target"].is_integer() else profile["target"]

        step1_time = "0 min"
        step2_time = profile["pack_text"]
        step3_time = profile["transit_text"]
        step4_time = profile["target_text"]
        delivery_duration_text = f"Delivered in {profile['target_text']}"

        if not order_date:
            order_date = datetime.now(timezone.utc)
        elif isinstance(order_date, str):
            try:
                order_date = datetime.fromisoformat(order_date)
            except Exception:
                order_date = datetime.now(timezone.utc)

        # Standardize order_date and current time strictly to UTC
        if hasattr(order_date, "tzinfo") and order_date.tzinfo:
            order_date_utc = order_date.astimezone(timezone.utc)
        else:
            order_date_utc = order_date.replace(tzinfo=timezone.utc)

        now_utc = datetime.now(timezone.utc)
        elapsed_seconds = max(0.0, (now_utc - order_date_utc).total_seconds())
        remaining_seconds = max(0.0, target_seconds - elapsed_seconds)

        step1_clock = order_date_utc.strftime("%I:%M %p")
        step2_clock = (order_date_utc + timedelta(minutes=profile["pack"])).strftime("%I:%M %p")
        step3_clock = (order_date_utc + timedelta(minutes=profile["transit"])).strftime("%I:%M %p")
        step4_clock = (order_date_utc + timedelta(minutes=profile["target"])).strftime("%I:%M %p")

        if current_status == "Cancelled":
            return {
                "current_step": 0,
                "is_cancelled": True,
                "is_delivered": False,
                "effective_status": "Cancelled",
                "badge_text": "Cancelled",
                "badge_class": "status-cancelled",
                "badge_icon": "fas fa-ban",
                "status_message": "This order was cancelled",
                "progress_percent": 0,
                "elapsed_seconds": int(elapsed_seconds),
                "remaining_seconds": 0,
                "eta_text": "Cancelled",
                "order_date_iso": order_date.isoformat() if hasattr(order_date, "isoformat") else str(order_date),
                "target_minutes": profile["target"],
                "target_seconds": int(target_seconds),
                "pack_seconds": int(pack_seconds),
                "transit_seconds": int(transit_seconds),
                "step1_time": step1_time,
                "step2_time": step2_time,
                "step3_time": step3_time,
                "step4_time": step4_time,
                "step1_clock": step1_clock,
                "step2_clock": step2_clock,
                "step3_clock": step3_clock,
                "step4_clock": step4_clock,
                "delivery_duration_text": delivery_duration_text,
                "is_simulation": True,
            }

        # If manually marked Delivered or time elapsed >= target_seconds (strictly under 10 mins)
        if current_status == "Delivered" or elapsed_seconds >= target_seconds:
            effective_status = "Delivered"
            current_step = 4
            is_delivered = True
            progress_percent = 100
            badge_text = "Delivered"
            badge_class = "status-delivered"
            badge_icon = "fas fa-circle-check"
            status_message = "Delivered to your doorstep"
            eta_text = delivery_duration_text
        elif current_status in ("Out for Delivery", "Shipped") or elapsed_seconds >= transit_seconds:
            # Stage 3: Out for Delivery (transit_seconds -> target_seconds)
            effective_status = "Out for Delivery"
            current_step = 3
            is_delivered = False
            progress_percent = min(
                95, 60 + int(((elapsed_seconds - transit_seconds) / max(1.0, target_seconds - transit_seconds)) * 35)
            )
            badge_text = "Out for Delivery"
            badge_class = "status-delivery"
            badge_icon = "fas fa-motorcycle"
            rem_mins = max(1, int(round(remaining_seconds / 60.0)))
            status_message = "Rider is on the way to your address"
            eta_text = f'Arriving in ~{rem_mins} min{"s" if rem_mins > 1 else ""}'
        elif current_status == "Packed" or elapsed_seconds >= pack_seconds:
            # Stage 2: Packing (pack_seconds -> transit_seconds)
            effective_status = "Packed"
            current_step = 2
            is_delivered = False
            progress_percent = min(
                58, 25 + int(((elapsed_seconds - pack_seconds) / max(1.0, transit_seconds - pack_seconds)) * 33)
            )
            badge_text = "Packing Order"
            badge_class = "status-packing"
            badge_icon = "fas fa-box-open"
            rem_mins = max(1, int(round(remaining_seconds / 60.0)))
            status_message = "Items packed & quality checked at dark store"
            eta_text = f"Arriving in ~{rem_mins} mins"
        else:
            # Stage 1: Order Placed (0 -> pack_seconds)
            effective_status = current_status if current_status not in ("Processing", "Created") else "Order Placed"
            current_step = 1
            is_delivered = False
            progress_percent = min(22, 10 + int((elapsed_seconds / max(1.0, pack_seconds)) * 12))
            badge_text = "Order Confirmed"
            badge_class = "status-processing"
            badge_icon = "fas fa-receipt"
            status_message = "Order placed & confirmed with nearby hub"
            eta_text = f"{target_mins_int}-Min Fast Delivery"

        return {
            "current_step": current_step,
            "effective_status": effective_status,
            "is_cancelled": False,
            "is_delivered": is_delivered,
            "badge_text": badge_text,
            "badge_class": badge_class,
            "badge_icon": badge_icon,
            "status_message": status_message,
            "progress_percent": progress_percent,
            "elapsed_seconds": int(elapsed_seconds),
            "remaining_seconds": int(remaining_seconds),
            "eta_text": eta_text,
            "order_date_iso": order_date.isoformat() if hasattr(order_date, "isoformat") else str(order_date),
            "target_minutes": profile["target"],
            "target_seconds": int(target_seconds),
            "pack_seconds": int(pack_seconds),
            "transit_seconds": int(transit_seconds),
            "step1_time": step1_time,
            "step2_time": step2_time,
            "step3_time": step3_time,
            "step4_time": step4_time,
            "step1_clock": step1_clock,
            "step2_clock": step2_clock,
            "step3_clock": step3_clock,
            "step4_clock": step4_clock,
            "delivery_duration_text": delivery_duration_text,
            "is_simulation": True,
        }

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

    VALID_ORDER_STATUSES = ["Paid", "Processing", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"]

    VALID_TRANSITIONS = {
        "Paid": {"Processing", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
        "Processing": {"Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"},
        "Packed": {"Shipped", "Out for Delivery", "Delivered", "Cancelled"},
        "Shipped": {"Out for Delivery", "Delivered", "Cancelled"},
        "Out for Delivery": {"Delivered", "Cancelled"},
        "Delivered": set(),  # Terminal state: cannot change
        "Cancelled": set(),  # Terminal state: cannot change
    }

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
                    # 1. Row-level exclusive lock within transaction (prevents concurrent race conditions)
                    cursor.execute("SELECT status FROM orders WHERE order_id = %s FOR UPDATE", (order_id,))
                    row = cursor.fetchone()
                    if not row:
                        return False, f"Order #{order_id} not found"
                    curr_status = row["status"] if isinstance(row, dict) else row[0]

                    # 2. Idempotent check
                    if curr_status == status:
                        return True, f"Order #{order_id} is already in {status} state"

                    # 3. Optimistic concurrency check (if expected status supplied)
                    if expected_current_status and curr_status != expected_current_status:
                        return (
                            False,
                            f"Conflict: Order #{order_id} status changed to '{curr_status}' by another request.",
                        )

                    # 4. Terminal state enforcement
                    if curr_status in ["Delivered", "Cancelled"]:
                        return False, f"Cannot change status of a {curr_status} order to {status}."

                    # 5. Valid transition enforcement
                    allowed_targets = cls.VALID_TRANSITIONS.get(curr_status, set())
                    if status not in allowed_targets:
                        return False, f"Invalid status transition from '{curr_status}' to '{status}'"

                    # 6. Atomic write in the SAME transaction before commit
                    cursor.execute("UPDATE orders SET status = %s WHERE order_id = %s", (status, order_id))
                    if cursor.rowcount == 0:
                        return False, f"Order #{order_id} not found"

            # Both read, lock, validation, and write committed together atomically upon exiting with block
            clear_analytics_cache()
            _invalidate_analytics_redis_cache()
            return True, f"Order #{order_id} status updated to {status}"
        except DatabaseError as e:
            logger.error(f"Error updating status for order #{order_id}: {e}")
            return False, "Failed to update order status"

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
