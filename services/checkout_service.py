"""
Checkout service orchestrating Razorpay order initialization, pending_orders staging,
and cryptographic payment verification.
"""

import json
import logging
import time
from typing import Any, Dict, Optional, Tuple

from core.config import Config
from core.database import DatabaseError
from repositories.order_repository import (
    delete_pending_order,
    get_order_by_payment_or_razorpay_id,
    get_pending_order,
    save_pending_order,
)
from services.currency_service import CurrencyService
from services.idempotency_service import IdempotencyService
from services.order_service import OrderService, is_transient_order_error
from services.outbox_service import OutboxService
from services.payment_service import PaymentService

logger = logging.getLogger(__name__)


class CheckoutService:
    """Service managing checkout order creation, pending_orders lifecycle, and payment verification."""

    @staticmethod
    def create_payment_order(
        data: Dict[str, Any],
        user_id: Optional[int],
        session_name: str = "Customer",
        idempotency_key: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """
        Initialize a Razorpay order and stage pending_orders state.
        Moved verbatim from blueprints/cart.py::api_create_order.
        """
        if idempotency_key:
            can_proceed, cached_resp, status_code = IdempotencyService.acquire(idempotency_key, user_id=user_id)
            if not can_proceed:
                return cached_resp or {}, (status_code or 200)

        products = data.get("products")
        currency = data.get("currency", "INR")
        notes = data.get("notes", {})

        if not products or not isinstance(products, list):
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {
                    "success": False,
                    "error": "Missing products",
                    "message": "A non-empty products list is required to create a payment order.",
                },
                400,
            )

        # DailyDrop cart products: Authoritative calculation strictly overrides client payloads
        valid, err_msg, subtotal, fee, final_total = PaymentService.calculate_authoritative_total(products)
        if not valid:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return {"success": False, "error": err_msg, "message": err_msg}, 400

        amount_in_paise = CurrencyService.to_paise(final_total)
        if amount_in_paise < 100:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {"success": False, "error": "Amount too small", "message": "Amount must be at least 100 paise"},
                400,
            )

        # If client also supplied an amount, verify it matches authoritative total to reject tampering
        if "amount" in data:
            try:
                client_paise = int(data["amount"])
                if client_paise != amount_in_paise:
                    if idempotency_key:
                        IdempotencyService.release(idempotency_key)
                    return (
                        {
                            "success": False,
                            "error": "Price tampering detected",
                            "message": f"Client amount ({client_paise} paise) does not match authoritative total ({amount_in_paise} paise).",
                        },
                        400,
                    )
            except (ValueError, TypeError):
                if idempotency_key:
                    IdempotencyService.release(idempotency_key)
                return (
                    {
                        "success": False,
                        "error": "Invalid amount",
                        "message": "Amount must be an integer representing paise",
                    },
                    400,
                )

        user_prefix = user_id if user_id is not None else "anon"
        receipt = data.get("receipt", f"rcpt_u{user_prefix}_{int(time.time())}")
        notes.update({"user_id": str(user_prefix), "phone": data.get("phone_number", "")})

        # Call PaymentService to create the order with Razorpay
        success, message, rzp_order, status_code = PaymentService.create_order(
            amount_in_paise=amount_in_paise, receipt=receipt, currency=currency, notes=notes
        )

        if not success or not rzp_order:
            return {"success": False, "error": message, "message": message}, status_code

        # Persist pending checkout in database to safeguard against customer disconnects
        rzp_order_id_val = rzp_order.get("id") if rzp_order else None
        if rzp_order_id_val:
            try:
                save_pending_order(
                    razorpay_order_id=str(rzp_order_id_val),
                    user_id=user_id,
                    full_name=data.get("full_name", "") or session_name,
                    phone_number=data.get("phone_number", ""),
                    address=data.get("address", ""),
                    products=products if products else [],
                    total_amount=final_total,
                    city=data.get("city", "Bangalore"),
                )
            except Exception as pe:
                logger.warning(f"Could not persist pending order details for {rzp_order.get('id')}: {pe}")

        response_payload = {
            "success": True,
            "order_id": rzp_order.get("id"),
            "id": rzp_order.get("id"),
            "amount": rzp_order.get("amount"),
            "currency": rzp_order.get("currency", "INR"),
            "key_id": Config.RAZORPAY_KEY_ID,
            "receipt": rzp_order.get("receipt"),
            "subtotal": subtotal,
            "delivery_fee": fee,
            "final_total": final_total,
        }
        if idempotency_key:
            IdempotencyService.complete(idempotency_key, response_payload, status_code=200)

        return response_payload, 200

    @staticmethod
    def record_refund_required_outbox(
        payment_id: str,
        razorpay_order_id: str,
        user_id: Optional[int],
        amount: float,
        reason: str,
        products: Any,
        cursor: Any = None,
    ) -> Optional[str]:
        """
        Atomically record a REFUND_REQUIRED event in the outbox so financial reconciliation
        can process the refund reliably when order persistence fails post-payment.

        Uses the caller's transaction cursor when supplied, or commits in a dedicated
        transaction whose failure propagates so callers never falsely report INITIATED.
        Returns the generated event_id when newly inserted, or None if a REFUND_REQUIRED
        row for this payment_id was already queued (idempotent success).
        """
        return OutboxService.record_refund_required(
            payment_id=payment_id,
            razorpay_order_id=razorpay_order_id,
            user_id=user_id,
            amount=amount,
            reason=reason,
            products=products,
            cursor=cursor,
        )

    @staticmethod
    def _record_refund_or_500(
        payment_id: str,
        razorpay_order_id: str,
        user_id: Optional[int],
        amount: float,
        reason: str,
        products: Any,
        success_payload: Dict[str, Any],
        success_status: int,
    ) -> Tuple[Dict[str, Any], int]:
        """
        Commit a REFUND_REQUIRED outbox row before returning a refund-initiated response.
        If the outbox write fails, never claim INITIATED; return HTTP 500 instead.
        """
        try:
            CheckoutService.record_refund_required_outbox(
                payment_id=payment_id,
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                amount=amount,
                reason=reason,
                products=products,
            )
        except Exception:
            return (
                {
                    "success": False,
                    "refund_status": "FAILED",
                    "payment_id": payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "error": "Refund outbox persistence failed",
                    "message": (
                        "Payment was captured but the order could not be fulfilled and automated refund "
                        "scheduling failed. Please contact support with your payment ID."
                    ),
                },
                500,
            )
        return success_payload, success_status

    @staticmethod
    def _validate_snapshot_total(products: Any, pending_total: float) -> Tuple[bool, float]:
        """Validate pending_orders price snapshot via PaymentService."""
        return PaymentService.validate_snapshot_total(products, pending_total)

    @staticmethod
    def _is_transient_failure(exc: BaseException) -> bool:
        """Return True if exc is a transient DB/pool/order failure rather than a permanent business rejection."""
        return isinstance(exc, DatabaseError) or is_transient_order_error(exc)

    @staticmethod
    def _retryable_verify_response(
        payment_id: Optional[str],
        razorpay_order_id: Optional[str],
        idempotency_key: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """Release any acquired idempotency key and return HTTP 503 retryable payload without refunding."""
        if idempotency_key:
            IdempotencyService.release(idempotency_key)
        return (
            {
                "success": False,
                "status": "retry",
                "retryable": True,
                "payment_id": payment_id,
                "razorpay_order_id": razorpay_order_id,
                "error": "Temporary service unavailability",
                "message": "Temporary database issue confirming your order. Please retry payment verification.",
            },
            503,
        )

    @staticmethod
    def verify_payment(
        data: Dict[str, Any],
        user_id: Optional[int],
        session_name: str = "Customer",
        idempotency_key: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """
        Cryptographically verify Razorpay payment signature, honor pending_orders price snapshot,
        and persist order (or enqueue REFUND_REQUIRED if fulfillment cannot be completed).
        """
        razorpay_order_id = data.get("razorpay_order_id") or data.get("order_id")
        razorpay_payment_id = data.get("razorpay_payment_id") or data.get("payment_id")
        razorpay_signature = data.get("razorpay_signature") or data.get("signature")

        # Idempotency check: prevent duplicate verification requests
        if not idempotency_key and razorpay_payment_id:
            idempotency_key = f"rzp_pay_{razorpay_payment_id}"

        if idempotency_key:
            try:
                can_proceed, cached_resp, status_code = IdempotencyService.acquire(idempotency_key, user_id=user_id)
            except Exception as idem_err:
                if CheckoutService._is_transient_failure(idem_err):
                    logger.warning(f"Transient error acquiring idempotency lock during verify_payment: {idem_err}")
                    return CheckoutService._retryable_verify_response(
                        str(razorpay_payment_id) if razorpay_payment_id else None,
                        str(razorpay_order_id) if razorpay_order_id else None,
                    )
                raise
            if not can_proceed:
                return cached_resp or {}, (status_code or 200)

        # 1. Require authenticated session
        if not user_id:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {"success": False, "error": "Unauthorized", "message": "Authentication required. Please log in."},
                401,
            )

        # 2. Missing fields check
        if not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {
                    "success": False,
                    "status": "failure",
                    "error": "Missing fields",
                    "message": "Missing required fields: razorpay_order_id, razorpay_payment_id, razorpay_signature",
                },
                400,
            )

        razorpay_order_id = str(razorpay_order_id)
        razorpay_payment_id = str(razorpay_payment_id)
        razorpay_signature = str(razorpay_signature)

        # 3. Cryptographic signature validation using HMAC-SHA256
        is_valid = PaymentService.verify_payment_signature(
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
        )
        if not is_valid:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {
                    "success": False,
                    "status": "failure",
                    "error": "Signature mismatch",
                    "message": "Invalid payment signature. Transaction rejected.",
                },
                400,
            )

        # 4. Check if order was already recorded (idempotent retry from client or webhook)
        try:
            existing = get_order_by_payment_or_razorpay_id(razorpay_payment_id, razorpay_order_id)
            if existing:
                existing_uid = existing["user_id"] if isinstance(existing, dict) else existing[1]
                if str(existing_uid) != str(user_id):
                    if idempotency_key:
                        IdempotencyService.release(idempotency_key)
                    return (
                        {
                            "success": False,
                            "error": "Forbidden",
                            "message": "Unauthorized: Payment order does not belong to this user",
                        },
                        403,
                    )

                ord_id = existing["order_id"] if isinstance(existing, dict) else existing[0]
                res_payload = {
                    "success": True,
                    "status": "success",
                    "order_id": ord_id,
                    "payment_id": razorpay_payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "message": "Payment already verified and order recorded.",
                }
                if idempotency_key:
                    IdempotencyService.complete(idempotency_key, res_payload, status_code=200)
                return res_payload, 200
        except Exception as db_err:
            if CheckoutService._is_transient_failure(db_err):
                logger.warning(f"Transient error checking existing order for payment {razorpay_payment_id}: {db_err}")
                return CheckoutService._retryable_verify_response(
                    razorpay_payment_id, razorpay_order_id, idempotency_key=idempotency_key
                )
            logger.warning(f"Error checking existing order: {db_err}")

        # 5. Load pending order owned by current user (payment signature is already verified)
        pending = None
        try:
            pending = get_pending_order(razorpay_order_id)
        except Exception as pe:
            if CheckoutService._is_transient_failure(pe):
                logger.warning(f"Transient error loading pending order {razorpay_order_id}: {pe}")
                return CheckoutService._retryable_verify_response(
                    razorpay_payment_id, razorpay_order_id, idempotency_key=idempotency_key
                )
            logger.warning(f"Could not load pending order {razorpay_order_id}: {pe}")

        if not pending:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return CheckoutService._record_refund_or_500(
                payment_id=razorpay_payment_id,
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                amount=0.0,
                reason="No pending order found for verified payment",
                products=[],
                success_payload={
                    "success": False,
                    "refund_status": "INITIATED",
                    "payment_id": razorpay_payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "error": "Missing pending order",
                    "message": "No pending order found for this payment transaction. A refund has been requested.",
                },
                success_status=400,
            )

        pending_user_id = pending.get("user_id")
        if not pending_user_id:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return CheckoutService._record_refund_or_500(
                payment_id=razorpay_payment_id,
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                amount=float(pending.get("total_amount", 0.0)),
                reason="Pending order has no associated user_id",
                products=pending.get("products_data", []),
                success_payload={
                    "success": False,
                    "refund_status": "INITIATED",
                    "payment_id": razorpay_payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "error": "Forbidden",
                    "message": "Unauthorized: Payment order has no valid owner. A refund has been requested.",
                },
                success_status=403,
            )

        if str(pending_user_id) != str(user_id):
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return (
                {
                    "success": False,
                    "error": "Forbidden",
                    "message": "Unauthorized: Payment order does not belong to this user",
                },
                403,
            )

        # Extract cart products strictly from server-created pending_orders snapshot
        # (never fall back to client request body products or prices)
        products = pending.get("products_data", [])
        if isinstance(products, str):
            try:
                products = json.loads(products)
            except (json.JSONDecodeError, TypeError):
                products = []

        if not isinstance(products, list):
            products = []

        pending_total = float(pending.get("total_amount", 0.0))

        if not products:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return CheckoutService._record_refund_or_500(
                payment_id=razorpay_payment_id,
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                amount=pending_total,
                reason="Pending order cart snapshot is empty",
                products=[],
                success_payload={
                    "success": False,
                    "refund_status": "INITIATED",
                    "payment_id": razorpay_payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "error": "Empty cart",
                    "message": "Cart snapshot is empty. A refund has been requested.",
                },
                success_status=400,
            )

        # 6. Use pending_orders price snapshot taken at checkout creation as the authoritative amount.
        # use_snapshot_prices=True is only permitted when products came from a non-empty server-side snapshot.
        snapshot_ok, snapshot_total = CheckoutService._validate_snapshot_total(products, pending_total)
        if snapshot_ok and bool(products):
            final_total = snapshot_total
            use_snapshot_prices = True
        else:
            try:
                valid, err_msg, _subtotal, _fee, catalog_total = PaymentService.calculate_authoritative_total(
                    products, require_catalog=True
                )
            except Exception as cat_err:
                if CheckoutService._is_transient_failure(cat_err):
                    logger.warning(
                        f"Transient catalog error validating payment {razorpay_payment_id} "
                        f"(order {razorpay_order_id}): {cat_err}"
                    )
                    return CheckoutService._retryable_verify_response(
                        razorpay_payment_id, razorpay_order_id, idempotency_key=idempotency_key
                    )
                raise
            if not valid or abs(pending_total - catalog_total) > 0.01:
                reason = (
                    err_msg
                    if not valid
                    else f"Pending amount (₹{pending_total:.2f}) does not match authoritative total (₹{catalog_total:.2f})"
                )
                logger.error(f"Payment verification rejected for order {razorpay_order_id}: {reason}")
                if idempotency_key:
                    IdempotencyService.release(idempotency_key)
                return CheckoutService._record_refund_or_500(
                    payment_id=razorpay_payment_id,
                    razorpay_order_id=razorpay_order_id,
                    user_id=user_id,
                    amount=pending_total,
                    reason=reason,
                    products=products,
                    success_payload={
                        "success": False,
                        "refund_status": "INITIATED",
                        "payment_id": razorpay_payment_id,
                        "razorpay_order_id": razorpay_order_id,
                        "error": "Payment amount mismatch" if valid else err_msg,
                        "message": (
                            "Authorized payment amount does not match authoritative order total. A refund has been requested."
                            if valid
                            else f"{err_msg}. A refund has been requested."
                        ),
                    },
                    success_status=400,
                )
            final_total = catalog_total
            use_snapshot_prices = False

        full_name = pending.get("full_name") or data.get("full_name", "") or session_name
        phone_number = pending.get("phone_number") or data.get("phone_number", "")
        address = pending.get("address") or data.get("address", "")
        city = data.get("city") or (pending.get("city") if pending else None)

        try:
            order_result = OrderService.create_order(
                user_id=user_id,
                full_name=full_name,
                phone_number=phone_number,
                address=address,
                products=products,
                total_amount=final_total,
                payment_method="Razorpay",
                payment_id=razorpay_payment_id,
                status="Paid",
                city=city,
                use_snapshot_prices=use_snapshot_prices,
                raise_on_transient=True,
            )
            success, message, order_id = order_result
        except Exception as order_exc:
            if CheckoutService._is_transient_failure(order_exc):
                logger.warning(
                    f"Transient error fulfilling verified payment {razorpay_payment_id} "
                    f"(order {razorpay_order_id}); asking client to retry: {order_exc}"
                )
                return CheckoutService._retryable_verify_response(
                    razorpay_payment_id, razorpay_order_id, idempotency_key=idempotency_key
                )
            raise

        if not success:
            if getattr(order_result, "retryable", False):
                return CheckoutService._retryable_verify_response(
                    razorpay_payment_id, razorpay_order_id, idempotency_key=idempotency_key
                )

            if idempotency_key:
                IdempotencyService.release(idempotency_key)

            return CheckoutService._record_refund_or_500(
                payment_id=razorpay_payment_id,
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                amount=final_total,
                reason=message or "Post-payment order persistence failed",
                products=products,
                success_payload={
                    "success": False,
                    "refund_status": "INITIATED",
                    "payment_id": razorpay_payment_id,
                    "razorpay_order_id": razorpay_order_id,
                    "error": message,
                    "message": f"Payment captured, but order could not be fulfilled: {message}. An automated full refund has been requested.",
                },
                success_status=422,
            )

        try:
            delete_pending_order(razorpay_order_id)
        except Exception:
            pass

        user_orders = OrderService.get_user_orders(user_id)
        user_order_number = len(user_orders)

        res_payload = {
            "success": True,
            "status": "success",
            "order_id": order_id,
            "user_order_number": user_order_number,
            "payment_id": razorpay_payment_id,
            "razorpay_order_id": razorpay_order_id,
            "message": "Payment verified and order placed successfully!",
        }
        if idempotency_key:
            IdempotencyService.complete(idempotency_key, res_payload, status_code=200)

        return res_payload, 200

    @staticmethod
    def process_razorpay_webhook(
        raw_body: bytes,
        signature: str,
        event_payload: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        """Delegate Razorpay webhook processing to WebhookService for backward compatibility."""
        from services.webhook_service import WebhookService

        return WebhookService.process_razorpay_webhook(
            raw_body=raw_body,
            signature=signature,
            event_payload=event_payload,
        )

    @staticmethod
    def place_cod_order(
        data: Dict[str, Any],
        user_id: int,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """
        Process Cash on Delivery (COD) order placement with idempotency protection.
        Moved verbatim from blueprints/cart.py::place_order.
        """
        if idempotency_key:
            can_proceed, cached_resp, status_code = IdempotencyService.acquire(idempotency_key, user_id=user_id)
            if not can_proceed:
                return cached_resp or {}, (status_code or 200)

        if not data:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return {"success": False, "message": "No data received"}, 400

        full_name = data.get("full_name", "")
        phone_number = data.get("phone_number", "")
        address = data.get("address", "")
        products = data.get("products", [])

        valid, err_msg, subtotal, fee, final_total = PaymentService.calculate_authoritative_total(products)
        if not valid:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return {"success": False, "message": err_msg}, 400

        city = data.get("city")

        success, message, order_id = OrderService.create_order(
            user_id=user_id,
            full_name=full_name,
            phone_number=phone_number,
            address=address,
            products=products,
            total_amount=final_total,
            payment_method=data.get("payment_method", "COD"),
            status="Processing",
            city=city,
        )

        if not success:
            if idempotency_key:
                IdempotencyService.release(idempotency_key)
            return {"success": False, "message": message}, 400

        user_orders = OrderService.get_user_orders(user_id)
        user_order_number = len(user_orders)

        res_payload = {
            "success": True,
            "order_id": order_id,
            "user_order_number": user_order_number,
            "message": message,
        }

        if idempotency_key:
            IdempotencyService.complete(idempotency_key, res_payload, status_code=200)

        return res_payload, 200
