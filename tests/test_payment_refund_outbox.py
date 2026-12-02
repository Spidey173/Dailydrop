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
            "/api/v1/payment/webhook",
            data=raw_body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": sig},
        )
        client.post(
            "/api/v1/payment/webhook",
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


def _signed_webhook_post(client, secret: str, event: dict):
    import hashlib
    import hmac

    raw_body = json.dumps(event).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return client.post(
        "/api/v1/payment/webhook",
        data=raw_body,
        content_type="application/json",
        headers={"X-Razorpay-Signature": sig},
    )


def test_webhook_no_pending_order_enqueues_refund_and_replay_is_idempotent(client, monkeypatch):
    """F5: payment.captured with no pending order enqueues REFUND_REQUIRED (paise->rupees) and replay yields 1 row."""
    from core.config import Config

    secret = "wh_secret_f5_no_pending"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    pay_id = "pay_f5_no_pending_001"
    order_id = "order_f5_no_pending_001"
    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": 24550}}},
    }

    res1 = _signed_webhook_post(client, secret, event)
    res2 = _signed_webhook_post(client, secret, event)

    assert res1.status_code == 200
    assert res1.get_json()["refund_required"] is True
    assert res2.status_code == 200
    assert res2.get_json()["refund_required"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (pay_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"]) if isinstance(rows[0]["payload"], str) else rows[0]["payload"]
    assert payload["payment_id"] == pay_id
    assert abs(float(payload["amount"]) - 245.50) < 0.01


def test_webhook_missing_order_id_enqueues_refund(client, monkeypatch):
    """F5: payment.captured missing rzp_order_id enqueues REFUND_REQUIRED using gateway payload amount."""
    from core.config import Config

    secret = "wh_secret_f5_no_order_id"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    pay_id = "pay_f5_missing_ord_002"
    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "amount": 19900}}},
    }

    res = _signed_webhook_post(client, secret, event)
    assert res.status_code == 200
    assert res.get_json()["refund_required"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (pay_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"]) if isinstance(rows[0]["payload"], str) else rows[0]["payload"]
    assert payload["payment_id"] == pay_id
    assert abs(float(payload["amount"]) - 199.00) < 0.01


def test_webhook_invalid_pending_items_enqueues_refund(client, monkeypatch):
    """F5: pending order with empty/invalid items enqueues REFUND_REQUIRED instead of returning bare acknowledged."""
    from core.config import Config

    secret = "wh_secret_f5_bad_items"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    _, _, user_id = AuthService.register_user("Bad Items WH", "wh_bad_items@example.com", "Password@1234")
    order_id = "order_f5_bad_items_003"
    pay_id = "pay_f5_bad_items_003"

    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="Bad Items WH",
        phone_number="9876543210",
        address="100 Bad Items St",
        products=[],
        total_amount=120.0,
    )

    event = {
        "event": "order.paid",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": 12000}}},
    }
    res = _signed_webhook_post(client, secret, event)
    assert res.status_code == 200
    assert res.get_json()["refund_required"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (pay_id,),
            )
            rows = cur.fetchall()

    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"]) if isinstance(rows[0]["payload"], str) else rows[0]["payload"]
    assert abs(float(payload["amount"]) - 120.00) < 0.01


def test_webhook_refund_db_failure_returns_500_for_retry(client, monkeypatch):
    """F5: if persisting REFUND_REQUIRED fails in webhook, return HTTP 500 so Razorpay retries."""
    from core.config import Config

    secret = "wh_secret_f5_db_fail"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    event = {
        "event": "payment.captured",
        "payload": {
            "payment": {"entity": {"id": "pay_f5_dbfail_004", "order_id": "order_f5_dbfail_004", "amount": 5000}}
        },
    }
    with patch("services.outbox_service.OutboxService.record_event", side_effect=RuntimeError("DB down")):
        res = _signed_webhook_post(client, secret, event)

    assert res.status_code == 500
    assert res.get_json()["refund_status"] == "FAILED"


def test_webhook_recovery_uses_snapshot_prices(client, monkeypatch):
    """F5: webhook order recovery passes use_snapshot_prices=True when pending snapshot is valid."""
    from core.config import Config

    secret = "wh_secret_f5_snapshot"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    _, _, user_id = AuthService.register_user("WH Snapshot", "wh_snapshot@example.com", "Password@1234")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            orig_price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = "order_f5_snap_005"
    pay_id = "pay_f5_snap_005"
    expected_total = orig_price if orig_price >= 500.0 else orig_price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="WH Snapshot",
        phone_number="9876543210",
        address="200 Snapshot Rd",
        products=[{"product_id": pid, "name": pname, "price": orig_price, "quantity": 1}],
        total_amount=expected_total,
    )

    # Admin raises catalog price before webhook arrives
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE products SET price = %s WHERE product_id = %s", (orig_price + 50.0, pid))

    event = {
        "event": "payment.captured",
        "payload": {
            "payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": int(round(expected_total * 100))}}
        },
    }
    res = _signed_webhook_post(client, secret, event)
    assert res.status_code == 200
    assert res.get_json()["status"] == "order_recovered"
    recovered_order_id = res.get_json()["order_id"]

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT total_amount FROM orders WHERE order_id = %s", (recovered_order_id,))
            row = cur.fetchone()
    assert abs(float(row["total_amount"]) - expected_total) < 0.01


