"""Tests for COD checkout, concurrent stock oversell prevention, idempotency, and order tracking."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlalchemy import select

from app.core.database import db_manager
from app.integrations.redis import redis_manager
from app.models.order import Order
from app.models.outbox import OutboxEvent
from app.models.product import Product


@pytest.mark.asyncio
async def test_cod_checkout_creates_order_outbox_and_decrements_stock(
    client: httpx.AsyncClient, customer_auth, seeded_products
) -> None:
    mango = seeded_products[0]
    resp = await client.post(
        "/api/v1/checkout/cod",
        json={
            "full_name": "Alice Customer",
            "phone_number": "+919876543210",
            "address": "123 MG Road, Indiranagar",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 2}],
        },
        headers={**customer_auth["headers"], "Idempotency-Key": "cod-key-001"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["order_id"] > 0
    assert body["total_amount"] == "527.00"
    assert body["status"] == "Processing"
    assert body["idempotent_replay"] is False

    # Verify DB stock decremented and outbox event persisted atomically
    async with db_manager.session_factory() as session:
        p = (
            await session.execute(select(Product).where(Product.product_id == mango.product_id))
        ).scalar_one()
        assert p.stock == 23
        outbox = (await session.execute(select(OutboxEvent))).scalars().all()
        assert len(outbox) == 1
        assert outbox[0].event_type == "ORDER_CREATED"
        assert outbox[0].aggregate_id == str(body["order_id"])


@pytest.mark.asyncio
async def test_concurrent_checkouts_never_oversell_stock(
    client: httpx.AsyncClient, customer_auth, seeded_products
) -> None:
    """Launch 10 concurrent checkouts for a flash-drop item with stock=3; exactly 3 must succeed."""
    coffee = seeded_products[2]
    assert coffee.stock == 3

    async def _attempt(i: int) -> httpx.Response:
        return await client.post(
            "/api/v1/checkout/cod",
            json={
                "full_name": f"Buyer {i}",
                "phone_number": "+919876543210",
                "address": f"Flat {i}, HSR Layout",
                "city": "Bengaluru",
                "products": [{"product_id": coffee.product_id, "quantity": 1}],
            },
            headers={**customer_auth["headers"], "Idempotency-Key": f"flash-sale-{i}"},
        )

    responses = await asyncio.gather(*[_attempt(i) for i in range(10)])
    succeeded = [r for r in responses if r.status_code == 201]
    rejected = [r for r in responses if r.status_code == 422]

    assert len(succeeded) == 3
    assert len(rejected) == 7
    for r in rejected:
        assert r.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    async with db_manager.session_factory() as session:
        p = (
            await session.execute(select(Product).where(Product.product_id == coffee.product_id))
        ).scalar_one()
        assert p.stock == 0
        orders = (await session.execute(select(Order))).scalars().all()
        assert len(orders) == 3


@pytest.mark.asyncio
async def test_idempotency_replay_and_cross_user_isolation(
    client: httpx.AsyncClient, customer_auth, second_customer_auth, seeded_products
) -> None:
    milk = seeded_products[1]
    payload = {
        "full_name": "Alice Customer",
        "phone_number": "9876543210",
        "address": "42 Koramangala 4th Block",
        "city": "Bengaluru",
        "products": [{"product_id": milk.product_id, "quantity": 2}],
    }
    key = "idem-shared-key-123"

    first = await client.post(
        "/api/v1/checkout/cod",
        json=payload,
        headers={**customer_auth["headers"], "Idempotency-Key": key},
    )
    assert first.status_code == 201
    order_id = first.json()["order_id"]

    # Same user replay -> returns cached order without creating duplicate or decrementing stock again
    replay = await client.post(
        "/api/v1/checkout/cod",
        json=payload,
        headers={**customer_auth["headers"], "Idempotency-Key": key},
    )
    assert replay.status_code == 201
    assert replay.json()["order_id"] == order_id
    assert replay.json()["idempotent_replay"] is True

    # Different user replaying User A's key -> 409 Conflict
    cross = await client.post(
        "/api/v1/checkout/cod",
        json=payload,
        headers={**second_customer_auth["headers"], "Idempotency-Key": key},
    )
    assert cross.status_code == 409
    assert cross.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    # Stock only decremented once (10 -> 8)
    async with db_manager.session_factory() as session:
        p = (
            await session.execute(select(Product).where(Product.product_id == milk.product_id))
        ).scalar_one()
        assert p.stock == 8


@pytest.mark.asyncio
async def test_idempotency_falls_back_to_memory_when_redis_unavailable(
    client: httpx.AsyncClient, customer_auth, second_customer_auth, seeded_products
) -> None:
    milk = seeded_products[1]
    payload = {
        "full_name": "Alice Customer",
        "phone_number": "9876543210",
        "address": "42 Koramangala",
        "city": "Bengaluru",
        "products": [{"product_id": milk.product_id, "quantity": 1}],
    }
    original_client = redis_manager._client
    redis_manager._client = None
    try:
        r1 = await client.post(
            "/api/v1/checkout/cod",
            json=payload,
            headers={**customer_auth["headers"], "Idempotency-Key": "mem-fallback-key"},
        )
        assert r1.status_code == 201

        r2 = await client.post(
            "/api/v1/checkout/cod",
            json=payload,
            headers={**customer_auth["headers"], "Idempotency-Key": "mem-fallback-key"},
        )
        assert r2.status_code == 201
        assert r2.json()["idempotent_replay"] is True

        r3 = await client.post(
            "/api/v1/checkout/cod",
            json=payload,
            headers={**second_customer_auth["headers"], "Idempotency-Key": "mem-fallback-key"},
        )
        assert r3.status_code == 409
    finally:
        redis_manager._client = original_client


@pytest.mark.asyncio
async def test_order_history_ownership_and_live_status_tracking(
    client: httpx.AsyncClient, customer_auth, second_customer_auth, seeded_products
) -> None:
    mango = seeded_products[0]
    created = await client.post(
        "/api/v1/checkout/cod",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "100 Feet Road",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 1}],
        },
        headers=customer_auth["headers"],
    )
    order_id = created.json()["order_id"]

    # Owner can list, view, and track status
    my_orders = await client.get("/api/v1/orders", headers=customer_auth["headers"])
    assert my_orders.status_code == 200
    assert len(my_orders.json()["orders"]) == 1

    detail = await client.get(f"/api/v1/orders/{order_id}", headers=customer_auth["headers"])
    assert detail.status_code == 200
    assert len(detail.json()["items"]) == 1

    tracking = await client.get(
        f"/api/v1/orders/{order_id}/status", headers=customer_auth["headers"]
    )
    assert tracking.status_code == 200
    assert tracking.json()["status"] == "Processing"
    assert tracking.json()["progress_percent"] == 30

    # Other user receives 403 Forbidden
    forbidden = await client.get(
        f"/api/v1/orders/{order_id}", headers=second_customer_auth["headers"]
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"
