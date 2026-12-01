"""
Unit and integration tests for Cart & Orders Blueprint & OrderService.
"""

import pytest
from app import create_app
from services.auth_service import AuthService
from services.order_service import OrderService
from core.database import get_db_connection
from repositories.user_repository import clear_user_cache


import uuid


@pytest.fixture
def test_user():
    email = f"cart_test_{uuid.uuid4().hex[:8]}@example.com"
    success, msg, user_id = AuthService.register_user("Cart Tester", email, "Password@1234")
    assert success is True and user_id is not None, f"Failed to setup test user: {msg}"
    yield user_id

    # Cleanup
    if user_id:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM orders WHERE user_id = %s", (user_id,))
                cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        clear_user_cache(email, user_id)


@pytest.fixture
def client(test_user):
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = test_user
            sess["name"] = "Cart Tester"
            sess["email"] = "cart_test_user@example.com"
            sess["user_role"] = "customer"
        yield client


def test_cart_and_payment_views(client):
    res_cart = client.get("/cart")
    assert res_cart.status_code == 200

    res_payment = client.get("/payment")
    assert res_payment.status_code == 200


def test_order_creation_and_history(client, test_user):
    items = [
        {"product_id": 242, "name": "Organic Tomatoes", "price": 3.99, "quantity": 2},
        {"product_id": 243, "name": "Whole Milk", "price": 4.50, "quantity": 1},
    ]

    # 1. Place order via OrderService
    success, msg, order_id = OrderService.create_order(
        user_id=test_user,
        full_name="Cart Tester",
        phone_number="9876543210",
        address="789 Market Ave",
        products=items,
        total_amount=12.48,
    )
    assert success is True
    assert order_id is not None

    # 2. Retrieve customer orders
    orders = OrderService.get_user_orders(test_user)
    assert len(orders) >= 1
    placed_order = next((o for o in orders if o["order_id"] == order_id), None)
    assert placed_order is not None
    assert len(placed_order["products"]) == 2

    # 3. View orders page via HTTP
    res = client.get("/orders")
    assert res.status_code == 200


def test_place_order_endpoint(client):
    order_payload = {
        "full_name": "Cart Tester",
        "phone_number": "1234567890",
        "address": "456 Test Blvd",
        "products": [{"product_id": 244, "name": "Apple", "price": 1.50, "quantity": 3}],
        "total_amount": 4.50,
    }
    res = client.post("/place_order", json=order_payload)
    assert res.status_code == 200
    res_json = res.get_json()
    assert res_json["success"] is True


def test_normalized_order_items(test_user):
    """Verify orders persist normalized relational rows into order_items table."""
    from repositories.order_repository import get_order_items

    items = [
        {
            "product_id": 229,
            "name": "Farm Fresh Red Hybrid Tomatoes (1 kg)",
            "price": 35.0,
            "quantity": 2,
            "image": "/static/fruits-vegetables/tomato.jpg",
        },
        {
            "product_id": 161,
            "name": "Amul Taaza Homogenised Toned Milk (1 L)",
            "price": 54.0,
            "quantity": 1,
            "image": "/static/dairy-breakfast/milk.jpg",
        },
    ]
    success, msg, order_id = OrderService.create_order(
        user_id=test_user,
        full_name="Relational Tester",
        phone_number="9876543210",
        address="123 Relational Way",
        products=items,
        total_amount=31.00,
    )
    assert success is True
    assert order_id is not None

    # Verify rows in normalized order_items table
    order_items = get_order_items(order_id)
    assert len(order_items) == 2
    assert order_items[0]["name"] == "Farm Fresh Red Hybrid Tomatoes (1 kg)"
    assert order_items[0]["quantity"] == 2
    assert order_items[0]["price"] == 35.00
    assert order_items[0]["subtotal"] == 70.00
    assert order_items[1]["name"] == "Amul Taaza Homogenised Toned Milk (1 L)"
    assert order_items[1]["quantity"] == 1
    assert order_items[1]["price"] == 72.00
    assert order_items[1]["subtotal"] == 72.00

    # Verify OrderService.get_user_orders() loads directly from normalized order_items
    user_orders = OrderService.get_user_orders(test_user)
    matching = next(o for o in user_orders if o["order_id"] == order_id)
    assert len(matching["products"]) == 2
    assert matching["products"][0]["name"] == "Farm Fresh Red Hybrid Tomatoes (1 kg)"