def test_verify_payment_null_pending_user_id_enqueues_refund(client, monkeypatch):
    """F5: verify_payment when pending_orders.user_id is None enqueues REFUND_REQUIRED instead of bare 403."""
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Null Owner", "null_owner@example.com", "Password@1234")

    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Null Owner"
        sess["email"] = "null_owner@example.com"
        sess["user_role"] = "customer"

    order_id = "order_f5_null_uid_006"
    pay_id = "pay_f5_null_uid_006"
    demo_sig = f"demo_auto_verified_{order_id}"

    save_pending_order(
        razorpay_order_id=order_id,
        user_id=None,
        full_name="Orphaned User",
        phone_number="9876543210",
        address="300 Orphan St",
        products=[{"product_id": 1, "name": "Item", "price": 100.0, "quantity": 1}],
        total_amount=130.0,
    )

    res = client.post(
        "/api/verify-payment",
        json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": demo_sig},
    )
    assert res.status_code == 403
    data = res.get_json()
    assert data["success"] is False
    assert data["refund_status"] == "INITIATED"

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s",
                (pay_id,),
            )
            rows = cur.fetchall()
    assert len(rows) == 1


def test_webhook_order_paid_without_payment_id_awaits_captured(client, monkeypatch):
    """RA-1: order.paid lacking payment.entity.id returns 200 awaiting_payment_captured and writes no outbox row."""
    from core.config import Config

    secret = "wh_secret_ra1_order_paid"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    order_id = "order_ra1_no_pay_001"
    event = {
        "event": "order.paid",
        "payload": {"order": {"entity": {"id": order_id, "amount": 15000}}},
    }
    res = _signed_webhook_post(client, secret, event)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "awaiting_payment_captured"

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events")
            rows = cur.fetchall()
    assert rows == []


def test_webhook_payment_captured_without_payment_id_returns_400(client, monkeypatch, caplog):
    """RA-1: payment.captured lacking payment.entity.id logs ERROR and returns 400 without writing refund rows."""
    import logging
    from core.config import Config

    secret = "wh_secret_ra1_captured_no_pay"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"order_id": "order_ra1_no_pay_002", "amount": 15000}}},
    }
    with caplog.at_level(logging.ERROR, logger="services.checkout_service"):
        res = _signed_webhook_post(client, secret, event)

    assert res.status_code == 400
    assert "payment.entity.id" in caplog.text

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert rows == []


