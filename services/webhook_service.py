"""
Webhook service handling incoming Razorpay server webhook events.

Validates HMAC-SHA256 webhook signatures, enforces idempotent processing,
recovers orders from pending_orders after client disconnects, and records
REFUND_REQUIRED outbox events when post-payment fulfillment fails.
"""

import json
import logging
from typing import Any, Dict, Optional, Tuple

from core.database import DatabaseError
from repositories.order_repository import (
    confirm_existing_webhook_order,
    delete_pending_order,
    get_pending_order,
)
from services.currency_service import CurrencyService
from services.order_service import OrderService, RetryableOrderError, is_transient_order_error
from services.outbox_service import OutboxService
from services.payment_service import PaymentService

logger = logging.getLogger(__name__)


class WebhookService:
    """Service orchestrating Razorpay webhook verification, recovery, and refund outbox scheduling."""

    @staticmethod
    def _is_transient_failure(exc: BaseException) -> bool:
        """Return True if exc is a transient DB/pool/order failure rather than a permanent business rejection."""
        return isinstance(exc, DatabaseError) or is_transient_order_error(exc)

    @staticmethod
    def _retryable_webhook_response(payment_id: str) -> Tuple[Dict[str, Any], int]:
        """Return HTTP 500 retryable payload so Razorpay retries the webhook without refunding."""
        return (
            {
                "status": "retryable_error",
                "retryable": True,
                "payment_id": payment_id,
                "error": "Temporary error creating order; retry webhook",
            },
            500,
        )

    @staticmethod
    def _enqueue_webhook_refund(
        *,
        payment_id: str,
        reason: str,
        user_id: Optional[int] = None,
        amount: float = 0.0,
        products: Any = None,
        order_ref: str = "",
    ) -> Tuple[Dict[str, Any], int]:
        """Persist a REFUND_REQUIRED outbox event for a captured webhook payment."""
        try:
            OutboxService.record_refund_required(
                payment_id=payment_id,
                razorpay_order_id=order_ref,
                user_id=user_id,
                amount=amount,
                reason=reason,
                products=products if products is not None else [],
            )
        except Exception:
            logger.error(
                "Webhook: Refund outbox persistence failed for payment %s (order %s)",
                payment_id,
                order_ref or "missing",
                exc_info=True,
            )
            return (
                {
                    "status": "refund_persistence_failed",
                    "refund_status": "FAILED",
                    "payment_id": payment_id,
                    "error": "Refund outbox persistence failed",
                },
                500,
            )
        logger.warning(
            "Webhook: Enqueued REFUND_REQUIRED for payment %s (order %s): %s",
            payment_id,
            order_ref or "missing",
            reason,
        )
        return (
            {
                "status": "refund_queued",
                "refund_status": "INITIATED",
                "refund_required": True,
                "payment_id": payment_id,
                "reason": reason,
            },
            200,
        )

    @classmethod
    def process_razorpay_webhook(
        cls,
        raw_body: bytes,
        signature: str,
        event_payload: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        """
        Process Razorpay server webhook events with HMAC verification, idempotency,
        client-disconnect order recovery from pending_orders, and REFUND_REQUIRED outbox recording.
        """
        if not signature or not raw_body:
            return {"status": "failure", "error": "Missing webhook signature or payload"}, 400

        if not PaymentService.verify_webhook_signature(raw_body, signature):
            return {"status": "failure", "error": "Invalid webhook signature"}, 400

        event_type = event_payload.get("event")
        logger.info("Verified Razorpay webhook event received: %s", event_type)

        if event_type in ["payment.captured", "order.paid"]:
            return cls._handle_payment_captured_or_paid(event_type, event_payload)

        if event_type == "payment.failed":
            # Safely log payment failure without regressing completed orders
            payment_entity = event_payload.get("payload", {}).get("payment", {}).get("entity", {})
            rzp_order_id = payment_entity.get("order_id")
            error_desc = payment_entity.get("error_description", "Payment failed at gateway")
            logger.warning("Razorpay webhook payment.failed for order %s: %s", rzp_order_id, error_desc)
            return {"status": "acknowledged", "event": event_type, "message": "Payment failure noted"}, 200

        return {"status": "acknowledged", "event": event_type}, 200

    @classmethod
    def _handle_payment_captured_or_paid(
        cls,
        event_type: str,
        event_payload: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        """Handle payment.captured and order.paid events idempotently with disconnect recovery."""
        payment_entity = event_payload.get("payload", {}).get("payment", {}).get("entity", {})
        order_entity = event_payload.get("payload", {}).get("order", {}).get("entity", {})
        rzp_payment_id = payment_entity.get("id")
        rzp_order_id = payment_entity.get("order_id") or order_entity.get("id")

        if not rzp_payment_id:
            if event_type == "order.paid":
                logger.info(
                    "Webhook order.paid received without payment.entity.id (order=%s); awaiting payment.captured",
                    rzp_order_id,
                )
                return {"status": "awaiting_payment_captured", "order_id": rzp_order_id}, 200
            logger.error(
                "Webhook payment.captured event missing payment.entity.id (order=%s)",
                rzp_order_id,
            )
            return {"status": "failure", "error": "Missing payment ID in payment.captured webhook"}, 400

        raw_paise = payment_entity.get("amount")
        if raw_paise is None:
            raw_paise = order_entity.get("amount") or order_entity.get("amount_paid")
        try:
            gateway_amount = float(CurrencyService.from_paise(int(raw_paise))) if raw_paise is not None else 0.0
        except (ValueError, TypeError):
            gateway_amount = 0.0

        refund_payment_id = str(rzp_payment_id)

        # 1. Idempotency Check: check if order already recorded
        try:
            ord_id = confirm_existing_webhook_order(rzp_payment_id, rzp_order_id, event_type)
            if ord_id is not None:
                if rzp_order_id:
                    delete_pending_order(rzp_order_id)
                logger.info("Webhook: Order #%s already exists. Idempotently acknowledged.", ord_id)
                try:
                    OutboxService.relay_events(limit=5)
                except Exception:
                    logger.warning(
                        "Webhook: Immediate outbox relay failed for order #%s; worker will retry",
                        ord_id,
                        exc_info=True,
                    )
                return {"status": "already_processed", "order_id": ord_id}, 200
        except Exception as q_err:
            if cls._is_transient_failure(q_err):
                logger.warning(
                    "Webhook: Transient error querying existing orders for payment %s; "
                    "returning 500 for gateway retry without refunding: %s",
                    refund_payment_id,
                    q_err,
                )
                return cls._retryable_webhook_response(refund_payment_id)
            logger.error("Webhook error querying existing orders: %s", q_err)

        # 2. Missing razorpay_order_id -> cannot match pending order; enqueue refund
        if not rzp_order_id:
            return cls._enqueue_webhook_refund(
                payment_id=refund_payment_id,
                reason="Webhook payment captured without razorpay_order_id",
                amount=gateway_amount,
                order_ref="",
            )

        # 3. Client Disconnect Recovery: order was not yet placed by client browser
        try:
            pending = get_pending_order(rzp_order_id)
        except Exception as p_err:
            if cls._is_transient_failure(p_err):
                logger.warning(
                    "Webhook: Transient error loading pending order %s for payment %s; "
                    "returning 500 for gateway retry without refunding: %s",
                    rzp_order_id,
                    refund_payment_id,
                    p_err,
                )
                return cls._retryable_webhook_response(refund_payment_id)
            raise

        if not pending:
            return cls._enqueue_webhook_refund(
                payment_id=refund_payment_id,
                reason="No pending order found for captured webhook payment",
                amount=gateway_amount,
                order_ref=str(rzp_order_id),
            )

        u_id = pending.get("user_id")
        f_name = pending.get("full_name", "Customer")
        p_phone = pending.get("phone_number", "")
        p_addr = pending.get("address", "")
        p_city = pending.get("city")
        p_raw = pending.get("products_data", "[]")
        p_tot = float(pending.get("total_amount", 0.0))

        try:
            p_items = json.loads(p_raw) if isinstance(p_raw, str) else p_raw
        except (json.JSONDecodeError, TypeError):
            p_items = []

        refund_amount = gateway_amount if gateway_amount > 0 else p_tot

        if not (u_id and isinstance(p_items, list) and p_items and p_tot > 0):
            return cls._enqueue_webhook_refund(
                payment_id=refund_payment_id,
                reason="Pending order incomplete or invalid items for webhook recovery",
                user_id=u_id,
                amount=refund_amount,
                products=p_items if isinstance(p_items, list) else [],
                order_ref=str(rzp_order_id),
            )

        snapshot_ok, snapshot_total = PaymentService.validate_snapshot_total(p_items, p_tot)
        rec_total = snapshot_total if snapshot_ok else p_tot
        try:
            rec_result = OrderService.create_order(
                user_id=u_id,
                full_name=f_name,
                phone_number=p_phone,
                address=p_addr,
                products=p_items,
                total_amount=rec_total,
                payment_method="Razorpay",
                payment_id=refund_payment_id,
                status="Paid",
                city=p_city,
                use_snapshot_prices=snapshot_ok,
                raise_on_transient=True,
            )
            rec_success, rec_msg, rec_order_id = rec_result
        except Exception as rec_exc:
            if cls._is_transient_failure(rec_exc) or isinstance(rec_exc, RetryableOrderError):
                logger.warning(
                    "Webhook: Transient error recovering order for payment %s; "
                    "returning 500 for gateway retry without refunding: %s",
                    refund_payment_id,
                    rec_exc,
                )
                return cls._retryable_webhook_response(refund_payment_id)
            raise

        if rec_success:
            delete_pending_order(rzp_order_id)
            logger.info(
                "Webhook: Successfully recovered disconnected customer order #%s for user #%s",
                rec_order_id,
                u_id,
            )
            return {"status": "order_recovered", "order_id": rec_order_id}, 200

        if getattr(rec_result, "retryable", False):
            return cls._retryable_webhook_response(refund_payment_id)

        return cls._enqueue_webhook_refund(
            payment_id=refund_payment_id,
            reason=rec_msg or "Webhook order creation failed",
            user_id=u_id,
            amount=refund_amount,
            products=p_items,
            order_ref=str(rzp_order_id),
        )
