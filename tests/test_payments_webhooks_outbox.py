"""Tests for Razorpay payments, raw-body webhook HMAC verification, disconnect recovery, and outbox relay."""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.database import db_manager
from app.integrations.razorpay import razorpay_client
from app.integrations.redis import redis_manager
from app.models.order import PendingOrder
from app.models.outbox import OutboxEvent
from app.models.product import Product
from app.services.outbox_service import OutboxService


def _sign_payment(order_id: str, payment_id: str) -> str:
    secret = get_settings().RAZORPAY_KEY_SECRET.encode("utf-8")
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _sign_webhook(raw_body: bytes) -> str:
    secret = get_settings().RAZORPAY_WEBHOOK_SECRET.encode("utf-8")
    return hmac.new(secret, raw_body, hashlib.sha256).hexdigest()


@pytest.mark.asyncio
async def test_razorpay_create_and_verify_payment_happy_path_and_idempotency(
    client: httpx.AsyncClient, customer_auth, seeded_products, monkeypatch
) -> None:
    mango = seeded_products[0]
    monkeypatch.setattr(
        razorpay_client,
        "create_order",
        AsyncMock(return_value={"id": "order_rzp_happy_001", "amount": 52700, "currency": "INR"}),
    )

    init_resp = await client.post(
        "/api/v1/payments/create-order",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "12 Church Street",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 2}],
        },
        headers=customer_auth["headers"],
    )
    assert init_resp.status_code == 201
    assert init_resp.json()["razorpay_order_id"] == "order_rzp_happy_001"
    assert init_resp.json()["amount_paise"] == 52700

    # Invalid signature must be rejected with 401
    bad_verify = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": "order_rzp_happy_001",
            "razorpay_payment_id": "pay_happy_001",
            "razorpay_signature": "tampered_signature",
        },
        headers=customer_auth["headers"],
    )
    assert bad_verify.status_code == 401
    assert bad_verify.json()["error"]["code"] == "INVALID_PAYMENT_SIGNATURE"

    # Valid signature finalizes order
    sig = _sign_payment("order_rzp_happy_001", "pay_happy_001")
    ok_verify = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": "order_rzp_happy_001",
            "razorpay_payment_id": "pay_happy_001",
            "razorpay_signature": sig,
        },
        headers=customer_auth["headers"],
    )
    assert ok_verify.status_code == 200
    assert ok_verify.json()["status"] == "Paid"
    assert ok_verify.json()["idempotent_replay"] is False
    order_id = ok_verify.json()["order_id"]

    # Duplicate verify call is idempotent
    dup_verify = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": "order_rzp_happy_001",
            "razorpay_payment_id": "pay_happy_001",
            "razorpay_signature": sig,
        },
        headers=customer_auth["headers"],
    )
    assert dup_verify.status_code == 200
    assert dup_verify.json()["order_id"] == order_id
    assert dup_verify.json()["idempotent_replay"] is True