def test_order_paid_payment_captured_and_verify_payment_yield_single_refund(client, monkeypatch):
    """RA-1: order.paid + payment.captured + verify_payment for the same payment yield exactly 1 REFUND_REQUIRED row."""
    from core.config import Config

    secret = "wh_secret_ra1_combined"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("DEMO_PAYMENTS", "true")

    _, _, user_id = AuthService.register_user("RA1 Combined", "ra1_combined@example.com", "Password@1234")
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "RA1 Combined"
        sess["email"] = "ra1_combined@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = "order_ra1_comb_003"
    pay_id = "pay_ra1_comb_003"
    demo_sig = f"demo_auto_verified_{order_id}"
    total = price if price >= 500.0 else price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="RA1 Combined",
        phone_number="9876543210",
        address="100 RA1 Rd",
        products=[{"product_id": pid, "name": pname, "price": price, "quantity": 1}],
        total_amount=total,
    )

    order_paid_no_pid = {"event": "order.paid", "payload": {"order": {"entity": {"id": order_id, "amount": 10000}}}}
    order_paid_with_pid = {
        "event": "order.paid",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": int(round(total * 100))}}},
    }
    captured_event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": int(round(total * 100))}}},
    }

    with patch("services.order_service.OrderService.create_order", return_value=(False, "Out of stock", None)):
        r0 = _signed_webhook_post(client, secret, order_paid_no_pid)
        r1 = _signed_webhook_post(client, secret, order_paid_with_pid)
        r2 = _signed_webhook_post(client, secret, captured_event)
        r3 = client.post(
            "/api/verify-payment",
            json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": demo_sig},
        )

    assert r0.status_code == 200 and r0.get_json()["status"] == "awaiting_payment_captured"
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 422

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert len(rows) == 1
    assert rows[0]["aggregate_id"] == pay_id


def test_verify_payment_transient_operational_error_returns_503_no_refund(client, monkeypatch):
    """RA-2: OperationalError inside create_order returns 503 retryable response and writes no REFUND_REQUIRED row."""
    import psycopg2

    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Transient Verify", "trans_verify@example.com", "Password@1234")
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Transient Verify"
        sess["email"] = "trans_verify@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = "order_ra2_trans_verify_001"
    pay_id = "pay_ra2_trans_verify_001"
    demo_sig = f"demo_auto_verified_{order_id}"
    total = price if price >= 500.0 else price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="Transient Verify",
        phone_number="9876543210",
        address="100 Transient Rd",
        products=[{"product_id": pid, "name": pname, "price": price, "quantity": 1}],
        total_amount=total,
    )

    with patch(
        "services.order_persistence_service.OrderPersistenceService.persist_order",
        side_effect=psycopg2.OperationalError("connection reset by peer"),
    ):
        res = client.post(
            "/api/verify-payment",
            json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": demo_sig},
        )

    assert 500 <= res.status_code < 600
    data = res.get_json()
    assert data["success"] is False
    assert data["retryable"] is True
    assert "retry" in data["message"].lower()

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert rows == []


def test_webhook_transient_operational_error_returns_500_no_refund(client, monkeypatch):
    """RA-2: OperationalError in webhook order recovery returns 500 so Razorpay retries, with no refund row."""
    import psycopg2
    from core.config import Config

    secret = "wh_secret_ra2_transient"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    _, _, user_id = AuthService.register_user("Transient WH", "trans_wh@example.com", "Password@1234")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = "order_ra2_trans_wh_002"
    pay_id = "pay_ra2_trans_wh_002"
    total = price if price >= 500.0 else price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="Transient WH",
        phone_number="9876543210",
        address="200 Transient Ave",
        products=[{"product_id": pid, "name": pname, "price": price, "quantity": 1}],
        total_amount=total,
    )

    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": int(round(total * 100))}}},
    }
    with patch(
        "services.order_service.OrderService.create_order",
        side_effect=psycopg2.OperationalError("pool exhausted"),
    ):
        res = _signed_webhook_post(client, secret, event)

    assert res.status_code == 500
    assert res.get_json()["retryable"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert rows == []


def test_webhook_permanent_insufficient_stock_enqueues_single_refund(client, monkeypatch):
    """RA-2: permanent insufficient-stock failure in webhook recovery enqueues one REFUND_REQUIRED row and returns 200."""
    from core.config import Config

    secret = "wh_secret_ra2_perm_stock"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    _, _, user_id = AuthService.register_user("Perm Stock WH", "perm_stock_wh@example.com", "Password@1234")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])
            cur.execute("UPDATE products SET stock = 0 WHERE product_id = %s", (pid,))

    order_id = "order_ra2_perm_wh_003"
    pay_id = "pay_ra2_perm_wh_003"
    total = price if price >= 500.0 else price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="Perm Stock WH",
        phone_number="9876543210",
        address="300 Stock Out St",
        products=[{"product_id": pid, "name": pname, "price": price, "quantity": 1}],
        total_amount=total,
    )

    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": int(round(total * 100))}}},
    }
    res = _signed_webhook_post(client, secret, event)
    assert res.status_code == 200
    assert res.get_json()["refund_required"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s", (pay_id,)
            )
            rows = cur.fetchall()
    assert len(rows) == 1


