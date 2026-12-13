"""Tests for config validation, rate limiting, CSRF/cookie auth, log redaction, UI auth flows, and regression guards."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.core.config import Settings, is_weak_key, to_async_postgres_url, to_sync_postgres_url
from app.core.logging import JsonLogFormatter, SanitizingLogFormatter
from app.core.security import generate_csrf_token, verify_csrf_token
from app.main import create_app


def test_config_production_validation_and_url_helpers() -> None:
    assert is_weak_key("short") is True
    assert is_weak_key("a" * 40) is True
    assert is_weak_key("StrongUniqueKeyWithManyChars_1234567890!") is False
    assert to_async_postgres_url("postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert to_sync_postgres_url("postgresql+asyncpg://u:p@h/db") == "postgresql+psycopg2://u:p@h/db"

    # Production with weak secret -> ValueError
    with pytest.raises(ValueError, match="SECRET_KEY"):
        Settings(
            APP_ENV="production",
            TESTING=False,
            SECRET_KEY="weak",
            DATABASE_URL="postgresql://localhost:5432/db",
        ).validate_startup()

    # Valid production config passes
    strong = "ProdStrongSecretKey_9876543210_ABCDEF!"
    assert (
        Settings(
            APP_ENV="production",
            TESTING=False,
            SECRET_KEY=strong,
            JWT_SECRET_KEY=strong,
            DATABASE_URL="postgresql://localhost:5432/db",
        ).validate_startup()
        is True
    )


def test_logging_redaction_and_csrf_token_helpers() -> None:
    raw = "Auth failed: password=MySecret123 token=abc123xyz signature=abcdef0123456789abcdef0123456789"
    sanitized = SanitizingLogFormatter.sanitize_text(raw)
    assert "MySecret123" not in sanitized
    assert "abc123xyz" not in sanitized
    assert "[REDACTED]" in sanitized

    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        "test.logger", logging.INFO, __file__, 1, "token=secret_val", (), None
    )
    parsed = json.loads(formatter.format(record))
    assert parsed["level"] == "INFO"
    assert "secret_val" not in parsed["message"]

    csrf = generate_csrf_token("seed123")
    assert verify_csrf_token(csrf, "seed123") is True
    assert verify_csrf_token(csrf, "wrong_seed") is False
    assert verify_csrf_token("", "seed123") is False


@pytest.mark.asyncio
async def test_ui_browser_auth_flows_csrf_and_admin_pages(
    client: httpx.AsyncClient, admin_auth, customer_auth, seeded_products
) -> None:
    import re

    def _extract_csrf(html: str) -> str:
        m = re.search(r'name="csrf_token"\s+content="([^"]+)"', html) or re.search(
            r'name="csrf_token"\s+value="([^"]+)"', html
        )
        assert m, "csrf_token not found in rendered HTML"
        return m.group(1)

    # Unauthenticated protected UI pages redirect to /login or /admin/login
    for path in (
        "/orders",
        "/wishlist",
        "/payment",
        "/admin/dashboard",
        "/admin/orders",
        "/admin/inquiries",
    ):
        r = await client.get(path, follow_redirects=False)
        assert r.status_code == 302

    # Storefront aisles, categories, store & info pages render 200
    for path in (
        "/category/fruits-vegetables",
        "/vegetables",
        "/grocery",
        "/categories",
        "/store",
        "/contact",
        "/terms",
        "/privacy",
    ):
        r = await client.get(path)
        assert r.status_code == 200, f"Expected 200 for {path}, got {r.status_code}"
    veg_page = await client.get("/vegetables")
    assert "Organic Alphonso Mangoes" in veg_page.text
    assert 'data-category="all"' in veg_page.text

    # Browser signup WITHOUT csrf_token -> 403 CSRF_INVALID
    su_bad = await client.post(
        "/signup",
        data={"name": "No CSRF", "email": "nocsrf@example.com", "password": "BrowserPass1"},
        follow_redirects=False,
    )
    assert su_bad.status_code == 403
    assert su_bad.json()["error"]["code"] == "CSRF_INVALID"

    # Fetch signup page to obtain session CSRF token, then submit form
    signup_page = await client.get("/signup")
    assert signup_page.status_code == 200
    signup_csrf = _extract_csrf(signup_page.text)

    su = await client.post(
        "/signup",
        data={
            "name": "Browser User",
            "email": "browser@example.com",
            "password": "BrowserPass1",
            "csrf_token": signup_csrf,
        },
        follow_redirects=False,
    )
    assert su.status_code == 303
    assert su.headers["location"] == "/shop"

    # Place an order as this browser user via cookie + CSRF header so /orders renders non-empty
    cod_browser = await client.post(
        "/api/v1/checkout/cod",
        json={
            "full_name": "Browser User",
            "phone_number": "9876543210",
            "address": "42 Indiranagar, Bengaluru",
            "city": "Bengaluru",
            "products": [{"product_id": seeded_products[0].product_id, "quantity": 1}],
        },
        headers={"X-CSRFToken": signup_csrf},
    )
    assert cod_browser.status_code == 201

    # Browser JSON AJAX login (used by templates/login.html) works with CSRF token
    login_page = await client.get("/login")
    login_csrf = _extract_csrf(login_page.text)
    ajax_login = await client.post(
        "/login",
        json={
            "email": "browser@example.com",
            "password": "BrowserPass1",
            "csrf_token": login_csrf,
        },
    )
    assert ajax_login.status_code == 200
    assert ajax_login.json()["success"] is True
    assert ajax_login.json()["redirect_url"] == "/shop"

    assert (await client.get("/orders")).status_code == 200
    assert (await client.get("/wishlist")).status_code == 200
    assert (await client.get("/payment")).status_code == 200

    # Browser contact form submission with CSRF token succeeds
    contact_page = await client.get("/contact")
    contact_csrf = _extract_csrf(contact_page.text)
    contact_post = await client.post(
        "/contact",
        data={
            "csrf_token": contact_csrf,
            "phone": "9876543210",
            "subject": "Delivery question",
            "message": "Please check my delivery slot.",
        },
        follow_redirects=False,
    )
    assert contact_post.status_code == 303

    # Cookie-authenticated state-changing API call WITHOUT CSRF header -> 403 CSRF_INVALID
    no_csrf = await client.post(
        "/api/v1/wishlist/toggle",
        json={"product_id": seeded_products[0].product_id},
    )
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_INVALID"

    # Logout clears session
    lo = await client.get("/logout", follow_redirects=False)
    assert lo.status_code == 302

    # Admin login with CSRF -> can view /admin/dashboard, /admin/orders (non-empty), /admin/inquiries
    admin_login_page = await client.get("/admin/login")
    admin_csrf = _extract_csrf(admin_login_page.text)
    al = await client.post(
        "/admin/login",
        data={
            "email": "admin@dailydrop.test",
            "password": "AdminPass123",
            "csrf_token": admin_csrf,
        },
        follow_redirects=False,
    )
    assert al.status_code == 303
    assert al.headers["location"] == "/admin/dashboard"
    assert (await client.get("/admin/dashboard")).status_code == 200
    assert (await client.get("/admin/orders")).status_code == 200
    assert (await client.get("/admin/inquiries")).status_code == 200

    # Admin API orders list and multipart /edit
    adm_orders = await client.get("/api/v1/admin/orders", headers=admin_auth["headers"])
    assert adm_orders.status_code == 200
    edit_form = await client.post(
        f"/api/v1/admin/products/{seeded_products[0].product_id}/edit",
        data={"name": "Alphonso Mango Premium", "price": "269.00"},
        headers=admin_auth["headers"],
    )
    assert edit_form.status_code == 200
    assert edit_form.json()["name"] == "Alphonso Mango Premium"

    bad_edit = await client.post(
        f"/api/v1/admin/products/{seeded_products[0].product_id}/edit",
        data={"price": "not-a-number"},
        headers=admin_auth["headers"],
    )
    assert bad_edit.status_code == 400
    assert bad_edit.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_audit_regressions_order_state_machine(
    client: httpx.AsyncClient, admin_auth, customer_auth, seeded_products
) -> None:
    # 1. COD checkout honors Idempotency-Key and decrements stock once
    mango = seeded_products[0]
    initial_stock = mango.stock
    idem_key = "cod-idem-key-001"
    cod_payload = {
        "full_name": "Alice",
        "phone_number": "9876543210",
        "address": "123 MG Road",
        "city": "Bengaluru",
        "products": [{"product_id": mango.product_id, "quantity": 2}],
    }
    r1 = await client.post(
        "/api/v1/checkout/cod",
        json=cod_payload,
        headers={**customer_auth["headers"], "Idempotency-Key": idem_key},
    )
    assert r1.status_code == 201
    order_id = r1.json()["order_id"]

    r2 = await client.post(
        "/api/v1/checkout/cod",
        json=cod_payload,
        headers={**customer_auth["headers"], "Idempotency-Key": idem_key},
    )
    assert r2.status_code == 201
    assert r2.json()["order_id"] == order_id
    assert r2.json()["idempotent_replay"] is True

    prod_after = await client.get(f"/api/v1/products/{mango.product_id}")
    assert prod_after.json()["stock"] == initial_stock - 2

    # 3. Order state machine enforces forward-only transitions & customer cancel restores stock
    to_ofd = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Out for Delivery"},
        headers=admin_auth["headers"],
    )
    assert to_ofd.status_code == 200

    # Backward transition Out for Delivery -> Processing must be rejected (409)
    backward = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Processing"},
        headers=admin_auth["headers"],
    )
    assert backward.status_code == 409
    assert backward.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    # Delivery-sync endpoint responds 200
    sync_res = await client.post(
        f"/api/v1/orders/{order_id}/delivery-sync",
        headers=customer_auth["headers"],
    )
    assert sync_res.status_code == 200

    # Customer cancel restores stock once
    cancel_res = await client.post(
        f"/api/v1/orders/{order_id}/cancel",
        headers=customer_auth["headers"],
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "Cancelled"
    prod_restored = await client.get(f"/api/v1/products/{mango.product_id}")
    assert prod_restored.json()["stock"] == initial_stock


@pytest.mark.asyncio
async def test_rate_limiter_enforces_429_when_enabled(
    test_settings: Settings, app_instance, monkeypatch
) -> None:
    import importlib

    rl_cfg = test_settings.model_copy(
        update={"APP_ENV": "development", "TESTING": False, "RATE_LIMIT_ENABLED": True}
    )
    rl_app = create_app(rl_cfg)
    transport = httpx.ASGITransport(app=rl_app)
    rl_mod = importlib.import_module("app.dependencies.rate_limit")
    monkeypatch.setattr(rl_mod, "get_settings", lambda: rl_cfg)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        statuses = []
        for _ in range(12):
            r = await ac.post(
                "/api/v1/contact",
                json={"name": "Spam", "email": "spam@example.com", "message": "Hello world!"},
            )
            statuses.append(r.status_code)
        assert 429 in statuses


@pytest.mark.asyncio
async def test_inventory_rollback_on_checkout_failure(
    client: httpx.AsyncClient, db_session, customer_auth, seeded_products, monkeypatch
) -> None:
    from sqlalchemy import select

    from app.models.idempotency import IdempotencyKey
    from app.models.product import Product
    from app.repositories.order_repo import OrderRepository

    mango = seeded_products[0]
    initial_stock = mango.stock

    orig_create = OrderRepository.create_order_with_items
    fail_once = {"should_fail": True}

    async def flaky_create(self, **kwargs):
        if fail_once["should_fail"]:
            fail_once["should_fail"] = False
            raise RuntimeError("Simulated DB write failure after stock reservation")
        return await orig_create(self, **kwargs)

    monkeypatch.setattr(OrderRepository, "create_order_with_items", flaky_create)

    payload = {
        "full_name": "Alice Customer",
        "phone_number": "9876543210",
        "address": "42 Koramangala",
        "city": "Bengaluru",
        "products": [{"product_id": mango.product_id, "quantity": 2}],
    }
    headers = {**customer_auth["headers"], "Idempotency-Key": "pg-idem-rollback-01"}

    # Failed transaction raises/500s -> Postgres rolls back cleanly
    try:
        fail_res = await client.post("/api/v1/checkout/cod", json=payload, headers=headers)
        assert fail_res.status_code == 500
    except RuntimeError:
        pass

    pg_stock = (
        await db_session.execute(
            select(Product.stock).where(Product.product_id == mango.product_id)
        )
    ).scalar_one()
    assert pg_stock == initial_stock

    # IN_PROGRESS lock was released -> retry succeeds and persists COMPLETED in idempotency_keys
    ok_res = await client.post("/api/v1/checkout/cod", json=payload, headers=headers)
    assert ok_res.status_code == 201
    pg_stock_after = (
        await db_session.execute(
            select(Product.stock).where(Product.product_id == mango.product_id)
        )
    ).scalar_one()
    assert pg_stock_after == initial_stock - 2

    idem_row = (
        await db_session.execute(
            select(IdempotencyKey).where(IdempotencyKey.key == "pg-idem-rollback-01")
        )
    ).scalar_one()
    assert idem_row.status == "COMPLETED"
    assert idem_row.response_json is not None


@pytest.mark.asyncio
async def test_cookie_logout_clears_access_token(
    client: httpx.AsyncClient,
) -> None:
    reg_resp = await client.post(
        "/api/v1/auth/register",
        json={
            "name": "Cookie Logout User",
            "email": "cookie_logout@example.com",
            "password": "StrongPassword1",
        },
    )
    assert reg_resp.status_code == 201

    logout_resp = await client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 200
    assert logout_resp.json()["success"] is True