@pytest.mark.asyncio
async def test_webhook_disconnect_recovery_duplicate_and_signature_verification(
    client: httpx.AsyncClient, customer_auth, seeded_products, monkeypatch
) -> None:
    milk = seeded_products[1]
    monkeypatch.setattr(
        razorpay_client,
        "create_order",
        AsyncMock(
            return_value={"id": "order_rzp_disconnect_01", "amount": 20000, "currency": "INR"}
        ),
    )

    init_resp = await client.post(
        "/api/v1/payments/create-order",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "24 Residency Road",
            "city": "Bengaluru",
            "products": [{"product_id": milk.product_id, "quantity": 2}],
        },
        headers=customer_auth["headers"],
    )
    assert init_resp.status_code == 201

    webhook_payload = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_disconnect_01",
                        "order_id": "order_rzp_disconnect_01",
                        "amount": 20000,
                    }
                }
            },
        }
    ).encode("utf-8")

    # Tampered webhook signature rejected
    bad_wh = await client.post(
        "/api/v1/webhooks/razorpay",
        content=webhook_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": "invalid"},
    )
    assert bad_wh.status_code == 401
    assert bad_wh.json()["error"]["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Valid raw-body webhook recovers order from pending_orders
    valid_sig = _sign_webhook(webhook_payload)
    ok_wh = await client.post(
        "/api/v1/webhooks/razorpay",
        content=webhook_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": valid_sig},
    )
    assert ok_wh.status_code == 200
    assert ok_wh.json()["status"] == "ok"
    recovered_order_id = ok_wh.json()["order_id"]
    assert recovered_order_id > 0

    # Duplicate webhook delivery is idempotent
    dup_wh = await client.post(
        "/api/v1/webhooks/razorpay",
        content=webhook_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": valid_sig},
    )
    assert dup_wh.status_code == 200
    assert dup_wh.json()["status"] == "already_processed"
    assert dup_wh.json()["order_id"] == recovered_order_id

    # payment.failed cleans up pending order
    fail_payload = json.dumps(
        {
            "event": "payment.failed",
            "payload": {"payment": {"entity": {"id": "pay_fail_01", "order_id": "order_rzp_none"}}},
        }
    ).encode("utf-8")
    fail_wh = await client.post(
        "/api/v1/webhooks/razorpay",
        content=fail_payload,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": _sign_webhook(fail_payload),
        },
    )
    assert fail_wh.status_code == 200
    assert fail_wh.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_stock_exhaustion_after_payment_enqueues_refund_and_outbox_relays_it(
    client: httpx.AsyncClient, customer_auth, seeded_products, monkeypatch
) -> None:
    coffee = seeded_products[2]
    monkeypatch.setattr(
        razorpay_client,
        "create_order",
        AsyncMock(return_value={"id": "order_rzp_oos_01", "amount": 79800, "currency": "INR"}),
    )

    init_resp = await client.post(
        "/api/v1/payments/create-order",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "77 Whitefield",
            "city": "Bengaluru",
            "products": [{"product_id": coffee.product_id, "quantity": 2}],
        },
        headers=customer_auth["headers"],
    )
    assert init_resp.status_code == 201

    # Simulate another buyer draining stock to 0 before payment verification completes
    async with db_manager.session_factory() as session:
        await session.execute(
            update(Product).where(Product.product_id == coffee.product_id).values(stock=0)
        )
        await session.commit()
    await redis_manager.set_stock(coffee.product_id, 0)

    sig = _sign_payment("order_rzp_oos_01", "pay_oos_01")
    verify_resp = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": "order_rzp_oos_01",
            "razorpay_payment_id": "pay_oos_01",
            "razorpay_signature": sig,
        },
        headers=customer_auth["headers"],
    )
    assert verify_resp.status_code == 422
    assert verify_resp.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    # Verify REFUND_REQUIRED event was enqueued atomically and pending order cleaned up
    async with db_manager.session_factory() as session:
        events = (await session.execute(select(OutboxEvent))).scalars().all()
        assert len(events) == 1
        assert events[0].event_type == "REFUND_REQUIRED"
        assert events[0].aggregate_id == "pay_oos_01"
        pending = (await session.execute(select(PendingOrder))).scalars().all()
        assert len(pending) == 0

    # Relay outbox -> calls initiate_refund and marks PROCESSED
    refund_mock = AsyncMock(return_value={"id": "rfnd_001", "status": "processed"})
    monkeypatch.setattr(razorpay_client, "initiate_refund", refund_mock)

    async with db_manager.session_factory() as session:
        stats = await OutboxService(session).process_pending_events(batch_size=10)
        assert stats["processed"] == 1
    refund_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_outbox_exponential_backoff_and_dead_letter_transition(
    app_instance, monkeypatch
) -> None:
    from app.repositories.outbox_repo import OutboxRepository

    async with db_manager.session_factory() as session:
        repo = OutboxRepository(session)
        eid = await repo.enqueue_event(
            event_type="REFUND_REQUIRED",
            aggregate_type="Payment",
            aggregate_id="pay_dlq_01",
            payload={"payment_id": "pay_dlq_01", "amount_paise": 5000},
        )
        # Idempotent duplicate enqueue for same payment_id returns None
        dup_eid = await repo.enqueue_event(
            event_type="REFUND_REQUIRED",
            aggregate_type="Payment",
            aggregate_id="pay_dlq_01",
            payload={"payment_id": "pay_dlq_01", "amount_paise": 5000},
        )
        assert eid is not None
        assert dup_eid is None
        await session.commit()

    monkeypatch.setattr(
        razorpay_client,
        "initiate_refund",
        AsyncMock(side_effect=RuntimeError("Gateway timeout")),
    )

    # Attempt 1 -> FAILED with retry_count=1
    async with db_manager.session_factory() as session:
        stats1 = await OutboxService(session).process_pending_events(batch_size=10, max_retries=2)
        assert stats1["failed"] == 1

    # Force next_retry_at to past so attempt 2 runs immediately -> DEAD_LETTER
    async with db_manager.session_factory() as session:
        await session.execute(update(OutboxEvent).values(next_retry_at=None))
        await session.commit()

    async with db_manager.session_factory() as session:
        stats2 = await OutboxService(session).process_pending_events(batch_size=10, max_retries=2)
        assert stats2["dead_lettered"] == 1

    async with db_manager.session_factory() as session:
        ev = (await session.execute(select(OutboxEvent))).scalar_one()
        assert ev.status == "DEAD_LETTER"
        assert ev.retry_count == 2
        assert "Gateway timeout" in (ev.error_message or "")
