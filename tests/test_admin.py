"""
Unit and integration tests for Admin Blueprint, permissions, and management APIs.
"""

import pytest
from app import create_app


@pytest.fixture
def admin_client():
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["name"] = "Admin User"
            sess["email"] = "admin_dailydrop@gmail.com"
            sess["user_role"] = "admin"
        yield client


@pytest.fixture
def unauthorized_client():
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        yield client


def test_admin_dashboard_access(admin_client, unauthorized_client):
    # Admin allowed
    res_admin = admin_client.get("/admin/dashboard")
    assert res_admin.status_code == 200

    # Non-admin redirected
    res_unauth = unauthorized_client.get("/admin/dashboard", follow_redirects=False)
    assert res_unauth.status_code == 302


def test_admin_analytics_api(admin_client, unauthorized_client):
    # Admin allowed
    res = admin_client.get("/api/v1/admin/analytics")
    assert res.status_code == 200
    data = res.get_json()
    assert data["success"] is True
    assert "stats" in data
    assert "sales_info" in data
    assert "cohort_matrix" in data
    assert "market_basket" in data
    assert isinstance(data["cohort_matrix"], list)
    assert isinstance(data["market_basket"], list)
    assert "rfm_customers" in data
    assert isinstance(data["rfm_customers"], list)

    # Test Customer Audience Segments API
    seg_res = admin_client.get("/api/v1/admin/customers/segments?segment=all")
    assert seg_res.status_code == 200
    seg_data = seg_res.get_json()
    assert seg_data["success"] is True
    assert "customers" in seg_data
    assert isinstance(seg_data["customers"], list)
    if seg_data["customers"]:
        assert "name" in seg_data["customers"][0]
        assert "email" in seg_data["customers"][0]

    # Filter by at_risk
    risk_res = admin_client.get("/api/v1/admin/customers/segments?segment=at_risk")
    assert risk_res.status_code == 200
    assert risk_res.get_json()["success"] is True

    # Unauthorized receives 401
    unauth_res = unauthorized_client.get("/api/v1/admin/analytics")
    assert unauth_res.status_code == 401
    unauth_seg = unauthorized_client.get("/api/v1/admin/customers/segments")
    assert unauth_seg.status_code == 401


def test_admin_product_management(admin_client):
    # 1. Add product
    add_res = admin_client.post(
        "/api/v1/admin/products/add",
        data={"name": "Test Integration Product", "price": "19.99", "category": "Grocery", "stock": "40"},
    )
    assert add_res.status_code == 201
    prod_data = add_res.get_json()
    assert prod_data["success"] is True
    prod_id = prod_data["product_id"]

    # 2. Update price
    price_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json={"price": 24.99})
    assert price_res.status_code == 200
    assert price_res.get_json()["new_price"] == 24.99

    # 3. Update stock
    stock_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/stock", json={"stock": 65})
    assert stock_res.status_code == 200
    assert stock_res.get_json()["new_stock"] == 65

    # 4. Delete product
    del_res = admin_client.delete(f"/api/v1/admin/products/{prod_id}/delete")
    assert del_res.status_code == 200
    assert del_res.get_json()["success"] is True


