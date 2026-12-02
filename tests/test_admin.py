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