def test_atomic_inventory_decrement_and_race_prevention(test_user):
    """Verify UPDATE products SET stock = stock - %s WHERE stock >= %s atomically decrements and prevents overselling."""
    from repositories.product_repository import add_product, get_product_by_id, delete_product

    # Create a product with initial stock of 10
    product_id = add_product(name="Limited Edition Olive Oil", price=20.00, category="Grocery", stock=10)
    assert product_id is not None

    try:
        # 1. Purchase 3 units -> stock becomes 7
        order_items = [{"product_id": product_id, "name": "Limited Edition Olive Oil", "price": 20.00, "quantity": 3}]
        success, msg, order_id = OrderService.create_order(
            user_id=test_user,
            full_name="Stock Tester",
            phone_number="9876543210",
            address="100 Inventory Lane",
            products=order_items,
            total_amount=60.00,
        )
        assert success is True
        prod = get_product_by_id(product_id)
        assert prod["stock"] == 7

        # 2. Attempt to purchase 8 units (exceeds remaining stock 7) -> Rejected atomically
        greedy_items = [{"product_id": product_id, "name": "Limited Edition Olive Oil", "price": 20.00, "quantity": 8}]
        fail_success, fail_msg, fail_oid = OrderService.create_order(
            user_id=test_user,
            full_name="Greedy Buyer",
            phone_number="9876543210",
            address="100 Inventory Lane",
            products=greedy_items,
            total_amount=160.00,
        )
        assert fail_success is False
        assert "Insufficient stock" in fail_msg
        assert fail_oid is None

        # Verify stock was preserved at 7 (transaction rolled back)
        prod_after = get_product_by_id(product_id)
        assert prod_after["stock"] == 7

        # 3. Duplicate items in cart aggregation: 4 + 4 = 8 units (exceeds 7) -> Rejected atomically
        dup_items = [
            {"product_id": product_id, "name": "Limited Edition Olive Oil", "price": 20.00, "quantity": 4},
            {"product_id": product_id, "name": "Limited Edition Olive Oil", "price": 20.00, "quantity": 4},
        ]
        dup_success, dup_msg, _ = OrderService.create_order(
            user_id=test_user,
            full_name="Duplicate Buyer",
            phone_number="9876543210",
            address="100 Inventory Lane",
            products=dup_items,
            total_amount=160.00,
        )
        assert dup_success is False
        assert "Insufficient stock" in dup_msg
        assert get_product_by_id(product_id)["stock"] == 7

    finally:
        delete_product(product_id)


def test_ten_minute_delivery_tracking_progression(client, test_user):
    """Verify that orders advance through all 4 stages within 10 minutes and transition to Delivered after 10m."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)

    # 1. Stage 1: Order Placed (< 2 minutes old)
    t1 = OrderService.get_delivery_tracking(now - timedelta(minutes=1), "Processing")
    assert t1["current_step"] == 1
    assert t1["is_delivered"] is False
    assert t1["badge_text"] == "Order Confirmed"
    assert "Arriving in" in t1["eta_text"] or "Fast Delivery" in t1["eta_text"]

    # 2. Stage 2: Packing (2 to 5 minutes old)
    t2 = OrderService.get_delivery_tracking(now - timedelta(minutes=3), "Processing")
    assert t2["current_step"] == 2
    assert t2["is_delivered"] is False
    assert t2["badge_text"] == "Packing Order"
    assert "pack" in t2["status_message"].lower()

    # 3. Stage 3: Out for Delivery (5 to 10 minutes old)
    t3 = OrderService.get_delivery_tracking(now - timedelta(minutes=7), "Processing")
    assert t3["current_step"] == 3
    assert t3["is_delivered"] is False
    assert t3["badge_text"] == "Out for Delivery"
    assert "Rider" in t3["status_message"]

    # 4. Stage 4: Delivered (>= 10 minutes old)
    t4 = OrderService.get_delivery_tracking(now - timedelta(minutes=11), "Processing")
    assert t4["current_step"] == 4
    assert t4["is_delivered"] is True
    assert t4["badge_text"] == "Delivered"
    assert t4["progress_percent"] == 100
    assert "doorstep" in t4["status_message"]

    # 5. Verify /orders renders the 4-step tracker
    res = client.get("/orders")
    assert res.status_code == 200
    assert b"progress-track-wrapper" in res.data
    assert b"Order Placed" in res.data
    assert b"Packing" in res.data
    assert b"On the Way" in res.data
    assert b"Delivered" in res.data


def test_varied_order_timings_strictly_under_ten_minutes():
    """Verify that different order IDs produce different step timings and delivered timings strictly under 10 minutes."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)

    # Test orders with IDs 1 to 6
    trackings = [OrderService.get_delivery_tracking(now, "Processing", order_id=oid) for oid in range(1, 7)]

    # 1. Every single order has target delivery minutes strictly under 10 minutes
    for t in trackings:
        assert t["target_minutes"] < 10, f"Delivery time {t['target_minutes']} is not under 10 mins!"
        assert t["target_seconds"] < 600
        assert "Delivered in" in t["delivery_duration_text"]
        assert int(t["target_seconds"] / 60) < 10

    # 2. Timing variations across orders (not all identical)
    pack_times = {t["step2_time"] for t in trackings}
    transit_times = {t["step3_time"] for t in trackings}
    delivered_times = {t["step4_time"] for t in trackings}

    assert len(pack_times) > 1, f"Packing times {pack_times} must vary across orders"
    assert len(transit_times) > 1, f"Transit times {transit_times} must vary across orders"
    assert len(delivered_times) > 1, f"Delivered times {delivered_times} must vary across orders"
