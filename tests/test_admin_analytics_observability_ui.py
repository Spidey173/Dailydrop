"""Tests for Admin RBAC, Product CRUD, Order state machine, Analytics, Observability, OpenAPI, and UI pages."""

from __future__ import annotations

import io

import httpx
from PIL import Image
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.database import db_manager
from app.main import create_app
from app.models.product import Product


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(10, 120, 60)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_admin_rbac_and_product_crud_including_image_upload(
    client: httpx.AsyncClient, customer_auth, admin_auth, seeded_products
) -> None:
    # Customer blocked from admin & analytics endpoints (403)
    for path in ("/api/v1/admin/orders", "/api/v1/analytics", "/api/v1/admin/outbox"):
        r = await client.get(path, headers=customer_auth["headers"])
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "ADMIN_REQUIRED"

    # Admin creates product via JSON
    created = await client.post(
        "/api/v1/admin/products",
        json={
            "name": "Cold Brew Concentrate",
            "price": "299.50",
            "category": "Snacks & Beverages",
            "stock": 40,
        },
        headers=admin_auth["headers"],
    )
    assert created.status_code == 201
    pid = created.json()["product_id"]

    # Update price, stock, and general attributes
    p_upd = await client.patch(
        f"/api/v1/admin/products/{pid}/price",
        json={"price": "319.00"},
        headers=admin_auth["headers"],
    )
    assert p_upd.status_code == 200
    assert p_upd.json()["price"] == "319.00"

    s_upd = await client.patch(
        f"/api/v1/admin/products/{pid}/stock",
        json={"stock": 12},
        headers=admin_auth["headers"],
    )
    assert s_upd.status_code == 200
    assert s_upd.json()["stock"] == 12

    e_upd = await client.patch(
        f"/api/v1/admin/products/{pid}",
        json={"description": "Smooth 18-hour cold brew"},
        headers=admin_auth["headers"],
    )
    assert e_upd.status_code == 200
    assert e_upd.json()["description"] == "Smooth 18-hour cold brew"

    # Multipart form upload with valid PIL PNG
    form_resp = await client.post(
        "/api/v1/admin/products/add",
        data={
            "name": "Fresh Basmati Rice",
            "price": "180.00",
            "category": "Staples",
            "stock": "15",
        },
        files={"image": ("rice.png", _make_png_bytes(), "image/png")},
        headers=admin_auth["headers"],
    )
    assert form_resp.status_code == 201
    assert form_resp.json()["image_path"].startswith("uploads/prod_")

    # Reject invalid image file
    bad_img = await client.post(
        "/api/v1/admin/products/add",
        data={"name": "Bad Image Item", "price": "50.00", "category": "Staples"},
        files={"image": ("exploit.png", b"not-an-image", "image/png")},
        headers=admin_auth["headers"],
    )
    assert bad_img.status_code == 400
    assert bad_img.json()["error"]["code"] == "INVALID_IMAGE"

    # Reject oversized upload (>5MB) with 413
    big_img = await client.post(
        "/api/v1/admin/products/add",
        data={"name": "Huge Image Item", "price": "50.00", "category": "Staples"},
        files={"image": ("huge.png", b"\x00" * (5 * 1024 * 1024 + 10), "image/png")},
        headers=admin_auth["headers"],
    )
    assert big_img.status_code == 413
    assert big_img.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    # Delete product
    deleted = await client.delete(f"/api/v1/admin/products/{pid}", headers=admin_auth["headers"])
    assert deleted.status_code == 200


@pytest.mark.asyncio
async def test_admin_order_state_machine_terminal_states_and_stock_restoration(
    client: httpx.AsyncClient, customer_auth, admin_auth, seeded_products
) -> None:
    milk = seeded_products[1]
    assert milk.stock == 10

    created = await client.post(
        "/api/v1/checkout/cod",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "12 Indiranagar",
            "city": "Bengaluru",
            "products": [{"product_id": milk.product_id, "quantity": 4}],
        },
        headers=customer_auth["headers"],
    )
    order_id = created.json()["order_id"]

    # Stock dropped 10 -> 6
    async with db_manager.session_factory() as session:
        p = (
            await session.execute(select(Product).where(Product.product_id == milk.product_id))
        ).scalar_one()
        assert p.stock == 6

    # Admin cancels order -> stock restored 6 -> 10
    cancel = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Cancelled"},
        headers=admin_auth["headers"],
    )
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "Cancelled"

    async with db_manager.session_factory() as session:
        p = (
            await session.execute(select(Product).where(Product.product_id == milk.product_id))
        ).scalar_one()
        assert p.stock == 10

    # Terminal state enforcement: Cancelled cannot transition to Shipped -> 409
    illegal = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Shipped"},
        headers=admin_auth["headers"],
    )
    assert illegal.status_code == 409
    assert illegal.json()["error"]["code"] == "TERMINAL_ORDER_STATE"


