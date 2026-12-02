"""
Tests for automatic REFUND_REQUIRED outbox event recording when order creation fails post-payment.
"""

import json
import pytest
from unittest.mock import patch
from app import create_app
from core.database import get_db_connection
from psycopg2.extras import RealDictCursor
from repositories.order_repository import save_pending_order
from services.auth_service import AuthService


@pytest.fixture
def client():
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["DEMO_PAYMENTS"] = True
    with app.test_client() as c:
        with app.app_context():
            yield c


def test_refund_required_outbox_event_on_order_creation_failure(client, monkeypatch):
    """
    When a payment signature is verified (payment captured) but OrderService.create_order fails
    (e.g., flash-sale stock depletion), a REFUND_REQUIRED event must be atomically recorded in outbox_events.
    """
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    # 1. Setup user
    _, _, user_id = AuthService.register_user("Refund Tester", "refund_tester@example.com", "Password@1234")

    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Refund Tester"
        sess["email"] = "refund_tester@example.com"
        sess["user_role"] = "customer"

    # 2. Setup product and pending order
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    rzp_order_id = "order_refund_test_999"
    rzp_pay_id = "pay_refund_test_888"
    demo_sig = f"demo_auto_verified_{rzp_order_id}"
    cart = [{"product_id": pid, "name": pname, "price": price, "quantity": 1}]

    final_total = price + 30.00  # including delivery fee for subtotal < 500
    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=user_id,
        full_name="Refund Tester",
        phone_number="9876543210",
        address="456 Refund St",
        products=cart,
        total_amount=final_total,
    )

    # 3. Mock OrderService.create_order to simulate failure (e.g. stock exhausted)
    with patch("services.order_service.OrderService.create_order", return_value=(False, "Insufficient stock", None)):
        res = client.post(
            "/api/verify-payment",
            json={
                "razorpay_order_id": rzp_order_id,
                "razorpay_payment_id": rzp_pay_id,
                "razorpay_signature": demo_sig,
                "products": cart,
                "full_name": "Refund Tester",
                "phone_number": "9876543210",
                "address": "456 Refund St",
            },
        )

    # Response must clearly communicate refund initiated
    assert res.status_code in (400, 422, 500)
    data = res.get_json()
    assert data["success"] is False
    assert "refund" in data.get("message", "").lower() or data.get("refund_status") == "INITIATED"

    # Check that REFUND_REQUIRED event exists in outbox_events table
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()

    assert len(rows) >= 1
    refund_event = next(
        r for r in rows if (r["aggregate_id"] if isinstance(r, dict) else r["aggregate_id"]) == rzp_pay_id
    )
    payload = (
        json.loads(refund_event["payload"]) if isinstance(refund_event["payload"], str) else refund_event["payload"]
    )
    assert payload["payment_id"] == rzp_pay_id
    assert payload["user_id"] == user_id
    assert "Insufficient stock" in payload["reason"]


def test_verify_payment_honors_snapshot_price_after_admin_price_change(client, monkeypatch):
    """
    If an admin changes a product's price between checkout creation and Razorpay verify_payment,
    verify_payment must honor the pending_orders price snapshot (creating the order at the snapshot
    price) or enqueue a REFUND_REQUIRED outbox row — never returning a bare 400 with no order and no refund.
    """
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Snapshot Tester", "snapshot_tester@example.com", "Password@1234")

    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Snapshot Tester"
        sess["email"] = "snapshot_tester@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            original_price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    rzp_order_id = "order_price_change_101"
    rzp_pay_id = "pay_price_change_101"
    demo_sig = f"demo_auto_verified_{rzp_order_id}"
    snapshot_cart = [{"product_id": pid, "name": pname, "price": original_price, "quantity": 1}]
    expected_total = original_price if original_price >= 500.0 else original_price + 30.0

    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=user_id,
        full_name="Snapshot Tester",
        phone_number="9876543210",
        address="100 Snapshot Lane",
        products=snapshot_cart,
        total_amount=expected_total,
    )

    # Admin raises product price while customer is completing 3DS
    new_price = original_price + 75.0
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE products SET price = %s WHERE product_id = %s", (new_price, pid))

    res = client.post(
        "/api/verify-payment",
        json={
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": rzp_pay_id,
            "razorpay_signature": demo_sig,
        },
    )

    assert res.status_code == 200
    data = res.get_json()
    assert data["success"] is True
    order_id = data["order_id"]
    assert order_id is not None

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT total_amount FROM orders WHERE order_id = %s", (order_id,))
            order_row = cur.fetchone()
    assert abs(float(order_row["total_amount"]) - expected_total) < 0.01