def test_verify_payment_retry_after_503_succeeds_without_duplicate_order(client, monkeypatch):
    """V1: retry after transient 503 releases idempotency key, creates 1 order, and subsequent replay returns same order."""
    import psycopg2

    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user("Retry503 User", "retry503@example.com", "Password@1234")
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = "Retry503 User"
        sess["email"] = "retry503@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = "order_v1_retry_503_001"
    pay_id = "pay_v1_retry_503_001"
    demo_sig = f"demo_auto_verified_{order_id}"
    total = price if price >= 500.0 else price + 30.0
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name="Retry503 User",
        phone_number="9876543210",
        address="400 Retry Lane",
        products=[{"product_id": pid, "name": pname, "price": price, "quantity": 1}],
        total_amount=total,
    )

    req_payload = {
        "razorpay_order_id": order_id,
        "razorpay_payment_id": pay_id,
        "razorpay_signature": demo_sig,
    }
    headers = {"Idempotency-Key": "idem_v1_retry_503_001"}

    # 1. First attempt hits transient DB error -> 503 retryable, releases idempotency key, no refund row
    with patch(
        "services.order_persistence_service.OrderPersistenceService.persist_order",
        side_effect=psycopg2.OperationalError("connection reset"),
    ):
        r1 = client.post("/api/verify-payment", json=req_payload, headers=headers)
    assert r1.status_code == 503
    assert r1.get_json()["retryable"] is True

    # 2. Client clicks Retry with exact same payload & Idempotency-Key -> 200 and creates 1 order
    r2 = client.post("/api/verify-payment", json=req_payload, headers=headers)
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2["success"] is True
    created_order_id = d2["order_id"]
    assert created_order_id is not None

    # 3. Third replay with same payment_id (and even a new Idempotency-Key) returns same order, no duplicate
    r3 = client.post("/api/verify-payment", json=req_payload, headers={"Idempotency-Key": "idem_v1_retry_503_replay"})
    assert r3.status_code == 200
    assert r3.get_json()["order_id"] == created_order_id

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT order_id FROM orders WHERE payment_id = %s", (pay_id,))
            order_rows = cur.fetchall()
            cur.execute(
                "SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED' AND aggregate_id = %s", (pay_id,)
            )
            refund_rows = cur.fetchall()
    assert len(order_rows) == 1
    assert refund_rows == []