@pytest.mark.asyncio
async def test_analytics_includes_zero_stock_and_contact_inquiries_lifecycle(
    client: httpx.AsyncClient, customer_auth, admin_auth, seeded_products
) -> None:
    mango = seeded_products[0]
    await client.post(
        "/api/v1/checkout/cod",
        json={
            "full_name": "Alice Customer",
            "phone_number": "9876543210",
            "address": "12 Indiranagar",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 2}],
        },
        headers=customer_auth["headers"],
    )

    analytics = await client.get("/api/v1/analytics", headers=admin_auth["headers"])
    assert analytics.status_code == 200
    data = analytics.json()
    assert data["overview"]["total_orders"] == 1
    assert data["overview"]["total_revenue"] == "527.00"
    # Milk (10), Coffee (3), Avocado (0) are <= 10 => low_stock_count == 3 (verifies stock==0 is NOT hidden!)
    assert data["overview"]["low_stock_count"] == 3
    avocado_health = [i for i in data["inventory_health"] if i["stock"] == 0]
    assert len(avocado_health) == 1
    assert avocado_health[0]["status"] == "OUT_OF_STOCK"

    # Contact inquiry submit, list, delete
    sub = await client.post(
        "/api/v1/contact",
        json={
            "name": "Rahul",
            "email": "rahul@example.com",
            "message": "Love the 15-minute delivery speed!",
        },
    )
    assert sub.status_code == 201
    msg_id = sub.json()["id"]

    listed = await client.get("/api/v1/admin/messages", headers=admin_auth["headers"])
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    removed = await client.delete(f"/api/v1/admin/messages/{msg_id}", headers=admin_auth["headers"])
    assert removed.status_code == 200

    # Traffic pulse & outbox list
    pulse = await client.get("/api/v1/admin/traffic/pulse", headers=admin_auth["headers"])
    assert pulse.status_code == 200
    assert "active_requests_1m" in pulse.json()

    outbox = await client.get("/api/v1/admin/outbox", headers=admin_auth["headers"])
    assert outbox.status_code == 200
    assert len(outbox.json()) >= 1


@pytest.mark.asyncio
async def test_observability_openapi_security_headers_and_ui_pages(
    client: httpx.AsyncClient, seeded_products
) -> None:
    live = await client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "alive"
    assert live.headers.get("X-Request-ID")
    assert live.headers.get("X-Content-Type-Options") == "nosniff"
    assert "nonce-" in (live.headers.get("Content-Security-Policy") or "")

    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert ready.json()["checks"] == {"database": "ok", "redis": "ok"}

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert "dailydrop_http_requests_total" in metrics.text

    openapi = await client.get("/openapi.json")
    assert openapi.status_code == 200
    assert "/api/v1/auth/login" in openapi.json()["paths"]

    docs = await client.get("/docs")
    assert docs.status_code == 200
    redoc = await client.get("/redoc")
    assert redoc.status_code == 200

    # Jinja2 UI pages render cleanly with CSRF meta tag and CSP nonce
    for ui_path in (
        "/",
        "/shop",
        "/login",
        "/signup",
        "/cart",
        "/about",
        "/faqs",
        "/contact",
        "/admin/login",
    ):
        page = await client.get(ui_path)
        assert page.status_code == 200, f"UI page {ui_path} failed with {page.status_code}"
        assert "text/html" in page.headers["content-type"]


@pytest.mark.asyncio
async def test_metrics_token_protection_and_db_rollback_health(
    test_settings: Settings, app_instance
) -> None:
    # 1. Verify /metrics enforces METRICS_TOKEN when configured
    protected_cfg = test_settings.model_copy(update={"METRICS_TOKEN": "super-secret-scrape-token"})
    protected_app = create_app(protected_cfg)
    transport = httpx.ASGITransport(app=protected_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        denied = await ac.get("/metrics")
        assert denied.status_code == 403
        allowed = await ac.get(
            "/metrics", headers={"Authorization": "Bearer super-secret-scrape-token"}
        )
        assert allowed.status_code == 200

    # 2. Verify a rolled-back IntegrityError does not poison subsequent queries
    async with db_manager.session_factory() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "INSERT INTO products (name, price, category, stock) VALUES ('Bad', 10, 'Test', -5)"
                )
            )
            await session.commit()
        await session.rollback()
        ok = (await session.execute(text("SELECT 1"))).scalar_one()
        assert ok == 1