def test_admin_post_routes_enforce_csrf_and_accept_valid_token():
    """
    F3 verification: with WTF_CSRF_ENABLED=True, every admin POST route returns 400
    without X-CSRFToken and 2xx with a valid CSRF token from the admin dashboard.
    """
    import re
    from services.contact_service import ContactService
    from services.order_service import OrderService

    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = True

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["name"] = "Admin User"
            sess["email"] = "admin_dailydrop@gmail.com"
            sess["user_role"] = "admin"

        dash = client.get("/admin/dashboard")
        assert dash.status_code == 200
        html = dash.get_data(as_text=True)
        match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
        assert match is not None, "Expected csrf-token meta tag on /admin/dashboard"
        csrf_token = match.group(1)
        headers = {"X-CSRFToken": csrf_token}

        # Confirm addProductForm and editProductForm render hidden csrf_token inputs
        assert 'id="addProductForm"' in html
        assert 'id="editProductForm"' in html
        assert html.count('name="csrf_token"') >= 2

        # 1. /api/v1/admin/products/add
        add_payload = {"name": "CSRF Test Item", "price": "45.00", "category": "Grocery", "stock": "15"}
        assert client.post("/api/v1/admin/products/add", data=add_payload).status_code == 400
        add_ok = client.post("/api/v1/admin/products/add", data=add_payload, headers=headers)
        assert add_ok.status_code == 201
        pid = add_ok.get_json()["product_id"]

        # 2. /api/v1/admin/products/<id>/price
        assert client.post(f"/api/v1/admin/products/{pid}/price", json={"price": 55.0}).status_code == 400
        assert (
            client.post(f"/api/v1/admin/products/{pid}/price", json={"price": 55.0}, headers=headers).status_code == 200
        )

        # 3. /api/v1/admin/products/<id>/stock
        assert client.post(f"/api/v1/admin/products/{pid}/stock", json={"stock": 25}).status_code == 400
        assert (
            client.post(f"/api/v1/admin/products/{pid}/stock", json={"stock": 25}, headers=headers).status_code == 200
        )

        # 4. /api/v1/admin/products/<id>/edit
        edit_payload = {"name": "CSRF Test Item Edited", "price": "60.00", "category": "Grocery", "stock": "20"}
        assert client.post(f"/api/v1/admin/products/{pid}/edit", data=edit_payload).status_code == 400
        assert client.post(f"/api/v1/admin/products/{pid}/edit", data=edit_payload, headers=headers).status_code == 200

        # 5. /api/v1/admin/orders/<id>/status
        ok_ord, _, order_id = OrderService.create_order(
            user_id=2,
            full_name="CSRF Order User",
            phone_number="9876543210",
            address="123 CSRF St",
            products=[{"product_id": pid, "name": "CSRF Test Item Edited", "price": 60.0, "quantity": 1}],
            total_amount=90.0,
            payment_method="COD",
        )
        assert ok_ord and order_id is not None
        assert client.post(f"/api/v1/admin/orders/{order_id}/status", json={"status": "Packed"}).status_code == 400
        assert (
            client.post(
                f"/api/v1/admin/orders/{order_id}/status", json={"status": "Packed"}, headers=headers
            ).status_code
            == 200
        )

        # 6. /api/v1/admin/messages/<id>/delete
        ContactService.submit_message(None, "CSRF Sender", "csrf@example.com", "9876543210", "Help", "CSRF test msg")
        msgs = ContactService.get_all_messages()
        msg_id = msgs[0]["id"]
        assert client.post(f"/api/v1/admin/messages/{msg_id}/delete", json={}).status_code == 400
        assert client.post(f"/api/v1/admin/messages/{msg_id}/delete", json={}, headers=headers).status_code == 200

        # 7. /api/v1/admin/traffic/pulse & /api/v1/admin/traffic/catchup
        assert client.post("/api/v1/admin/traffic/pulse", json={"count": 1}).status_code == 400
        assert client.post("/api/v1/admin/traffic/pulse", json={"count": 1}, headers=headers).status_code == 200
        assert client.post("/api/v1/admin/traffic/catchup", json={}).status_code == 400
        assert client.post("/api/v1/admin/traffic/catchup", json={}, headers=headers).status_code == 200

        # 8. /api/v1/admin/products/<id>/delete
        assert client.post(f"/api/v1/admin/products/{pid}/delete", json={}).status_code == 400
        assert client.post(f"/api/v1/admin/products/{pid}/delete", json={}, headers=headers).status_code == 200


def test_admin_common_js_csv_export_uses_template_literal_and_computed_sla():
    """F10: common.js CSV export must use a template literal and compute SLA from citySla data (no hardcoded 97.9%)."""
    from pathlib import Path

    common_js = Path(__file__).resolve().parent.parent / "static" / "js" / "admin" / "common.js"
    content = common_js.read_text(encoding="utf-8")

    assert "'₹${stats.total_revenue" not in content
    assert "97.9%" not in content
    assert "`₹${stats.total_revenue || 0}," in content
    assert "${overallSlaLabel}" in content


def test_admin_update_product_price_formats_inr_currency(admin_client):
    """Task 1: api_update_product_price must format the confirmation message with ₹ (INR), not $."""
    add_res = admin_client.post(
        "/api/v1/admin/products/add",
        data={"name": "INR Price Test Item", "price": "100.00", "category": "Grocery", "stock": "10"},
    )
    assert add_res.status_code == 201
    prod_id = add_res.get_json()["product_id"]

    price_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json={"price": 149.5})
    assert price_res.status_code == 200
    payload = price_res.get_json()
    assert payload["success"] is True
    assert payload["new_price"] == 149.5
    assert payload["message"] == "Price updated to ₹149.50"
    assert "$" not in payload["message"]


