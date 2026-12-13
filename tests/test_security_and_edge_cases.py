"""Tests for config validation, rate limiting, CSRF/cookie auth, log redaction, Razorpay demo/retry, UI auth flows, and regression guards."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import Settings, is_weak_key, to_async_postgres_url, to_sync_postgres_url
from app.core.logging import JsonLogFormatter, SanitizingLogFormatter
from app.core.security import generate_csrf_token, verify_csrf_token
from app.integrations.razorpay import AsyncRazorpayClient, razorpay_client
from app.integrations.redis import redis_manager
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
            REDIS_URL="redis://localhost:6379/0",
            RAZORPAY_WEBHOOK_SECRET="whsec_strong",
        ).validate_startup()

    # Production with DEMO_PAYMENTS=True -> ValueError
    strong = "ProdStrongSecretKey_9876543210_ABCDEF!"
    with pytest.raises(ValueError, match="DEMO_PAYMENTS"):
        Settings(
            APP_ENV="production",
            TESTING=False,
            SECRET_KEY=strong,
            JWT_SECRET_KEY=strong,
            DATABASE_URL="postgresql://localhost:5432/db",
            REDIS_URL="redis://localhost:6379/0",
            RAZORPAY_WEBHOOK_SECRET="whsec_distinct_secret",
            RAZORPAY_KEY_SECRET="rzp_key_secret",
            DEMO_PAYMENTS=True,
        ).validate_startup()

    # Valid production config passes
    assert (
        Settings(
            APP_ENV="production",
            TESTING=False,
            SECRET_KEY=strong,
            JWT_SECRET_KEY=strong,
            DATABASE_URL="postgresql://localhost:5432/db",
            REDIS_URL="redis://localhost:6379/0",
            RAZORPAY_WEBHOOK_SECRET="whsec_distinct_secret",
            RAZORPAY_KEY_SECRET="rzp_key_secret",
            DEMO_PAYMENTS=False,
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
async def test_razorpay_demo_mode_and_redis_cache_helpers(app_instance) -> None:
    demo_cfg = Settings(
        APP_ENV="development",
        TESTING=False,
        DEMO_PAYMENTS=True,
        RAZORPAY_KEY_ID="",
        RAZORPAY_KEY_SECRET="",
    )
    demo_client = AsyncRazorpayClient()
    demo_client.init(demo_cfg)
    try:
        assert demo_client.is_demo_mode is True
        order = await demo_client.create_order(amount_paise=12500, receipt="rcpt_1")
        assert order["id"].startswith("order_demo_")
        assert demo_client.verify_payment_signature(
            razorpay_order_id=order["id"],
            razorpay_payment_id="pay_demo_1",
            razorpay_signature="any",
        )
        refund = await demo_client.initiate_refund(payment_id="pay_demo_1", amount_paise=12500)
        assert refund["id"].startswith("rfnd_demo_")
    finally:
        await demo_client.close()

    # Exercise Redis JSON cache & traffic pulse helpers
    assert await redis_manager.set_json("test:json:key", {"hello": "world"}, ttl=60) is True
    assert await redis_manager.get_json("test:json:key") == {"hello": "world"}
    assert await redis_manager.get_stock(999999) is None
    await redis_manager.record_traffic_pulse("traffic:pulse:test", ttl=60)
    assert await redis_manager.delete("test:json:key", "traffic:pulse:test") is True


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

    # Admin API orders list, POST /traffic/pulse, multipart /edit, and manual outbox trigger
    adm_orders = await client.get("/api/v1/admin/orders", headers=admin_auth["headers"])
    assert adm_orders.status_code == 200
    pulse_post = await client.post("/api/v1/admin/traffic/pulse", headers=admin_auth["headers"])
    assert pulse_post.status_code == 200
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

    outbox_proc = await client.post("/api/v1/admin/outbox/process", headers=admin_auth["headers"])
    assert outbox_proc.status_code == 200
    assert outbox_proc.json()["success"] is True


@pytest.mark.asyncio
async def test_audit_regressions_payment_race_order_state_machine_and_cookie_refresh(
    client: httpx.AsyncClient, admin_auth, customer_auth, seeded_products, db_session, monkeypatch
) -> None:
    import asyncio

    from sqlalchemy import select

    from app.core.config import get_settings
    from app.models.order import Order

    # 1. Cookie-only POST /api/v1/auth/refresh works without JSON body
    reg_res = await client.post(
        "/api/v1/auth/register",
        json={
            "name": "Cookie User",
            "email": "cookie_refresh@example.com",
            "password": "CookieUser123",
        },
    )
    assert reg_res.status_code == 201
    cookie_refresh = await client.post("/api/v1/auth/refresh")
    assert cookie_refresh.status_code == 200
    assert "access_token" in cookie_refresh.json()

    # 2. Razorpay create-order honors Idempotency-Key and includes order_id & amount
    mango = seeded_products[0]
    initial_stock = mango.stock
    mock_create = AsyncMock(
        return_value={"id": "order_race_test_01", "amount": 52700, "currency": "INR"}
    )
    monkeypatch.setattr(razorpay_client, "create_order", mock_create)

    idem_key = "rzp-idem-key-001"
    r1 = await client.post(
        "/api/v1/payments/create-order",
        json={
            "full_name": "Alice",
            "phone_number": "9876543210",
            "address": "123 MG Road",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 2}],
        },
        headers={**customer_auth["headers"], "Idempotency-Key": idem_key},
    )
    assert r1.status_code == 201
    body1 = r1.json()
    assert body1["order_id"] == "order_race_test_01"
    assert body1["amount"] == body1["amount_paise"]

    # Replay with same Idempotency-Key does not call Razorpay twice
    r2 = await client.post(
        "/api/v1/payments/create-order",
        json={
            "full_name": "Alice",
            "phone_number": "9876543210",
            "address": "123 MG Road",
            "city": "Bengaluru",
            "products": [{"product_id": mango.product_id, "quantity": 2}],
        },
        headers={**customer_auth["headers"], "Idempotency-Key": idem_key},
    )
    assert r2.status_code == 201
    assert r2.json()["order_id"] == "order_race_test_01"
    assert mock_create.await_count == 1

    # 3. Concurrent /payments/verify + /webhooks/razorpay finalize exactly ONCE
    pay_id = "pay_race_test_01"
    pay_sig = hmac.new(
        get_settings().RAZORPAY_KEY_SECRET.encode(),
        f"order_race_test_01|{pay_id}".encode(),
        hashlib.sha256,
    ).hexdigest()
    wh_body = json.dumps(
        {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": pay_id, "order_id": "order_race_test_01"}}},
        }
    ).encode()
    wh_sig = hmac.new(
        get_settings().RAZORPAY_WEBHOOK_SECRET.encode(), wh_body, hashlib.sha256
    ).hexdigest()

    v_res, w_res = await asyncio.gather(
        client.post(
            "/api/v1/payments/verify",
            json={
                "razorpay_order_id": "order_race_test_01",
                "razorpay_payment_id": pay_id,
                "razorpay_signature": pay_sig,
            },
            headers=customer_auth["headers"],
        ),
        client.post(
            "/api/v1/webhooks/razorpay",
            content=wh_body,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": wh_sig},
        ),
    )
    assert v_res.status_code == 200
    assert w_res.status_code == 200

    orders_for_pay = list(
        (await db_session.execute(select(Order).where(Order.payment_id == pay_id))).scalars().all()
    )
    assert len(orders_for_pay) == 1
    order_id = orders_for_pay[0].order_id

    prod_after = await client.get(f"/api/v1/products/{mango.product_id}")
    assert prod_after.json()["stock"] == initial_stock - 2

    # 4. Order state machine enforces forward-only transitions & customer cancel restores stock
    to_ofd = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Out for Delivery"},
        headers=admin_auth["headers"],
    )
    assert to_ofd.status_code == 200

    # Backward transition Out for Delivery -> Paid must be rejected (409)
    backward = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "Paid"},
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
async def test_inventory_rollback_and_cache_not_leaked_on_checkout_failure(
    client: httpx.AsyncClient, db_session, customer_auth, seeded_products, monkeypatch
) -> None:
    from sqlalchemy import select

    from app.models.idempotency import IdempotencyKey
    from app.models.product import Product
    from app.repositories.order_repo import OrderRepository

    mango = seeded_products[0]
    initial_stock = mango.stock
    await redis_manager.set_stock(mango.product_id, initial_stock)
    await redis_manager.set_json("catalog:all_products", [{"cached": True}])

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

    # Failed transaction raises/500s -> Postgres AND Redis roll back cleanly, catalog cache intact
    try:
        fail_res = await client.post("/api/v1/checkout/cod", json=payload, headers=headers)
        assert fail_res.status_code == 500
    except RuntimeError:
        pass

    assert await redis_manager.get_stock(mango.product_id) == initial_stock
    assert await redis_manager.get_json("catalog:all_products") == [{"cached": True}]
    pg_stock = (
        await db_session.execute(
            select(Product.stock).where(Product.product_id == mango.product_id)
        )
    ).scalar_one()
    assert pg_stock == initial_stock

    # IN_PROGRESS lock was released -> retry succeeds and persists COMPLETED in idempotency_keys
    ok_res = await client.post("/api/v1/checkout/cod", json=payload, headers=headers)
    assert ok_res.status_code == 201
    assert await redis_manager.get_stock(mango.product_id) == initial_stock - 2
    assert await redis_manager.get_json("catalog:all_products") is None

    idem_row = (
        await db_session.execute(
            select(IdempotencyKey).where(IdempotencyKey.key == "pg-idem-rollback-01")
        )
    ).scalar_one()
    assert idem_row.status == "COMPLETED"
    assert idem_row.response_json is not None


@pytest.mark.asyncio
async def test_outbox_two_phase_lease_redis_stream_and_refund_idempotency(
    app_instance, db_session, monkeypatch
) -> None:
    from sqlalchemy import select

    from app.core.database import db_manager
    from app.models.outbox import OutboxEvent
    from app.repositories.outbox_repo import OutboxRepository
    from app.services.outbox_service import ORDER_EVENTS_STREAM, OutboxService

    # 1. ORDER_CREATED publishes cleanly to Redis Stream dailydrop:order_events
    async with db_manager.session_factory() as s1:
        await OutboxRepository(s1).enqueue_event(
            event_type="ORDER_CREATED",
            aggregate_type="Order",
            aggregate_id="101",
            payload={"order_id": 101, "total_amount": "199.00"},
        )
        await s1.commit()

    async with db_manager.session_factory() as s2:
        stats = await OutboxService(s2).process_pending_events(batch_size=10)
        assert stats["processed"] == 1

    assert redis_manager.client is not None
    stream_entries = await redis_manager.client.xrange(ORDER_EVENTS_STREAM, count=10)
    assert len(stream_entries) == 1
    assert stream_entries[0][1]["event_type"] == "ORDER_CREATED"

    # 2. Two-phase lease releases DB locks before external HTTP call
    async with db_manager.session_factory() as s3:
        await OutboxRepository(s3).enqueue_event(
            event_type="REFUND_REQUIRED",
            aggregate_type="Payment",
            aggregate_id="pay_lease_01",
            payload={"payment_id": "pay_lease_01", "amount_paise": 5000},
        )
        await s3.commit()

    observed_during_dispatch = {}

    async def inspect_during_refund(**kwargs):
        async with db_manager.session_factory() as probe_session:
            row = (
                await probe_session.execute(
                    select(OutboxEvent).where(OutboxEvent.aggregate_id == "pay_lease_01")
                )
            ).scalar_one()
            observed_during_dispatch["status"] = row.status
            observed_during_dispatch["locked_until"] = row.locked_until
            # Concurrent worker claim does not block or double-claim while leased
            concurrent_claim = await OutboxRepository(probe_session).claim_batch(batch_size=10)
            observed_during_dispatch["concurrent_claimed"] = len(concurrent_claim)
            await probe_session.commit()
        return {"id": "rfnd_lease_01", "status": "processed"}

    monkeypatch.setattr(razorpay_client, "initiate_refund", inspect_during_refund)
    async with db_manager.session_factory() as s4:
        lease_stats = await OutboxService(s4).process_pending_events(batch_size=10)
        assert lease_stats["processed"] == 1

    assert observed_during_dispatch["status"] == "PROCESSING"
    assert observed_during_dispatch["locked_until"] is not None
    assert observed_during_dispatch["concurrent_claimed"] == 0

    finished = (
        await db_session.execute(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == "pay_lease_01")
        )
    ).scalar_one()
    assert finished.status == "PROCESSED"
    assert finished.locked_until is None

    # 3. Razorpay initiate_refund checks existing refunds after timeout & on retry (no double refund)
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        post_count = sum(1 for m, _ in calls if m == "POST")
        if request.method == "GET" and request.url.path.endswith("/refunds"):
            # Pre-check finds none before POST; post-timeout GET finds created refund
            if post_count == 0:
                return httpx.Response(200, json={"items": []})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "rfnd_recovered_01",
                            "amount": 5000,
                            "receipt": "dd_rfnd_pay_timeout_01",
                            "status": "processed",
                        }
                    ]
                },
            )
        if request.method == "POST":
            raise httpx.ReadTimeout("Simulated read timeout after gateway accepted refund")
        return httpx.Response(404)

    rzp = AsyncRazorpayClient()
    rzp._key_id = "rzp_test_key"
    rzp._key_secret = "rzp_test_secret"
    rzp._demo_payments = False
    rzp._client = httpx.AsyncClient(
        base_url="https://api.razorpay.com/v1",
        transport=httpx.MockTransport(handler),
    )
    try:
        first_res = await rzp.initiate_refund(payment_id="pay_timeout_01", amount_paise=5000)
        assert first_res["id"] == "rfnd_recovered_01"
        assert sum(1 for m, _ in calls if m == "POST") == 1

        # Second attempt finds existing refund via GET without issuing another POST
        second_res = await rzp.initiate_refund(payment_id="pay_timeout_01", amount_paise=5000)
        assert second_res["id"] == "rfnd_recovered_01"
        assert sum(1 for m, _ in calls if m == "POST") == 1
    finally:
        await rzp.close()


@pytest.mark.asyncio
async def test_prometheus_route_template_bounded_and_cookie_logout_without_access_token(
    client: httpx.AsyncClient, db_session
) -> None:
    from sqlalchemy import select

    from app.models.user import RefreshToken

    # 1. Random 404 URLs must collapse to path_template="__unmatched__" in /metrics
    probe = "/random-bot-scan-path-999999"
    not_found = await client.get(probe)
    assert not_found.status_code == 404

    metrics_resp = await client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert 'path_template="__unmatched__"' in metrics_resp.text
    assert probe not in metrics_resp.text

    # 2. Browser cookie logout without active access_token still revokes refresh_token cookie in DB
    reg_resp = await client.post(
        "/api/v1/auth/register",
        json={
            "name": "Cookie Logout User",
            "email": "cookie_logout@example.com",
            "password": "StrongPassword1",
        },
    )
    assert reg_resp.status_code == 201
    user_id = reg_resp.json()["user"]["id"]

    # Simulate expired/missing access_token cookie while refresh_token cookie remains
    client.cookies.delete("access_token")
    logout_resp = await client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 200

    tokens = list(
        (await db_session.execute(select(RefreshToken).where(RefreshToken.user_id == user_id)))
        .scalars()
        .all()
    )
    assert len(tokens) >= 1
    assert all(t.revoked is True for t in tokens)

    refresh_after = await client.post("/api/v1/auth/refresh")
    assert refresh_after.status_code == 401
