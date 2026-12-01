"""
Tests for analytics/generate_demo_data.py:
1. Determinism: two runs with the same seed produce identical aggregates.
2. Idempotency: running the generator twice against PostgreSQL does not duplicate rows.
3. Safe reset: --reset removes ONLY @demo.dailydrop.local rows, preserving real/admin accounts.
"""

from collections import Counter

from analytics.generate_demo_data import (
    DEFAULT_SEED,
    DEMO_EMAIL_DOMAIN,
    build_synthetic_dataset,
    generate_and_insert_demo_data,
    reset_demo_data,
)
from core.database import get_db_connection
from services.auth_service import AuthService


def _sample_products():
    return [
        {
            "product_id": idx,
            "name": f"Catalog Item {idx}",
            "price": 40.0 + (idx % 12) * 25.0,
            "category": ["Dairy & Breakfast", "Fruits & Vegetables", "Beverages", "Snacks", "Grocery"][idx % 5],
            "image_path": "/static/product-placeholder.svg",
        }
        for idx in range(1, 51)
    ]


def test_generator_is_deterministic_with_same_seed():
    """Two runs with the same seed must produce identical users, orders, GMV, and cohort counts."""
    products = _sample_products()

    users_a, orders_a = build_synthetic_dataset(products, seed=DEFAULT_SEED)
    users_b, orders_b = build_synthetic_dataset(products, seed=DEFAULT_SEED)

    assert len(users_a) == len(users_b) == 1500
    assert len(orders_a) == len(orders_b)
    assert 6000 <= len(orders_a) <= 9000

    gmv_a = round(sum(o["total_amount"] for o in orders_a if o["status"] == "Delivered"), 2)
    gmv_b = round(sum(o["total_amount"] for o in orders_b if o["status"] == "Delivered"), 2)
    assert gmv_a == gmv_b

    cohorts_a = Counter(u["created_at"].strftime("%Y-%m") for u in users_a)
    cohorts_b = Counter(u["created_at"].strftime("%Y-%m") for u in users_b)
    assert cohorts_a == cohorts_b
    assert sorted(cohorts_a.keys()) == ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]

    # Right-censoring: no order may occur after 2026-11
    assert all(o["order_date"].strftime("%Y-%m") <= "2026-11" for o in orders_a)

    # All generated emails use the removable demo marker domain
    assert all(u["email"].endswith(DEMO_EMAIL_DOMAIN) for u in users_a)


def test_generator_idempotent_and_reset_removes_only_marked_rows():
    """
    Running the generator twice must not duplicate rows, and reset_demo_data() must
    delete ONLY @demo.dailydrop.local rows while leaving real/admin accounts intact.
    """
    # Create a real customer account that must survive --reset
    ok, _, real_uid = AuthService.register_user("Real Customer", "real_keep_me@example.com", "KeepMe@1234")
    assert ok is True and real_uid is not None

    # 1. First run inserts synthetic dataset
    res1 = generate_and_insert_demo_data(seed=DEFAULT_SEED, reset=False)
    assert res1["skipped"] is False
    assert res1["users"] == 1500
    assert 6000 <= res1["orders"] <= 9000

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE email LIKE %s", (f"%{DEMO_EMAIL_DOMAIN}",))
            demo_users_after_first = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM orders")
            orders_after_first = cur.fetchone()[0]

    # 2. Second run must be idempotent (no duplicate rows)
    res2 = generate_and_insert_demo_data(seed=DEFAULT_SEED, reset=False)
    assert res2["skipped"] is True

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE email LIKE %s", (f"%{DEMO_EMAIL_DOMAIN}",))
            demo_users_after_second = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM orders")
            orders_after_second = cur.fetchone()[0]

    assert demo_users_after_second == demo_users_after_first == 1500
    assert orders_after_second == orders_after_first

    # 3. --reset deletes ONLY marked demo rows; real customer and admin remain untouched
    del_users, del_orders = reset_demo_data()
    assert del_users == 1500
    assert del_orders == res1["orders"]

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE email LIKE %s", (f"%{DEMO_EMAIL_DOMAIN}",))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT email FROM users WHERE id = %s", (real_uid,))
            assert cur.fetchone()[0] == "real_keep_me@example.com"
            cur.execute("SELECT email FROM users WHERE email = 'admin_dailydrop@gmail.com'")
            assert cur.fetchone() is not None
