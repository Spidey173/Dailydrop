"""
Unit and integration tests for Main Blueprint, static informational views, and contact messages.
"""

import pytest
from app import create_app
from services.contact_service import ContactService
from core.database import get_db_connection


@pytest.fixture
def client():
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        yield client


def test_public_pages(client):
    public_endpoints = [
        "/",
        "/index",
        "/about_us",
        "/faqs",
        "/privacy_policy_signup",
        "/privacy_policy_login",
        "/privacy_policy_signup_home",
        "/terms_login",
        "/terms_signup",
        "/terms_signup_home",
    ]
    for ep in public_endpoints:
        res = client.get(ep)
        assert res.status_code == 200, f"Failed for public endpoint: {ep}"


def test_contact_service_submission():
    name = "Feedback User"
    email = "feedback_test@example.com"
    subject = "General Feedback"
    message = "Love the quick delivery and fresh groceries!"

    success, msg, msg_id = ContactService.submit_message(
        user_id=None, name=name, email=email, phone="9876543210", subject=subject, message=message
    )
    assert success is True
    assert msg_id is not None

    # Cleanup message
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM contact_messages WHERE id = %s", (msg_id,))


def test_verification_endpoints(client):
    """
    Verify core application endpoints required for production verification:
    /healthz, /, /api/v1/products, and /admin/login.
    """
    # 1. /healthz
    res_health = client.get("/healthz")
    assert res_health.status_code == 200
    health_data = res_health.get_json()
    assert health_data["status"] == "healthy"
    assert "database" in health_data["components"]
    assert "redis" in health_data["components"]

    # 2. Storefront root /
    res_root = client.get("/")
    assert res_root.status_code == 200
    assert b"DailyDrop" in res_root.data or b"Daily Drop" in res_root.data

    # 3. GET /api/v1/products
    res_products = client.get("/api/v1/products?per_page=12")
    assert res_products.status_code == 200
    prods_data = res_products.get_json()
    assert prods_data["success"] is True
    assert len(prods_data["products"]) == 12
    assert prods_data["total"] > 100

    # 4. Admin login page /admin/login (and /admin_login)
    for path in ["/admin/login", "/admin_login"]:
        res_admin = client.get(path)
        assert res_admin.status_code == 200
        assert b"Admin" in res_admin.data


def test_healthz_reports_live_outbox_counts(client):
    """Verify /healthz reports live pending, in_progress, dead_letter outbox metrics and RQ idle state."""
    from services.outbox_service import OutboxService

    res_empty = client.get("/healthz")
    assert res_empty.status_code == 200
    worker_empty = res_empty.get_json()["components"]["worker"]
    assert worker_empty["queue"] == "dailydrop_tasks"
    assert worker_empty["relay"] == "transactional_outbox"
    assert worker_empty["status"] == "idle"
    assert worker_empty["active_workers"] == 0
    assert worker_empty["rq"]["status"] == "no_active_workers"
    assert worker_empty["outbox"]["status"] == "healthy"
    assert worker_empty["pending"] == 0
    assert worker_empty["dead_letter"] == 0

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            ev1 = OutboxService.record_event(cur, "ORDER_CREATED", "order", "901", {"order_id": 901})
            ev2 = OutboxService.record_event(cur, "ORDER_CREATED", "order", "902", {"order_id": 902})
            assert ev1 and ev2
    OutboxService.mark_dead_letter(ev2, "Simulated permanent failure")

    res_populated = client.get("/healthz")
    assert res_populated.status_code == 200
    worker_pop = res_populated.get_json()["components"]["worker"]
    assert worker_pop["pending"] == 1
    assert worker_pop["dead_letter"] == 1
    assert worker_pop["status"] == "degraded"
    assert worker_pop["outbox"] == {
        "relay": "transactional_outbox",
        "status": "degraded",
        "pending": 1,
        "in_progress": 0,
        "dead_letter": 1,
    }