def test_refund_outbox_db_failure_returns_500_without_initiated(client, monkeypatch, caplog):
    """
    If persisting the REFUND_REQUIRED outbox row fails (e.g. DB error), verify_payment must
    return HTTP 500, log the Razorpay payment_id at ERROR level, and never return refund_status='INITIATED'.
    """
    import logging

    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Outbox Fail Tester", "outbox_fail@example.com", "Password@1234")

    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Outbox Fail Tester"
        sess["email"] = "outbox_fail@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    rzp_order_id = "order_outbox_fail_500"
    rzp_pay_id = "pay_outbox_fail_500"
    demo_sig = f"demo_auto_verified_{rzp_order_id}"
    cart = [{"product_id": pid, "name": pname, "price": price, "quantity": 1}]
    total = price if price >= 500.0 else price + 30.0

    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=user_id,
        full_name="Outbox Fail Tester",
        phone_number="9876543210",
        address="500 Error Blvd",
        products=cart,
        total_amount=total,
    )

    with caplog.at_level(logging.ERROR, logger="services.checkout_service"):
        with (
            patch("services.order_service.OrderService.create_order", return_value=(False, "Insufficient stock", None)),
            patch("services.outbox_service.OutboxService.record_event", side_effect=RuntimeError("DB connection lost")),
        ):
            res = client.post(
                "/api/verify-payment",
                json={
                    "razorpay_order_id": rzp_order_id,
                    "razorpay_payment_id": rzp_pay_id,
                    "razorpay_signature": demo_sig,
                },
            )

    assert res.status_code == 500
    data = res.get_json()
    assert data["success"] is False
    assert data.get("refund_status") != "INITIATED"
    assert "INITIATED" not in json.dumps(data)
    assert rzp_pay_id in caplog.text


def test_record_refund_required_outbox_is_idempotent():
    """Calling record_refund_required_outbox twice for one payment_id yields exactly one row."""
    from services.checkout_service import CheckoutService

    payment_id = "pay_idem_double_call_001"
    first_event_id = CheckoutService.record_refund_required_outbox(
        payment_id=payment_id,
        razorpay_order_id="order_idem_001",
        user_id=2,
        amount=150.0,
        reason="Insufficient stock",
        products=[],
    )
    second_event_id = CheckoutService.record_refund_required_outbox(
        payment_id=payment_id,
        razorpay_order_id="order_idem_001",
        user_id=2,
        amount=150.0,
        reason="Insufficient stock retry",
        products=[],
    )

    assert first_event_id is not None and first_event_id.startswith("evt_")
    assert second_event_id is None

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (payment_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1
    assert rows[0]["event_id"] == first_event_id


def test_verify_payment_retry_yields_single_refund_row(client, monkeypatch):
    """Retrying /api/verify-payment for the same payment_id returns INITIATED and creates only one refund row."""
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Retry Refund", "retry_refund@example.com", "Password@1234")

    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Retry Refund"
        sess["email"] = "retry_refund@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    rzp_order_id = "order_retry_refund_002"
    rzp_pay_id = "pay_retry_refund_002"
    demo_sig = f"demo_auto_verified_{rzp_order_id}"
    cart = [{"product_id": pid, "name": pname, "price": price, "quantity": 1}]
    total = price if price >= 500.0 else price + 30.0

    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=user_id,
        full_name="Retry Refund",
        phone_number="9876543210",
        address="123 Retry Rd",
        products=cart,
        total_amount=total,
    )

    payload = {
        "razorpay_order_id": rzp_order_id,
        "razorpay_payment_id": rzp_pay_id,
        "razorpay_signature": demo_sig,
    }
    with patch("services.order_service.OrderService.create_order", return_value=(False, "Out of stock", None)):
        res1 = client.post("/api/verify-payment", json=payload)
        res2 = client.post("/api/verify-payment", json=payload)

    assert res1.status_code == 422
    assert res1.get_json()["refund_status"] == "INITIATED"
    assert res2.status_code == 422
    assert res2.get_json()["refund_status"] == "INITIATED"

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (rzp_pay_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1


def test_webhook_replay_yields_single_refund_row(client, monkeypatch):
    """Replaying a payment.captured webhook for the same payment_id yields exactly one REFUND_REQUIRED row."""
    import hashlib
    import hmac
    from core.config import Config

    webhook_secret = "test_webhook_secret_idem_f4"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", webhook_secret)

    _, _, user_id = AuthService.register_user("Webhook Replay", "wh_replay@example.com", "Password@1234")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    rzp_order_id = "order_wh_replay_003"
    rzp_pay_id = "pay_wh_replay_003"
    cart = [{"product_id": pid, "name": pname, "price": price, "quantity": 1}]
    total = price if price >= 500.0 else price + 30.0

    save_pending_order(
        razorpay_order_id=rzp_order_id,
        user_id=user_id,
        full_name="Webhook Replay",
        phone_number="9876543210",
        address="789 Replay Ave",
        products=cart,
        total_amount=total,
    )

    event = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": rzp_pay_id,
                    "order_id": rzp_order_id,
                    "amount": int(round(total * 100)),
                }
            }
        },
    }
    raw_body = json.dumps(event).encode("utf-8")
    sig = hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    with patch("services.order_service.OrderService.create_order", return_value=(False, "Out of stock", None)):
        client.post(
            "/api/razorpay-webhook",
            data=raw_body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": sig},
        )
        client.post(
            "/api/razorpay-webhook",
            data=raw_body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": sig},
        )

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (rzp_pay_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1
