"""
Asynchronous Razorpay HTTP integration using httpx.AsyncClient.

- Managed client lifecycle (created/closed in FastAPI lifespan).
- Strict timeouts and controlled retries for transient network / 5xx errors.
- Cryptographic HMAC-SHA256 verification for payment callbacks and raw-body webhooks.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalServiceError

logger = logging.getLogger(__name__)

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"


class AsyncRazorpayClient:
    """Managed async Razorpay client backed by httpx.AsyncClient."""

    def __init__(self) -> None:
        self._client: Optional[httpx.AsyncClient] = None
        self._key_id: str = ""
        self._key_secret: str = ""
        self._webhook_secret: str = ""
        self._demo_payments: bool = False

    def init(self, settings: Optional[Settings] = None) -> None:
        cfg = settings or get_settings()
        self._key_id = (cfg.RAZORPAY_KEY_ID or "").strip()
        self._key_secret = (cfg.RAZORPAY_KEY_SECRET or "").strip()
        self._webhook_secret = (cfg.RAZORPAY_WEBHOOK_SECRET or "").strip()
        self._demo_payments = bool(cfg.DEMO_PAYMENTS and not cfg.is_production)

        if self._client is None:
            auth = (self._key_id, self._key_secret) if (self._key_id and self._key_secret) else None
            self._client = httpx.AsyncClient(
                base_url=RAZORPAY_API_BASE,
                auth=auth,
                timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def is_configured(self) -> bool:
        return bool(self._key_id and self._key_secret)

    @property
    def is_demo_mode(self) -> bool:
        return self._demo_payments and not self.is_configured

    @property
    def key_id(self) -> str:
        return self._key_id or ("rzp_test_demo" if self._demo_payments else "")

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        max_attempts: int = 3,
    ) -> Dict[str, Any]:
        if self._client is None:
            self.init()
        assert self._client is not None

        last_exc: Optional[Exception] = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = await self._client.request(method, path, json=json_body, headers=headers)
                if response.status_code >= 500 and attempt < max_attempts:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                if response.status_code >= 400:
                    logger.error(
                        "Razorpay API error %s on %s %s: %s",
                        response.status_code,
                        method,
                        path,
                        response.text[:300],
                    )
                    raise ExternalServiceError(
                        "Payment gateway rejected the request.",
                        code="PAYMENT_GATEWAY_ERROR",
                    )
                return response.json()
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < max_attempts:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                logger.error("Razorpay transport error after %d attempts: %s", attempt, exc)
                raise ExternalServiceError(
                    "Payment gateway is temporarily unreachable.",
                    code="PAYMENT_GATEWAY_UNAVAILABLE",
                ) from exc

        raise ExternalServiceError(
            "Payment gateway request failed.",
            code="PAYMENT_GATEWAY_UNAVAILABLE",
        ) from last_exc

    async def create_order(
        self,
        *,
        amount_paise: int,
        currency: str = "INR",
        receipt: Optional[str] = None,
        notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Create a Razorpay order (or simulated demo order when DEMO_PAYMENTS=true in non-prod)."""
        if self.is_demo_mode:
            return {
                "id": f"order_demo_{secrets.token_hex(8)}",
                "amount": amount_paise,
                "currency": currency,
                "receipt": receipt or "",
                "status": "created",
                "demo_mode": True,
            }

        if not self.is_configured:
            raise ExternalServiceError(
                "Payment gateway credentials are not configured.",
                code="PAYMENT_GATEWAY_NOT_CONFIGURED",
            )

        payload: Dict[str, Any] = {
            "amount": int(amount_paise),
            "currency": currency,
            "payment_capture": 1,
        }
        if receipt:
            payload["receipt"] = receipt[:40]
        if notes:
            payload["notes"] = notes

        return await self._request_with_retry("POST", "/orders", json_body=payload)

    async def get_refunds_for_payment(self, payment_id: str) -> List[Dict[str, Any]]:
        """Fetch existing refunds recorded on Razorpay for `payment_id`."""
        if self.is_demo_mode or not self.is_configured:
            return []
        data = await self._request_with_retry("GET", f"/payments/{payment_id}/refunds")
        items = data.get("items")
        return list(items) if isinstance(items, list) else []

    async def _find_existing_refund(
        self,
        *,
        payment_id: str,
        amount_paise: Optional[int],
        refund_key: str,
    ) -> Optional[Dict[str, Any]]:
        refunds = await self.get_refunds_for_payment(payment_id)
        for refund in refunds:
            status = str(refund.get("status") or "").lower()
            if status == "failed":
                continue
            notes = refund.get("notes")
            note_key = notes.get("idempotency_key") if isinstance(notes, dict) else None
            if refund.get("receipt") == refund_key or note_key == refund_key:
                return refund
            if amount_paise is not None and refund.get("amount") == int(amount_paise):
                return refund
        return None

    async def initiate_refund(
        self,
        *,
        payment_id: str,
        amount_paise: Optional[int] = None,
        notes: Optional[Dict[str, str]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Initiate an automated refund via Razorpay Refunds API with idempotency protection."""
        refund_key = (idempotency_key or f"dd_rfnd_{payment_id}").strip()[:40]
        if self.is_demo_mode:
            return {
                "id": f"rfnd_demo_{secrets.token_hex(8)}",
                "payment_id": payment_id,
                "amount": amount_paise,
                "receipt": refund_key,
                "status": "processed",
                "demo_mode": True,
            }

        if not self.is_configured:
            raise ExternalServiceError(
                "Payment gateway credentials are not configured for refund.",
                code="PAYMENT_GATEWAY_NOT_CONFIGURED",
            )

        existing = await self._find_existing_refund(
            payment_id=payment_id,
            amount_paise=amount_paise,
            refund_key=refund_key,
        )
        if existing is not None:
            logger.info(
                "Existing Razorpay refund id=%s already present for payment_id=%s; skipping POST.",
                existing.get("id"),
                payment_id,
            )
            return existing

        payload: Dict[str, Any] = {"receipt": refund_key}
        if amount_paise is not None:
            payload["amount"] = int(amount_paise)
        merged_notes = dict(notes or {})
        merged_notes.setdefault("idempotency_key", refund_key)
        payload["notes"] = merged_notes

        try:
            return await self._request_with_retry(
                "POST",
                f"/payments/{payment_id}/refund",
                json_body=payload,
                headers={"X-Razorpay-Idempotency": refund_key},
                max_attempts=1,
            )
        except ExternalServiceError as exc:
            # Verify whether Razorpay created the refund before the read timeout / 5xx occurred
            try:
                recovered = await self._find_existing_refund(
                    payment_id=payment_id,
                    amount_paise=amount_paise,
                    refund_key=refund_key,
                )
            except ExternalServiceError:
                recovered = None
            if recovered is not None:
                logger.info(
                    "Recovered Razorpay refund id=%s for payment_id=%s after POST error.",
                    recovered.get("id"),
                    payment_id,
                )
                return recovered
            raise exc

    def verify_payment_signature(
        self, *, razorpay_order_id: str, razorpay_payment_id: str, razorpay_signature: str
    ) -> bool:
        """Verify Razorpay Checkout callback HMAC-SHA256 signature."""
        if not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            return False
        if self.is_demo_mode and razorpay_order_id.startswith("order_demo_"):
            return True
        if not self._key_secret:
            return False

        message = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
        expected = hmac.new(self._key_secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, razorpay_signature.strip())

    def verify_webhook_signature(
        self, *, raw_body: bytes, signature: str, secret_override: Optional[str] = None
    ) -> bool:
        """Verify Razorpay Webhook HMAC-SHA256 signature on exact raw request bytes."""
        secret = (secret_override if secret_override is not None else self._webhook_secret).strip()
        if not secret or not signature or not raw_body:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip())


razorpay_client = AsyncRazorpayClient()
