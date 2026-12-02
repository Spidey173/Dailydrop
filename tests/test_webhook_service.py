"""
Unit and integration tests for WebhookService and backward-compatible CheckoutService delegation.
"""

import hashlib
import hmac
import json

from core.config import Config
from repositories.order_repository import get_pending_order, save_pending_order
from services.checkout_service import CheckoutService
from services.order_service import OrderService
from services.payment_service import PaymentService
from services.webhook_service import WebhookService


def test_webhook_service_direct_and_checkout_delegation(monkeypatch):
    """WebhookService handles recovery directly and CheckoutService.process_razorpay_webhook delegates cleanly."""
    secret = "wh_service_direct_secret_123"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    rzp_order_id = "order_wh_svc_direct_001"
    rzp_payment_id = "pay_wh_svc_direct_001"
    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=1,
        full_name="Webhook Direct User",
        phone_number="9876543210",
        address="101 Service Lane",
        products=[{"product_id": 251, "name": "Brown Bread", "price": 40.0, "quantity": 2}],
        total_amount=110.0,
    )

    event_payload = {
        "entity": "event",
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {"id": rzp_payment_id, "order_id": rzp_order_id, "amount": 11000, "status": "captured"}
            }
        },
    }
    raw_body = json.dumps(event_payload).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    body, status = WebhookService.process_razorpay_webhook(
        raw_body=raw_body,
        signature=sig,
        event_payload=event_payload,
    )
    assert status == 200
    assert body["status"] == "order_recovered"
    recovered_order_id = body["order_id"]
    assert get_pending_order(rzp_order_id) is None

    # Replay via CheckoutService thin delegator returns idempotent already_processed
    delegated_body, delegated_status = CheckoutService.process_razorpay_webhook(
        raw_body=raw_body,
        signature=sig,
        event_payload=event_payload,
    )
    assert delegated_status == 200
    assert delegated_body["status"] == "already_processed"
    assert delegated_body["order_id"] == recovered_order_id

    orders = OrderService.get_user_orders(1)
    assert any(o["order_id"] == recovered_order_id for o in orders)


def test_webhook_service_payment_failed_and_invalid_signature(monkeypatch):
    """WebhookService rejects bad signatures and acknowledges payment.failed safely."""
    secret = "wh_service_failed_event_456"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    event_payload = {
        "event": "payment.failed",
        "payload": {"payment": {"entity": {"order_id": "order_failed_123", "error_description": "Insufficient funds"}}},
    }
    raw_body = json.dumps(event_payload).encode("utf-8")
    valid_sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    bad_body, bad_status = WebhookService.process_razorpay_webhook(raw_body, "bad_sig", event_payload)
    assert bad_status == 400
    assert bad_body["status"] == "failure"

    ok_body, ok_status = WebhookService.process_razorpay_webhook(raw_body, valid_sig, event_payload)
    assert ok_status == 200
    assert ok_body["status"] == "acknowledged"
    assert ok_body["event"] == "payment.failed"


def test_payment_service_validate_snapshot_total():
    """Shared snapshot total validator rejects malformed items and confirms exact totals."""
    valid_items = [{"name": "Item", "price": 120.0, "quantity": 2}]
    ok, total = PaymentService.validate_snapshot_total(valid_items, 270.0)
    assert ok is True
    assert total == 270.0

    bad_ok, _ = PaymentService.validate_snapshot_total(valid_items, 999.0)
    assert bad_ok is False
    assert PaymentService.validate_snapshot_total([], 100.0) == (False, 0.0)