@pytest.mark.parametrize(
    "step",
    [
        "idempotency_acquire",
        "existing_order_lookup",
        "get_pending_order",
        "product_lookup_by_id",
        "product_lookup_by_name",
    ],
)
def test_verify_payment_transient_error_at_every_pre_order_step_returns_503_no_refund(client, monkeypatch, step):
    """Transient DB errors at any pre-order verify_payment step must return 503 retryable=True and zero refunds."""
    from contextlib import contextmanager
    import psycopg2
    from repositories.product_repository import clear_product_cache

    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    _, _, user_id = AuthService.register_user(f"Step_{step}", f"step_{step}@example.com", "Password@1234")
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["name"] = f"Step_{step}"
        sess["email"] = f"step_{step}@example.com"
        sess["user_role"] = "customer"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            prod = cur.fetchone()
            pid = prod["product_id"] if isinstance(prod, dict) else prod[0]
            pname = prod["name"] if isinstance(prod, dict) else prod[1]
            price = float(prod["price"] if isinstance(prod, dict) else prod[2])

    order_id = f"order_f1_{step}"
    pay_id = f"pay_f1_{step}"
    demo_sig = f"demo_auto_verified_{order_id}"
    total = price if price >= 500.0 else price + 30.0

    # Omit price from snapshot on product_lookup cases so verify_payment exercises live catalog lookup
    if step == "product_lookup_by_id":
        snap_products = [{"product_id": pid, "name": pname, "quantity": 1}]
    elif step == "product_lookup_by_name":
        snap_products = [{"name": pname, "quantity": 1}]
    else:
        snap_products = [{"product_id": pid, "name": pname, "price": price, "quantity": 1}]

    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name=f"Step_{step}",
        phone_number="9876543210",
        address="500 Resilience Way",
        products=snap_products,
        total_amount=total,
    )
    clear_product_cache()

    req_payload = {
        "razorpay_order_id": order_id,
        "razorpay_payment_id": pay_id,
        "razorpay_signature": demo_sig,
    }
    headers = {"Idempotency-Key": f"idem_f1_{step}"}

    class _FailingCursor:
        def __init__(self, inner, fail_on_substring):
            self._inner = inner
            self._fail_on = fail_on_substring

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def execute(self, sql, params=None):
            if self._fail_on in sql:
                raise psycopg2.OperationalError(f"simulated transient outage on {self._fail_on}")
            return self._inner.execute(sql, params)

        def __getattr__(self, item):
            return getattr(self._inner, item)

    class _FailingConn:
        def __init__(self, inner, fail_on_substring):
            self._inner = inner
            self._fail_on = fail_on_substring

        def cursor(self, *args, **kwargs):
            return _FailingCursor(self._inner.cursor(*args, **kwargs), self._fail_on)

        def __getattr__(self, item):
            return getattr(self._inner, item)

    if step == "idempotency_acquire":
        with patch(
            "services.idempotency_service.IdempotencyService.acquire",
            side_effect=psycopg2.OperationalError("simulated transient idempotency outage"),
        ):
            res = client.post("/api/verify-payment", json=req_payload, headers=headers)
    elif step in ("existing_order_lookup", "get_pending_order"):
        target_sql = "FROM orders" if step == "existing_order_lookup" else "FROM pending_orders"

        @contextmanager
        def _failing_order_conn():
            with get_db_connection() as real_conn:
                yield _FailingConn(real_conn, target_sql)

        with patch("repositories.order_repository.get_db_connection", side_effect=_failing_order_conn):
            res = client.post("/api/verify-payment", json=req_payload, headers=headers)
    else:

        @contextmanager
        def _failing_product_conn():
            with get_db_connection() as real_conn:
                yield _FailingConn(real_conn, "FROM products")

        with patch("repositories.product_repository.get_db_connection", side_effect=_failing_product_conn):
            res = client.post("/api/verify-payment", json=req_payload, headers=headers)

    assert res.status_code == 503
    body = res.get_json()
    assert body["success"] is False
    assert body["status"] == "retry"
    assert body["retryable"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert rows == []


@pytest.mark.parametrize("step", ["confirm_existing_webhook_order", "get_pending_order"])
def test_webhook_transient_error_at_pre_order_lookups_returns_500_no_refund(client, monkeypatch, step):
    """Webhook transient DB errors during existing-order or pending-order lookup must return 500 with no refund row."""
    from contextlib import contextmanager
    import psycopg2
    from core.config import Config

    secret = f"wh_secret_f1_{step}"
    monkeypatch.setattr(Config, "RAZORPAY_WEBHOOK_SECRET", secret)

    _, _, user_id = AuthService.register_user(f"WH_{step}", f"wh_{step}@example.com", "Password@1234")
    order_id = f"order_wh_f1_{step}"
    pay_id = f"pay_wh_f1_{step}"
    save_pending_order(
        razorpay_order_id=order_id,
        user_id=user_id,
        full_name=f"WH_{step}",
        phone_number="9876543210",
        address="501 Webhook Way",
        products=[{"product_id": 1, "name": "Item", "price": 100.0, "quantity": 1}],
        total_amount=130.0,
    )

    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": 13000}}},
    }
    target_sql = "FROM orders" if step == "confirm_existing_webhook_order" else "FROM pending_orders"

    class _FailingCursor:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def execute(self, sql, params=None):
            if target_sql in sql:
                raise psycopg2.OperationalError(f"simulated webhook transient error on {target_sql}")
            return self._inner.execute(sql, params)

        def __getattr__(self, item):
            return getattr(self._inner, item)

    class _FailingConn:
        def __init__(self, inner):
            self._inner = inner

        def cursor(self, *args, **kwargs):
            return _FailingCursor(self._inner.cursor(*args, **kwargs))

        def __getattr__(self, item):
            return getattr(self._inner, item)

    @contextmanager
    def _failing_order_conn():
        with get_db_connection() as real_conn:
            yield _FailingConn(real_conn)

    with patch("repositories.order_repository.get_db_connection", side_effect=_failing_order_conn):
        res = _signed_webhook_post(client, secret, event)

    assert res.status_code == 500
    body = res.get_json()
    assert body["retryable"] is True

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_type = 'REFUND_REQUIRED'")
            rows = cur.fetchall()
    assert rows == []