def test_healthz_rq_worker_liveness_and_failure_modes(client, monkeypatch):
    """Verify /healthz reports active RQ workers, Redis outages, and RQ inspection failures safely."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from redis.exceptions import ConnectionError as RedisConnectionError
    from services.redis_service import RedisService

    # 1. One or more active RQ workers -> worker.status == 'healthy' and rq.status == 'active'
    fake_workers = [SimpleNamespace(name="worker-1"), SimpleNamespace(name="worker-2")]
    with patch("rq.Worker.all", return_value=fake_workers):
        res_active = client.get("/healthz")
    assert res_active.status_code == 200
    body_active = res_active.get_json()
    assert body_active["status"] == "healthy"
    assert body_active["components"]["redis"]["status"] == "connected"
    assert body_active["components"]["worker"]["status"] == "healthy"
    assert body_active["components"]["worker"]["active_workers"] == 2
    assert body_active["components"]["worker"]["rq"]["status"] == "active"
    assert body_active["components"]["worker"]["rq"]["workers"] == ["worker-1", "worker-2"]

    # 2. RQ Worker inspection failure -> does not crash app; marks worker/rq degraded/error
    with patch("rq.Worker.all", side_effect=RuntimeError("RQ metadata corrupt")):
        res_rq_err = client.get("/healthz")
    assert res_rq_err.status_code == 200
    body_rq_err = res_rq_err.get_json()
    assert body_rq_err["status"] == "healthy"
    assert body_rq_err["components"]["worker"]["status"] == "degraded"
    assert body_rq_err["components"]["worker"]["active_workers"] is None
    assert body_rq_err["components"]["worker"]["rq"]["status"] == "error"

    # 3. Redis connection failure (is_available returns False) -> HTTP 503 degraded, rq unavailable
    monkeypatch.setattr(RedisService, "is_available", classmethod(lambda cls: False))
    res_redis_down = client.get("/healthz")
    assert res_redis_down.status_code == 503
    body_redis_down = res_redis_down.get_json()
    assert body_redis_down["status"] == "degraded"
    assert body_redis_down["components"]["redis"]["status"] == "degraded"
    assert body_redis_down["components"]["worker"]["rq"]["status"] == "unavailable"
    assert body_redis_down["components"]["worker"]["active_workers"] is None

    # 4. Redis connection exception -> HTTP 503 degraded without unhandled exception
    monkeypatch.setattr(
        RedisService,
        "is_available",
        classmethod(lambda cls: (_ for _ in ()).throw(RedisConnectionError("Redis offline"))),
    )
    res_redis_exc = client.get("/healthz")
    assert res_redis_exc.status_code == 503
    body_redis_exc = res_redis_exc.get_json()
    assert body_redis_exc["status"] == "degraded"
    assert body_redis_exc["components"]["redis"]["status"] == "error"
    assert body_redis_exc["components"]["worker"]["rq"]["status"] == "unavailable"


def test_root_route_authenticated_vs_guest(client):
    """
    Ensure root / displays intro to guests, but renders the storefront for logged-in customers
    and redirects admins to the admin dashboard.
    """
    # 1. Guest -> intro page
    res_guest = client.get("/")
    assert res_guest.status_code == 200
    assert b"Everything You Need" in res_guest.data
    assert b"Shop Now" in res_guest.data

    # 2. Customer logged in -> storefront index.html
    with client.session_transaction() as sess:
        sess["user_id"] = 1
        sess["user_role"] = "customer"
        sess["name"] = "Customer One"
        sess["email"] = "customer@example.com"

    res_customer = client.get("/")
    assert res_customer.status_code == 200
    # Storefront should display categories and products, not intro hero
    assert (
        b"Explore by Category" in res_customer.data
        or b"Shop by Category" in res_customer.data
        or b"DailyDrop" in res_customer.data
    )
    assert b"Everything You Need" not in res_customer.data

    # 3. /index, /store, /shop should also render storefront directly
    for path in ["/index", "/store", "/shop"]:
        res_store = client.get(path)
        assert res_store.status_code == 200
        assert b"DailyDrop" in res_store.data

    # 4. Admin logged in -> redirects to admin_dashboard
    with client.session_transaction() as sess:
        sess["user_id"] = 2
        sess["user_role"] = "admin"
        sess["name"] = "Admin One"
        sess["email"] = "admin@example.com"

    res_admin = client.get("/")
    assert res_admin.status_code == 302
    assert "/admin/dashboard" in res_admin.headers["Location"]
