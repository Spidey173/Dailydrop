"""
Tests for limit/offset pagination on admin_orders and admin_inquiries (Task 7).
"""

import pytest

from app import create_app
from services.contact_service import ContactService
from services.order_service import OrderService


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


def _seed_orders(count: int):
    for i in range(count):
        ok, msg, _ = OrderService.create_order(
            user_id=2,
            full_name=f"Order Customer {i}",
            phone_number="9876543210",
            address=f"{i} MG Road, Bangalore",
            products=[{"product_id": 1, "name": "Product", "price": 50.0, "quantity": 1}],
            total_amount=80.0,
            payment_method="COD",
        )
        assert ok, msg


def _seed_inquiries(count: int):
    for i in range(count):
        ok, msg, _ = ContactService.submit_message(
            user_id=2,
            name=f"Inquiry User {i}",
            email=f"inq{i}@example.com",
            phone="9876543210",
            subject=f"Subject {i}",
            message=f"Hello, inquiry message number {i}",
        )
        assert ok, msg


def test_admin_orders_pagination_json_and_html(admin_client):
    _seed_orders(5)

    # Backward compatibility: no params -> HTML 200 with pager info
    html_res = admin_client.get("/admin/orders")
    assert html_res.status_code == 200
    assert "of 5 orders" in html_res.get_data(as_text=True)

    # Page 1 JSON
    page1 = admin_client.get("/admin/orders?limit=2&offset=0&format=json")
    assert page1.status_code == 200
    d1 = page1.get_json()
    assert d1["success"] is True
    assert d1["total"] == 5
    assert d1["limit"] == 2
    assert d1["offset"] == 0
    assert len(d1["orders"]) == 2
    assert d1["has_prev"] is False
    assert d1["prev_offset"] is None
    assert d1["has_next"] is True
    assert d1["next_offset"] == 2

    # Page 2 JSON (via Accept: application/json)
    page2 = admin_client.get("/admin/orders?limit=2&offset=2", headers={"Accept": "application/json"})
    assert page2.status_code == 200
    d2 = page2.get_json()
    assert len(d2["orders"]) == 2
    assert d2["has_prev"] is True
    assert d2["prev_offset"] == 0
    assert d2["has_next"] is True
    assert d2["next_offset"] == 4

    # Page 3 JSON (final partial page)
    page3 = admin_client.get("/admin/orders?limit=2&offset=4&format=json")
    assert page3.status_code == 200
    d3 = page3.get_json()
    assert len(d3["orders"]) == 1
    assert d3["has_prev"] is True
    assert d3["prev_offset"] == 2
    assert d3["has_next"] is False
    assert d3["next_offset"] is None

    # HTML with Next/Previous links
    html_mid = admin_client.get("/admin/orders?limit=2&offset=2")
    assert html_mid.status_code == 200
    body = html_mid.get_data(as_text=True)
    assert "Previous" in body
    assert "Next" in body


def test_admin_inquiries_pagination_json_and_html(admin_client):
    _seed_inquiries(5)

    # Backward compatibility: no params -> HTML 200
    html_res = admin_client.get("/admin/inquiries")
    assert html_res.status_code == 200
    assert "of 5 inquiries" in html_res.get_data(as_text=True)

    # Paginated JSON
    page1 = admin_client.get("/admin/inquiries?limit=2&offset=0&format=json")
    assert page1.status_code == 200
    d1 = page1.get_json()
    assert d1["success"] is True
    assert d1["total"] == 5
    assert d1["limit"] == 2
    assert d1["offset"] == 0
    assert len(d1["inquiries"]) == 2
    assert d1["has_prev"] is False
    assert d1["has_next"] is True
    assert d1["next_offset"] == 2

    # Final page
    page3 = admin_client.get("/admin/inquiries?limit=2&offset=4&format=json")
    assert page3.status_code == 200
    d3 = page3.get_json()
    assert len(d3["inquiries"]) == 1
    assert d3["has_prev"] is True
    assert d3["prev_offset"] == 2
    assert d3["has_next"] is False
    assert d3["next_offset"] is None


@pytest.mark.parametrize("endpoint", ["/admin/orders", "/admin/inquiries"])
@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=-5",
        "limit=201",
        "limit=abc",
        "offset=-1",
        "offset=xyz",
    ],
)
def test_admin_pagination_rejects_invalid_params(admin_client, endpoint, query):
    res = admin_client.get(f"{endpoint}?{query}")
    assert res.status_code == 400
    data = res.get_json()
    assert data["success"] is False
    assert "error" in data
