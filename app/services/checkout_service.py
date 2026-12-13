"""
Checkout & Payment Verification Service.

Preserves all DailyDrop transactional & concurrency guarantees:
- Authoritative Decimal catalog pricing.
- Two-tier atomic inventory reservation (Redis Lua + sorted-ID PG atomic UPDATE).
- Idempotency with cross-user isolation (409 on cross-user replay) for both COD and Razorpay.
- Transactional outbox (`ORDER_CREATED` and idempotent `REFUND_REQUIRED`).
- Razorpay order creation, pre-payment `pending_orders` persistence, row-locked finalization,
  and HMAC-SHA256 verification.
"""

from __future__ import annotations

from decimal import Decimal
import json
import logging
import random
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AuthenticationError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
)
from app.core.observability import ORDERS_CREATED_TOTAL, PAYMENTS_VERIFIED_TOTAL
from app.integrations.razorpay import razorpay_client
from app.integrations.redis import redis_manager
from app.models.order import Order
from app.repositories.order_repo import OrderRepository
from app.repositories.outbox_repo import OutboxRepository
from app.services.idempotency_service import IdempotencyService
from app.services.inventory_service import InventoryService
from app.services.pricing_service import PricedCart, PricingService

logger = logging.getLogger(__name__)


class CheckoutService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.pricing_service = PricingService(session)
        self.inventory_service = InventoryService(session)
        self.order_repo = OrderRepository(session)
        self.outbox_repo = OutboxRepository(session)

    async def place_cod_order(
        self,
        *,
        user_id: int,
        full_name: str,
        phone_number: str,
        address: str,
        city: str,
        raw_items: List[Dict[str, Any]],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Place a Cash-on-Delivery order atomically with idempotency and stock locking."""
        cached, acquired = await IdempotencyService.check_and_lock(
            key=idempotency_key, user_id=user_id
        )
        if cached is not None:
            replay = dict(cached)
            replay["idempotent_replay"] = True
            return replay

        reserved_stock = False
        priced: Optional[PricedCart] = None
        try:
            priced = await self.pricing_service.evaluate_items(raw_items, include_delivery_fee=True)
            await self.inventory_service.reserve_stock(priced.items)
            reserved_stock = True

            duration = random.randint(10, 20)
            order = await self.order_repo.create_order_with_items(
                user_id=user_id,
                full_name=full_name,
                phone_number=phone_number,
                address=address,
                products_ordered=priced.summary_text,
                total_amount=priced.total_amount,
                status="Processing",
                payment_method="Cash on Delivery",
                payment_id=None,
                city=city or "Unknown",
                delivery_duration_minutes=duration,
                items=[item.to_dict() for item in priced.items],
            )

            await self.outbox_repo.enqueue_event(
                event_type="ORDER_CREATED",
                aggregate_type="Order",
                aggregate_id=str(order.order_id),
                payload={
                    "order_id": order.order_id,
                    "user_id": user_id,
                    "total_amount": str(order.total_amount),
                    "payment_method": "Cash on Delivery",
                },
            )

            response_payload = {
                "success": True,
                "message": "Order placed successfully!",
                "order_id": order.order_id,
                "total_amount": str(order.total_amount),
                "status": order.status,
                "payment_method": order.payment_method,
                "idempotent_replay": False,
            }
            if acquired:
                await IdempotencyService.save_response(
                    key=idempotency_key,
                    user_id=user_id,
                    response_payload=response_payload,
                    session=self.session,
                )

            await self.session.commit()
            ORDERS_CREATED_TOTAL.labels(payment_method="cod").inc()
            await self.inventory_service.invalidate_catalog_cache(
                [item.product_id for item in priced.items]
            )
            await redis_manager.invalidate_analytics()
            return response_payload
        except Exception:
            await self.session.rollback()
            if reserved_stock and priced is not None:
                await self.inventory_service.rollback_redis_stock(priced.items)
            if acquired:
                await IdempotencyService.release_lock(key=idempotency_key)
            raise

    async def create_razorpay_order(
        self,
        *,
        user_id: int,
        full_name: str,
        phone_number: str,
        address: str,
        city: str,
        raw_items: List[Dict[str, Any]],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate cart, check stock, create Razorpay order, and persist pending_orders."""
        scoped_key = f"rzp:{idempotency_key}" if idempotency_key else None
        cached, acquired = await IdempotencyService.check_and_lock(key=scoped_key, user_id=user_id)
        if cached is not None:
            return dict(cached)

        try:
            priced = await self.pricing_service.evaluate_items(raw_items, include_delivery_fee=True)
            for item in priced.items:
                if item.available_stock < item.quantity:
                    raise InsufficientStockError(
                        f"Insufficient stock for '{item.product_name}'. Only {item.available_stock} left."
                    )

            if priced.total_paise <= 0:
                raise ValidationError(
                    "Order total must be greater than zero.", code="INVALID_AMOUNT"
                )

            rzp_order = await razorpay_client.create_order(
                amount_paise=priced.total_paise,
                currency="INR",
                receipt=f"dd_user_{user_id}",
                notes={"user_id": str(user_id)},
            )
            rzp_order_id = str(rzp_order["id"])

            await self.order_repo.upsert_pending_order(
                razorpay_order_id=rzp_order_id,
                user_id=user_id,
                full_name=full_name,
                phone_number=phone_number,
                address=address,
                products_data=[item.to_dict() for item in priced.items],
                total_amount=priced.total_amount,
                city=city or "Unknown",
            )

            response_payload = {
                "success": True,
                "razorpay_order_id": rzp_order_id,
                "order_id": rzp_order_id,
                "amount_paise": priced.total_paise,
                "amount": priced.total_paise,
                "amount_rupees": str(priced.total_amount),
                "currency": "INR",
                "key_id": razorpay_client.key_id,
                "demo_mode": bool(rzp_order.get("demo_mode", False)),
            }
            if acquired:
                await IdempotencyService.save_response(
                    key=scoped_key,
                    user_id=user_id,
                    response_payload=response_payload,
                    session=self.session,
                )

            await self.session.commit()
            return response_payload
        except Exception:
            await self.session.rollback()
            if acquired:
                await IdempotencyService.release_lock(key=scoped_key)
            raise

    async def verify_razorpay_payment(
        self,
        *,
        user_id: int,
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> Dict[str, Any]:
        """
        Verify Razorpay payment HMAC-SHA256 signature and atomically finalize the order.
        Uses FOR UPDATE row locking on `pending_orders` plus a unique constraint on
        `orders.payment_id` to eliminate concurrent verify/webhook double-finalization races.
        """
        if not razorpay_client.verify_payment_signature(
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
        ):
            PAYMENTS_VERIFIED_TOTAL.labels(outcome="invalid_signature").inc()
            raise AuthenticationError(
                "Invalid payment signature.", code="INVALID_PAYMENT_SIGNATURE"
            )

        # Fast-path idempotent replay if already processed by webhook or prior verification
        existing = await self.order_repo.get_by_payment_id(razorpay_payment_id)
        if existing is not None:
            PAYMENTS_VERIFIED_TOTAL.labels(outcome="idempotent_replay").inc()
            return {
                "success": True,
                "message": "Payment already verified.",
                "order_id": existing.order_id,
                "payment_id": razorpay_payment_id,
                "total_amount": existing.total_amount,
                "status": existing.status,
                "idempotent_replay": True,
            }

        pending = await self.order_repo.get_pending_order(razorpay_order_id, for_update=True)
        # Re-check after acquiring row lock in case webhook finalized while we waited
        existing = await self.order_repo.get_by_payment_id(razorpay_payment_id)
        if existing is not None:
            PAYMENTS_VERIFIED_TOTAL.labels(outcome="idempotent_replay").inc()
            return {
                "success": True,
                "message": "Payment already verified.",
                "order_id": existing.order_id,
                "payment_id": razorpay_payment_id,
                "total_amount": existing.total_amount,
                "status": existing.status,
                "idempotent_replay": True,
            }

        if pending is None:
            raise NotFoundError(
                "Pending order not found for this Razorpay order ID.",
                code="PENDING_ORDER_NOT_FOUND",
            )

        if pending.user_id is not None and int(pending.user_id) != int(user_id):
            raise AuthenticationError(
                "Pending order does not belong to the authenticated user.",
                code="ORDER_OWNERSHIP_MISMATCH",
            )

        order, was_replay = await self.finalize_paid_pending_order(
            pending=pending,
            payment_id=razorpay_payment_id,
        )
        PAYMENTS_VERIFIED_TOTAL.labels(
            outcome="idempotent_replay" if was_replay else "verified"
        ).inc()
        return {
            "success": True,
            "message": (
                "Payment already verified."
                if was_replay
                else "Payment verified and order confirmed!"
            ),
            "order_id": order.order_id,
            "payment_id": razorpay_payment_id,
            "total_amount": order.total_amount,
            "status": order.status,
            "idempotent_replay": was_replay,
        }

    async def finalize_paid_pending_order(
        self, *, pending: Any, payment_id: str
    ) -> tuple[Order, bool]:
        """
        Shared atomic finalization path for both Checkout verify and Razorpay webhook recovery.
        Returns `(order, was_idempotent_replay)`.
        If stock was depleted concurrently after payment capture, atomically enqueues an
        idempotent REFUND_REQUIRED outbox event and raises InsufficientStockError.
        """
        # Capture scalar values before any potential rollback expires the ORM instance
        rzp_order_id = str(pending.razorpay_order_id)
        pending_user_id = pending.user_id
        pending_full_name = str(pending.full_name)
        pending_phone = str(pending.phone_number)
        pending_address = str(pending.address)
        pending_city = str(pending.city or "Unknown")
        pending_total = Decimal(str(pending.total_amount)).quantize(Decimal("0.01"))
        raw_items = json.loads(pending.products_data)
        priced = await self.pricing_service.evaluate_items(raw_items, include_delivery_fee=True)

        try:
            await self.inventory_service.reserve_stock(priced.items)
        except InsufficientStockError:
            await self.session.rollback()
            # Enqueue automated refund outbox event atomically (idempotent via partial unique index)
            await self.outbox_repo.enqueue_event(
                event_type="REFUND_REQUIRED",
                aggregate_type="Payment",
                aggregate_id=payment_id,
                payload={
                    "payment_id": payment_id,
                    "razorpay_order_id": rzp_order_id,
                    "user_id": pending_user_id,
                    "amount_paise": int((pending_total * Decimal("100")).quantize(Decimal("1"))),
                    "reason": "Stock exhausted after payment capture",
                },
            )
            await self.order_repo.delete_pending_order(rzp_order_id)
            await self.session.commit()
            raise

        try:
            order = await self.order_repo.create_order_with_items(
                user_id=pending_user_id,
                full_name=pending_full_name,
                phone_number=pending_phone,
                address=pending_address,
                products_ordered=priced.summary_text,
                total_amount=pending_total,
                status="Paid",
                payment_method="Razorpay",
                payment_id=payment_id,
                city=pending_city,
                delivery_duration_minutes=random.randint(10, 20),
                items=[item.to_dict() for item in priced.items],
            )

            await self.outbox_repo.enqueue_event(
                event_type="ORDER_CREATED",
                aggregate_type="Order",
                aggregate_id=str(order.order_id),
                payload={
                    "order_id": order.order_id,
                    "user_id": pending_user_id,
                    "payment_id": payment_id,
                    "total_amount": str(order.total_amount),
                    "payment_method": "Razorpay",
                },
            )
            await self.order_repo.delete_pending_order(rzp_order_id)
            await self.session.commit()
        except IntegrityError:
            # Another concurrent worker/webhook won the uq_orders_payment_id race
            await self.session.rollback()
            await self.inventory_service.rollback_redis_stock(priced.items)
            existing = await self.order_repo.get_by_payment_id(payment_id)
            if existing is not None:
                return existing, True
            raise
        except Exception:
            await self.session.rollback()
            await self.inventory_service.rollback_redis_stock(priced.items)
            raise

        await self.inventory_service.invalidate_catalog_cache(
            [item.product_id for item in priced.items]
        )
        ORDERS_CREATED_TOTAL.labels(payment_method="razorpay").inc()
        await redis_manager.invalidate_analytics()
        return order, False