def test_admin_update_product_price_decimal_validation_and_precision(admin_client, monkeypatch):
    """Price update parses via CurrencyService.to_decimal, preserves Decimal in DB, and rejects bad values."""
    from decimal import Decimal
    from unittest.mock import patch
    import psycopg2
    from core.database import DatabaseError, get_db_connection
    from services.product_service import ProductService

    add_res = admin_client.post(
        "/api/v1/admin/products/add",
        data={"name": "Decimal Price Item", "price": "50.00", "category": "Grocery", "stock": "10"},
    )
    assert add_res.status_code == 201
    prod_id = add_res.get_json()["product_id"]

    # Invalid, missing, zero, and negative prices must all be rejected with HTTP 400
    invalid_payloads = [
        {},
        {"price": None},
        {"price": ""},
        {"price": "   "},
        {"price": "not-a-number"},
        {"price": True},
        {"price": "NaN"},
        {"price": "Infinity"},
        {"price": 0},
        {"price": "0"},
        {"price": "0.00"},
        {"price": "0.001"},
        {"price": -10},
        {"price": "-25.50"},
    ]
    for bad in invalid_payloads:
        res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json=bad)
        assert res.status_code == 400, f"Expected 400 for payload {bad!r}, got {res.status_code}"
        body = res.get_json()
        assert body["success"] is False
        assert "error" in body

    # Valid string decimal price passes exact Decimal to ProductService.update_price and PostgreSQL
    seen_prices = []
    orig_update_price = ProductService.update_price

    def _spy_update_price(pid, price, raise_on_error=False):
        seen_prices.append((pid, price, type(price)))
        return orig_update_price(pid, price, raise_on_error=raise_on_error)

    monkeypatch.setattr(ProductService, "update_price", staticmethod(_spy_update_price))

    ok_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json={"price": "99.95"})
    assert ok_res.status_code == 200
    ok_body = ok_res.get_json()
    assert ok_body["success"] is True
    assert ok_body["product_id"] == prod_id
    assert ok_body["new_price"] == 99.95
    assert ok_body["message"] == "Price updated to ₹99.95"

    assert len(seen_prices) == 1
    assert seen_prices[0][1] == Decimal("99.95")
    assert seen_prices[0][2] is Decimal

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT price FROM products WHERE product_id = %s", (prod_id,))
            db_price = cur.fetchone()[0]
    assert db_price == Decimal("99.95")

    # Database errors must return 500, not 400 invalid user input
    with patch("repositories.product_repository.get_db_connection", side_effect=DatabaseError("db timeout")):
        db_err_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json={"price": "120.00"})
        assert db_err_res.status_code == 500
        assert db_err_res.get_json()["success"] is False

    with patch("repositories.product_repository.get_db_connection", side_effect=psycopg2.OperationalError("conn lost")):
        pg_err_res = admin_client.post(f"/api/v1/admin/products/{prod_id}/price", json={"price": "120.00"})
        assert pg_err_res.status_code == 500
        assert pg_err_res.get_json()["success"] is False


def test_admin_dashboard_limits_inquiries_to_latest_10(admin_client):
    """admin_dashboard must load only the latest 10 inquiries via get_messages_paginated(limit=10, offset=0)."""
    from services.contact_service import ContactService

    for i in range(15):
        ok, msg, _ = ContactService.submit_message(
            user_id=2,
            name=f"Dash Inquiry {i:02d}",
            email=f"dash_inq_{i:02d}@example.com",
            phone="9876543210",
            subject=f"Dash Subject {i:02d}",
            message=f"Dashboard inquiry body {i:02d}",
        )
        assert ok, msg

    dash_res = admin_client.get("/admin/dashboard")
    assert dash_res.status_code == 200
    html = dash_res.get_data(as_text=True)

    # Latest 10 (indices 05..14) are present; oldest 5 (indices 00..04) are excluded
    for i in range(5, 15):
        assert f"dash_inq_{i:02d}@example.com" in html
    for i in range(0, 5):
        assert f"dash_inq_{i:02d}@example.com" not in html
    assert html.count('id="msg-row-') == 10
    assert '<span class="tab-badge" id="inquiriesBadge">15</span>' in html
    assert '<span id="inquiriesTableCount">15</span>' in html

    # Dedicated paginated admin_inquiries route remains unchanged and serves all 15
    inq_res = admin_client.get("/admin/inquiries?limit=50&offset=0&format=json")
    assert inq_res.status_code == 200
    inq_data = inq_res.get_json()
    assert inq_data["total"] == 15
    assert len(inq_data["inquiries"]) == 15


