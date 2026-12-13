"""
Razorpay Webhook Processing Service.

Preserves:
- Exact raw-body HMAC-SHA256 signature verification (`X-Razorpay-Signature`).
- Idempotent event handling (duplicate webhook deliveries never create duplicate orders).
- Disconnect recovery: if a customer's browser closed after payment capture before hitting
  `/verify`, the webhook finalizes the order from `pending_orders` (or enqueues `REFUND_REQUIRED`
  if stock was depleted concurrently).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthenticationError, InsufficientStockError, ValidationError
from app.integrations.razorpay import razorpay_client
from app.repositories.order_repo import OrderRepository
from app.services.checkout_service import CheckoutService

logger = logging.getLogger(__name__)


class WebhookService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.order_repo = OrderRepository(session)
        self.checkout_service = CheckoutService(session)

    async def process_razorpay_webhook(self, *, raw_body: bytes, signature: str) -> Dict[str, Any]:
        if not razorpay_client.verify_webhook_signature(raw_body=raw_body, signature=signature):
            raise AuthenticationError(
                "Invalid Razorpay webhook signature.",
                code="INVALID_WEBHOOK_SIGNATURE",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise ValidationError(
                "Invalid JSON webhook payload.", code="INVALID_WEBHOOK_BODY"
            ) from exc

        event = str(payload.get("event") or "")
        payment_entity = (
            payload.get("payload", {}).get("payment", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )

        if event == "payment.captured":
            return await self._handle_payment_captured(payment_entity)

        if event == "payment.failed":
            rzp_order_id = payment_entity.get("order_id")
            if rzp_order_id:
                await self.order_repo.delete_pending_order(str(rzp_order_id))
                await self.session.commit()
            return {"status": "ok", "event": event, "message": "Failed payment cleaned up."}

        if event == "refund.processed":
            return {"status": "ok", "event": event, "message": "Refund acknowledged."}

        return {"status": "ignored", "event": event, "message": "Unhandled webhook event."}

    async def _handle_payment_captured(self, entity: Dict[str, Any]) -> Dict[str, Any]:
        payment_id = str(entity.get("id") or "").strip()
        rzp_order_id = str(entity.get("order_id") or "").strip()
        if not payment_id or not rzp_order_id:
            return {
                "status": "ignored",
                "event": "payment.captured",
                "message": "Missing payment_id or order_id in webhook payload.",
            }

        # Idempotent check: already finalized via Checkout verify or an earlier webhook
        existing = await self.order_repo.get_by_payment_id(payment_id)
        if existing is not None:
            return {
                "status": "already_processed",
                "event": "payment.captured",
                "order_id": existing.order_id,
                "message": "Order already finalized for this payment.",
            }

        pending = await self.order_repo.get_pending_order(rzp_order_id, for_update=True)
        # Re-check after acquiring lock in case /payments/verify finalized while we waited
        existing = await self.order_repo.get_by_payment_id(payment_id)
        if existing is not None:
            return {
                "status": "already_processed",
                "event": "payment.captured",
                "order_id": existing.order_id,
                "message": "Order already finalized for this payment.",
            }

        if pending is None:
            logger.warning(
                "Webhook payment.captured for unknown/already-cleared rzp_order_id=%s payment_id=%s",
                rzp_order_id,
                payment_id,
            )
            return {
                "status": "ignored",
                "event": "payment.captured",
                "message": "No pending order found for this payment.",
            }

        try:
            order, was_replay = await self.checkout_service.finalize_paid_pending_order(
                pending=pending, payment_id=payment_id
            )
            return {
                "status": "already_processed" if was_replay else "ok",
                "event": "payment.captured",
                "order_id": order.order_id,
                "message": (
                    "Order already finalized for this payment."
                    if was_replay
                    else "Order recovered and finalized via webhook."
                ),
            }
        except InsufficientStockError:
            # REFUND_REQUIRED was already enqueued atomically by finalize_paid_pending_order
            return {
                "status": "ok",
                "event": "payment.captured",
                "message": "Stock exhausted; automated refund enqueued in outbox.",
            }
