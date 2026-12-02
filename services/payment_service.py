"""
Payment service providing Razorpay payment integration, order creation,
and cryptographic signature verification.
"""

import os
from decimal import Decimal
import hashlib
import hmac
import logging
from typing import Optional, Dict, Any, Tuple, List
import requests
from core.config import Config
from services.currency_service import CurrencyService

logger = logging.getLogger(__name__)


class PaymentService:
    """Service handling Razorpay payment order initialization and verification."""

    BASE_URL = "https://api.razorpay.com/v1"

    @classmethod
    def get_credentials(cls) -> Tuple[str, str]:
        """Retrieve Razorpay Key ID and Secret from application configuration."""
        key_id = Config.RAZORPAY_KEY_ID
        key_secret = Config.RAZORPAY_KEY_SECRET
        return key_id, key_secret

    @classmethod
    def calculate_authoritative_total(
        cls, products: List[Dict[str, Any]], require_catalog: bool = True
    ) -> Tuple[bool, str, float, float, float]:
        """
        Authoritatively calculates subtotal, delivery fee, and final payable amount
        using exact Decimal precision to prevent client-side price tampering and rounding anomalies.

        Returns:
            Tuple of (success, message, subtotal, delivery_fee, final_total)
        """
        if not products or not isinstance(products, list):
            return False, "Cart cannot be empty", 0.0, 0.0, 0.0

        from services.product_service import ProductService

        subtotal_dec = Decimal("0.00")
        DELIVERY_THRESHOLD = Decimal("500.00")
        DELIVERY_FEE = Decimal("30.00")

        for item in products:
            if not isinstance(item, dict):
                return False, "Invalid product data format", 0.0, 0.0, 0.0

            try:
                quantity = int(item.get("quantity", 1))
                if quantity <= 0:
                    return False, f"Invalid quantity for item: {item.get('name', 'product')}", 0.0, 0.0, 0.0

                prod_id = item.get("id") or item.get("product_id")
                name = item.get("name")
                prod = None

                # 1. Query catalog by ID if provided
                if prod_id is not None:
                    try:
                        prod = ProductService.get_product(int(prod_id))
                    except (ValueError, TypeError):
                        prod = None

                # 2. Query catalog by name if not found by ID
                if not prod and name:
                    try:
                        prod = ProductService.get_product_by_name(name)
                    except (ValueError, KeyError, TypeError):
                        prod = None

                if prod and "price" in prod:
                    dec_price = CurrencyService.to_decimal(prod["price"])
                    item["price"] = float(dec_price)
                    item["product_id"] = prod.get("product_id") or prod.get("id")
                    item["name"] = prod.get("name", name)
                    item["image"] = prod.get("image_path") or item.get("image", "/static/logo1.webp")
                elif require_catalog:
                    identifier = name or (f"ID #{prod_id}" if prod_id else "item")
                    return False, f"Product '{identifier}' not found in catalog", 0.0, 0.0, 0.0
                else:
                    dec_price = CurrencyService.to_decimal(item.get("price", 0))

                if dec_price <= Decimal("0.00"):
                    return False, f"Invalid price or quantity for item: {item.get('name', 'product')}", 0.0, 0.0, 0.0

                item_subtotal_dec = CurrencyService.round_money(dec_price * Decimal(quantity))
                item["subtotal"] = float(item_subtotal_dec)
                subtotal_dec += item_subtotal_dec

            except (ValueError, TypeError):
                return False, "Invalid product data format", 0.0, 0.0, 0.0

        # Business Rule: Free delivery for orders >= Rs. 500, else Rs. 30 delivery charge
        delivery_fee_dec = Decimal("0.00") if subtotal_dec >= DELIVERY_THRESHOLD else DELIVERY_FEE
        final_total_dec = CurrencyService.round_money(subtotal_dec + delivery_fee_dec)
        subtotal_dec = CurrencyService.round_money(subtotal_dec)

        return True, "", float(subtotal_dec), float(delivery_fee_dec), float(final_total_dec)

    @classmethod
    def create_order(
        cls,
        amount_in_paise: int,
        receipt: Optional[str] = None,
        currency: str = "INR",
        notes: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]], int]:
        """
        Create a new Razorpay Order on Razorpay servers.

        Args:
            amount_in_paise: Order amount in paise (1 INR = 100 paise). Minimum: 100 paise.
            receipt: Internal receipt or order identifier.
            currency: Currency code (default: 'INR').
            notes: Optional dictionary of metadata notes.

        Returns:
            Tuple of (success, message, razorpay_order_dict, http_status_code).
        """
        key_id, key_secret = cls.get_credentials()
        if not key_id or not key_secret:
            logger.error("Razorpay API credentials not configured.")
            return False, "Razorpay API credentials not configured", None, 500

        # Validate minimum amount (>= 100 paise per Razorpay specification)
        try:
            amount_val = int(amount_in_paise)
        except (ValueError, TypeError):
            return False, "Invalid amount format. Must be an integer representing paise.", None, 400

        if amount_val < 100:
            return False, "Amount must be at least 100 paise", None, 400

        payload: Dict[str, Any] = {
            "amount": amount_val,
            "currency": currency or "INR",
            "receipt": receipt or "rcpt_order",
            "payment_capture": 1,
            "notes": notes or {"app": "DailyDrop"},
        }

        try:
            response = requests.post(f"{cls.BASE_URL}/orders", auth=(key_id, key_secret), json=payload, timeout=15)

            if response.status_code == 200:
                data = response.json()
                logger.info(f"Created Razorpay order: {data.get('id')} for amount: {amount_val} paise")
                return True, "Razorpay order created successfully", data, 200
            elif response.status_code == 401:
                logger.error(f"Razorpay authentication failure (401): {response.text}")
                return False, "Razorpay authentication failed: Invalid Key or Secret", None, 401
            else:
                error_msg = f"Razorpay API Error {response.status_code}: {response.text}"
                logger.error(error_msg)
                return False, f"Failed to create order with Razorpay: {response.status_code}", None, 500

        except requests.RequestException as e:
            logger.error(f"Network error communicating with Razorpay: {e}")
            return False, "Payment gateway connection error", None, 500

    @classmethod
    def create_razorpay_order(
        cls, amount: float, receipt: str, notes: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """
        Backwards-compatible helper accepting amount in Rupees (INR).
        Converts Rupees to paise and delegates to create_order.
        """
        amount_in_paise = CurrencyService.to_paise(amount)
        success, message, data, _ = cls.create_order(
            amount_in_paise=amount_in_paise, receipt=receipt, currency="INR", notes=notes
        )
        return success, message, data

    @classmethod
    def verify_payment_signature(
        cls, razorpay_order_id: str, razorpay_payment_id: str, razorpay_signature: str
    ) -> bool:
        """
        Verify Razorpay cryptographic payment signature using HMAC SHA256.

        Algorithm:
            HMAC-SHA256(order_id + "|" + payment_id, KEY_SECRET)
            Compare generated signature with razorpay_signature

        Args:
            razorpay_order_id: The order ID returned during creation (order_xxx).
            razorpay_payment_id: The payment ID returned upon client checkout (pay_xxx).
            razorpay_signature: The hexadecimal signature returned from Razorpay Checkout.

        Returns:
            True if signature matches mathematically, False otherwise.
        """
        _, key_secret = cls.get_credentials()
        if not key_secret or not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            logger.warning("Missing required arguments for payment signature verification")
            return False

        # Only accept simulated demo signatures if explicit DEMO_PAYMENTS flag is enabled (demo environments only, never production)
        demo_flag = os.getenv("DEMO_PAYMENTS")
        if demo_flag is not None:
            demo_enabled = demo_flag.lower() in ("true", "1", "yes")
        else:
            demo_enabled = bool(getattr(Config, "DEMO_PAYMENTS", False))

        if demo_enabled and razorpay_signature == f"demo_auto_verified_{razorpay_order_id}":
            logger.info(f"Verified demo payment signature for simulated checkout order {razorpay_order_id}")
            return True

        message = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
        secret_bytes = key_secret.encode("utf-8")

        expected_signature = hmac.new(secret_bytes, message, hashlib.sha256).hexdigest()

        # Constant-time comparison to prevent timing attacks
        is_valid = hmac.compare_digest(expected_signature, razorpay_signature)
        if not is_valid:
            logger.warning(
                f"Invalid Razorpay payment signature for order {razorpay_order_id}, " f"payment {razorpay_payment_id}."
            )
        else:
            logger.info(f"Successfully verified payment signature for payment {razorpay_payment_id}")

        return is_valid

    @classmethod
    def verify_webhook_signature(cls, raw_body: bytes, signature: str) -> bool:
        """
        Verify Razorpay Webhook cryptographic signature using HMAC SHA256.

        Algorithm:
            HMAC-SHA256(request.data, WEBHOOK_SECRET)
            Compare generated signature with X-Razorpay-Signature header.

        Args:
            raw_body: The raw request bytes from request.get_data().
            signature: The hexadecimal signature from X-Razorpay-Signature header.

        Returns:
            True if signature matches mathematically, False otherwise.
        """
        webhook_secret = getattr(Config, "RAZORPAY_WEBHOOK_SECRET", "") or ""
        if not webhook_secret:
            logger.error("RAZORPAY_WEBHOOK_SECRET is not configured; rejecting webhook signature verification")
            return False
        if not signature or not raw_body:
            logger.warning("Missing signature or body for webhook signature verification")
            return False

        secret_bytes = webhook_secret.encode("utf-8")
        expected_signature = hmac.new(secret_bytes, raw_body, hashlib.sha256).hexdigest()

        is_valid = hmac.compare_digest(expected_signature, signature)
        if not is_valid:
            logger.warning("Invalid Razorpay webhook signature.")
        else:
            logger.info("Successfully verified Razorpay webhook signature")
        return is_valid

    @classmethod
    def initiate_refund(
        cls,
        payment_id: str,
        amount_rupees: Optional[float] = None,
        reason: str = "",
        idempotency_key: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """
        Initiate a refund via Razorpay for a captured payment.

        In production, requires configured Razorpay credentials and calls the Razorpay
        Refunds API. In development/testing without gateway credentials, logs and returns
        a deterministic simulated refund record so outbox relay flows remain testable.
        """
        if not payment_id:
            return False, "payment_id is required to initiate a refund", None

        key_id, key_secret = cls.get_credentials()
        env = os.getenv("FLASK_ENV", "development").strip().lower()

        if not key_id or not key_secret:
            if env == "production":
                logger.error(
                    "Razorpay credentials not configured; cannot initiate refund for payment %s",
                    payment_id,
                )
                return False, "Razorpay API credentials not configured", None
            logger.info(
                "Simulated refund initiated (no Razorpay credentials in %s) for payment %s "
                "(amount=%s, key=%s, reason=%s)",
                env,
                payment_id,
                amount_rupees,
                idempotency_key,
                reason,
            )
            return (
                True,
                "Simulated refund initiated",
                {
                    "status": "simulated",
                    "payment_id": payment_id,
                    "amount_rupees": amount_rupees,
                    "idempotency_key": idempotency_key,
                },
            )

        payload: Dict[str, Any] = {"notes": {"reason": reason or "Automated outbox refund"}}
        if idempotency_key:
            payload["notes"]["idempotency_key"] = idempotency_key
            payload["receipt"] = str(idempotency_key)[:40]
        if amount_rupees is not None:
            amount_paise = CurrencyService.to_paise(amount_rupees)
            if amount_paise > 0:
                payload["amount"] = amount_paise

        try:
            response = requests.post(
                f"{cls.BASE_URL}/payments/{payment_id}/refund",
                auth=(key_id, key_secret),
                json=payload,
                timeout=15,
            )
            if response.status_code in (200, 201):
                data = response.json()
                logger.info(
                    "Razorpay refund initiated for payment %s (refund_id=%s, key=%s)",
                    payment_id,
                    data.get("id"),
                    idempotency_key,
                )
                return True, "Refund initiated successfully", data
            logger.error(
                "Razorpay refund API error %s for payment %s: %s",
                response.status_code,
                payment_id,
                response.text,
            )
            return False, f"Razorpay refund API error {response.status_code}", None
        except requests.RequestException as exc:
            logger.error("Network error initiating refund for payment %s: %s", payment_id, exc)
            return False, f"Payment gateway connection error: {exc}", None

    @staticmethod
    def validate_snapshot_total(products: Any, pending_total: float) -> Tuple[bool, float]:
        """
        Validate that pending_orders carries a complete, internally consistent price snapshot
        captured at checkout creation (sum(item.price * qty) + delivery_fee == pending_total).
        """
        from decimal import InvalidOperation
        from services.catalog_validation_service import DELIVERY_FEE, DELIVERY_THRESHOLD, FREE_FEE

        if not isinstance(products, list) or not products or pending_total <= 0:
            return False, 0.0

        subtotal = Decimal("0.00")
        for item in products:
            if not isinstance(item, dict) or item.get("price") is None:
                return False, 0.0
            try:
                price_dec = CurrencyService.to_decimal(item["price"])
                qty = int(item.get("quantity", 1))
            except (ValueError, TypeError, InvalidOperation):
                return False, 0.0
            if price_dec <= Decimal("0.00") or qty <= 0:
                return False, 0.0
            subtotal += CurrencyService.round_money(price_dec * Decimal(qty))

        fee = FREE_FEE if subtotal >= DELIVERY_THRESHOLD else DELIVERY_FEE
        snapshot_total = float(CurrencyService.round_money(subtotal + fee))
        if abs(snapshot_total - float(pending_total)) > 0.01:
            return False, 0.0
        return True, snapshot_total