def test_admin_add_and_edit_product_decimal_validation_and_persistence(admin_client, monkeypatch):
    """api_add_product and api_edit_product parse prices via CurrencyService.to_decimal and persist Decimal."""
    from decimal import Decimal
    from core.database import get_db_connection
    from services.product_service import ProductService

    invalid_prices = [None, "", "   ", "abc", True, False, "NaN", "Infinity", 0, "0", "0.00", "0.001", -5, "-19.99"]

    # api_add_product rejects missing price
    missing_res = admin_client.post("/api/v1/admin/products/add", json={"name": "No Price", "category": "Grocery"})
    assert missing_res.status_code == 400
    assert missing_res.get_json()["success"] is False

    for bad in invalid_prices:
        res = admin_client.post(
            "/api/v1/admin/products/add",
            json={"name": "Bad Add Price", "price": bad, "category": "Grocery", "stock": 10},
        )
        assert res.status_code == 400, f"Expected 400 on /add for price={bad!r}, got {res.status_code}"
        assert res.get_json()["success"] is False

    seen_add = []
    orig_create = ProductService.create_product

    def _spy_create(**kwargs):
        seen_add.append((kwargs["price"], type(kwargs["price"])))
        return orig_create(**kwargs)

    monkeypatch.setattr(ProductService, "create_product", staticmethod(_spy_create))

    add_res = admin_client.post(
        "/api/v1/admin/products/add",
        json={"name": "Decimal Add Product", "price": "149.95", "category": "Grocery", "stock": 12},
    )
    assert add_res.status_code == 201
    prod_id = add_res.get_json()["product_id"]
    assert seen_add == [(Decimal("149.95"), Decimal)]

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT price FROM products WHERE product_id = %s", (prod_id,))
            assert cur.fetchone()[0] == Decimal("149.95")

    # api_edit_product rejects invalid price values when price key is provided
    for bad in invalid_prices:
        res = admin_client.post(
            f"/api/v1/admin/products/{prod_id}/edit",
            json={"name": "Decimal Add Product", "price": bad},
        )
        assert res.status_code == 400, f"Expected 400 on /edit for price={bad!r}, got {res.status_code}"
        assert res.get_json()["success"] is False

    # Partial edit without price succeeds without touching price
    partial_res = admin_client.post(
        f"/api/v1/admin/products/{prod_id}/edit",
        json={"name": "Decimal Partial Edited"},
    )
    assert partial_res.status_code == 200

    seen_edit = []
    orig_update = ProductService.update_product

    def _spy_update(pid, **kwargs):
        seen_edit.append((kwargs.get("price"), type(kwargs.get("price"))))
        return orig_update(pid, **kwargs)

    monkeypatch.setattr(ProductService, "update_product", staticmethod(_spy_update))

    edit_res = admin_client.post(
        f"/api/v1/admin/products/{prod_id}/edit",
        json={"price": "299.45"},
    )
    assert edit_res.status_code == 200
    assert seen_edit == [(Decimal("299.45"), Decimal)]

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, price FROM products WHERE product_id = %s", (prod_id,))
            row = cur.fetchone()
            assert row[0] == "Decimal Partial Edited"
            assert row[1] == Decimal("299.45")


def test_admin_dashboard_cohort_and_market_basket_states(admin_client):
    """Dashboard shows clean empty state when no data, and populates cohort + pairs from active orders."""
    from repositories.analytics_repository import clear_analytics_cache
    from services.order_service import OrderService

    clear_analytics_cache()
    empty_res = admin_client.get("/admin/dashboard")
    assert empty_res.status_code == 200
    empty_html = empty_res.get_data(as_text=True)
    assert "Cohort matrix recalculating in background" not in empty_html
    assert "Market basket affinity calculation loading" not in empty_html
    assert "No cohort retention data yet." in empty_html
    assert "No co-purchase pairs yet." in empty_html

    # Place one multi-item order (Processing status) -> both cohort_matrix and market_basket populate
    ok, msg, _ = OrderService.create_order(
        user_id=2,
        full_name="Basket Tester",
        phone_number="9876543210",
        address="10 MG Road, Bangalore",
        products=[
            {"product_id": 1, "quantity": 1},
            {"product_id": 2, "quantity": 1},
        ],
        total_amount=500.0,
        payment_method="COD",
        status="Processing",
    )
    assert ok, msg

    clear_analytics_cache()
    populated_res = admin_client.get("/admin/dashboard")
    assert populated_res.status_code == 200
    populated_html = populated_res.get_data(as_text=True)
    assert "No cohort retention data yet." not in populated_html
    assert "No co-purchase pairs yet." not in populated_html
    assert "100.0%" in populated_html
    assert "1 orders" in populated_html
