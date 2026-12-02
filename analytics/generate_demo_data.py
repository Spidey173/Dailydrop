"""
Deterministic Synthetic Demo Data Generator for DailyDrop Analytics.

Generates reproducible, realistic quick-commerce cohorts, orders, and order items
in PostgreSQL for demonstrating the SQL analytics pipeline. NOT part of app startup
and NOT executed by default in docker compose up.

Usage:
    python analytics/generate_demo_data.py              # Seed synthetic data (idempotent)
    python analytics/generate_demo_data.py --seed 42    # Custom deterministic seed
    python analytics/generate_demo_data.py --reset      # Delete ONLY @demo.dailydrop.local rows
"""

import argparse
import calendar
import json
import os
import random
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from psycopg2.extras import RealDictCursor, execute_values

# Ensure project root is on sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.database import get_db_connection

DEFAULT_SEED = 20261202
DEMO_EMAIL_DOMAIN = "@demo.dailydrop.local"
DEMO_PASSWORD_HASH = "pbkdf2:sha256:1$demo_only_not_for_login$00000000000000000000000000000000"

# 6 uneven monthly signup cohorts: 2026-06 through 2026-11 (total = 1,500 users)
COHORT_SPECS: List[Tuple[int, int, int]] = [
    (2026, 6, 180),
    (2026, 7, 225),
    (2026, 8, 260),
    (2026, 9, 295),
    (2026, 10, 340),
    (2026, 11, 200),
]

LAST_OBSERVED_MONTH = (2026, 11)

# Base monthly retention probabilities by month offset (M1..M5)
RETENTION_BY_OFFSET: Dict[int, float] = {
    1: 0.36,
    2: 0.26,
    3: 0.19,
    4: 0.15,
    5: 0.12,
}

# Operating hours 07:00..22:00 with realistic morning rush, lunch floor (>=100 orders/hr), and evening peak
HOUR_WEIGHTS: List[Tuple[int, float]] = [
    (7, 5.5),
    (8, 7.5),
    (9, 8.5),
    (10, 7.0),
    (11, 4.2),
    (12, 4.6),
    (13, 4.5),
    (14, 4.0),
    (15, 4.1),
    (16, 4.6),
    (17, 6.8),
    (18, 9.0),
    (19, 10.2),
    (20, 9.5),
    (21, 6.5),
    (22, 3.5),
]

CITIES: List[Tuple[str, float, float]] = [
    ("Bangalore", 0.34, 7.1),
    ("Delhi NCR", 0.24, 7.4),
    ("Mumbai", 0.19, 7.6),
    ("Hyderabad", 0.13, 7.5),
    ("Pune", 0.10, 7.3),
]

FIRST_NAMES = [
    "Aarav",
    "Ananya",
    "Arjun",
    "Diya",
    "Ishaan",
    "Kavita",
    "Meera",
    "Neha",
    "Pooja",
    "Prisha",
    "Rahul",
    "Rajesh",
    "Ritu",
    "Rohan",
    "Shweta",
    "Sneha",
    "Sunita",
    "Suresh",
    "Vihaan",
    "Vikram",
]
LAST_NAMES = [
    "Agarwal",
    "Banerjee",
    "Bhat",
    "Chopra",
    "Deshmukh",
    "Iyer",
    "Joshi",
    "Kulkarni",
    "Mehta",
    "Menon",
    "Nair",
    "Patel",
    "Pillai",
    "Rao",
    "Reddy",
    "Sharma",
    "Singh",
    "Verma",
]


def _months_between(start_ym: Tuple[int, int], end_ym: Tuple[int, int]) -> int:
    return (end_ym[0] - start_ym[0]) * 12 + (end_ym[1] - start_ym[1])


def _add_months(ym: Tuple[int, int], offset: int) -> Tuple[int, int]:
    total = ym[0] * 12 + (ym[1] - 1) + offset
    return total // 12, (total % 12) + 1


def _pick_day_with_weekend_peak(rng: random.Random, year: int, month: int, min_day: int = 1) -> int:
    days_in_month = calendar.monthrange(year, month)[1]
    days = list(range(min_day, days_in_month + 1))
    weights = [1.35 if datetime(year, month, d).weekday() >= 5 else 1.0 for d in days]
    return rng.choices(days, weights=weights, k=1)[0]


def _build_affinity_bundles(products: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Create realistic co-purchase product bundles from the catalog so market-basket pairs are meaningful."""
    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    for p in products:
        by_cat.setdefault(p["category"], []).append(p)
    for cat in by_cat:
        by_cat[cat].sort(key=lambda x: int(x["product_id"]))

    bundles: List[List[Dict[str, Any]]] = []
    # Build 10 deterministic 2-item affinity pairs across top categories
    cat_order = sorted(by_cat.keys(), key=lambda c: (-len(by_cat[c]), c))
    for cat in cat_order[:5]:
        items = by_cat[cat]
        if len(items) >= 4:
            bundles.append([items[0], items[1]])
            bundles.append([items[2], items[3]])
    # Cross-category breakfast/pantry pairs
    if len(cat_order) >= 2 and by_cat[cat_order[0]] and by_cat[cat_order[1]]:
        bundles.append([by_cat[cat_order[0]][0], by_cat[cat_order[1]][0]])
    if len(cat_order) >= 3 and by_cat[cat_order[1]] and by_cat[cat_order[2]]:
        bundles.append([by_cat[cat_order[1]][1 % len(by_cat[cat_order[1]])], by_cat[cat_order[2]][0]])
    return bundles


def _weighted_sample_without_replacement(
    rng: random.Random,
    items: List[Dict[str, Any]],
    k: int,
    weight_key: str = "loyalty_mult",
) -> List[Dict[str, Any]]:
    """Deterministically sample k items without replacement weighted by item[weight_key]."""
    if k <= 0:
        return []
    if k >= len(items):
        return list(items)
    # Efraimidis-Spirakis weighted reservoir key: u^(1/w), keeping the top k largest keys
    scored = sorted(
        ((rng.random() ** (1.0 / max(1e-6, float(item[weight_key]))), idx, item) for idx, item in enumerate(items)),
        key=lambda t: (-t[0], t[1]),
    )
    selected_indices = {idx for _, idx, _ in scored[:k]}
    return [item for idx, item in enumerate(items) if idx in selected_indices]


def build_synthetic_dataset(
    products: List[Dict[str, Any]],
    seed: int = DEFAULT_SEED,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Deterministically generate synthetic demo users and orders (with embedded line items)
    for the 2026-06 through 2026-11 cohort window. Pure function — safe for unit tests.
    """
    if not products:
        raise ValueError("Cannot generate demo data: products catalog is empty.")

    rng = random.Random(seed)
    sorted_products = sorted(products, key=lambda p: int(p["product_id"]))
    bundles = _build_affinity_bundles(sorted_products)

    # Weight products so top 20% SKUs generate ~75-80% of GMV (realistic Pareto distribution)
    n_prods = len(sorted_products)
    prod_weights = [
        6.0 if i < max(1, n_prods // 5) else (2.0 if i < max(2, n_prods // 2) else 0.5) for i in range(n_prods)
    ]

    hours = [h for h, _ in HOUR_WEIGHTS]
    h_weights = [w for _, w in HOUR_WEIGHTS]
    city_names = [c[0] for c in CITIES]
    city_weights = [c[1] for c in CITIES]
    city_sla = {c[0]: c[2] for c in CITIES}

    users: List[Dict[str, Any]] = []
    orders: List[Dict[str, Any]] = []

    user_idx = 0
    for cohort_year, cohort_month, cohort_size in COHORT_SPECS:
        max_offset = _months_between((cohort_year, cohort_month), LAST_OBSERVED_MONTH)
        cohort_profiles: List[Dict[str, Any]] = []

        for _ in range(cohort_size):
            user_idx += 1
            full_name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
            email = f"demo_u{user_idx:04d}{DEMO_EMAIL_DOMAIN}"
            phone = f"+91 9{rng.randint(100000000, 999999999)}"
            city = rng.choices(city_names, weights=city_weights, k=1)[0]
            address = f"Flat {rng.randint(101, 1409)}, Block {rng.choice('ABCD')}, {city}"

            signup_day = _pick_day_with_weekend_peak(rng, cohort_year, cohort_month)
            signup_hour = rng.choices(hours, weights=h_weights, k=1)[0]
            signup_dt = datetime(
                cohort_year, cohort_month, signup_day, signup_hour, rng.randint(0, 59), rng.randint(0, 59)
            )

            # Latent loyalty tier: most users are occasional (1-2 orders), minority are repeat/VIP
            tier_roll = rng.random()
            if tier_roll < 0.52:
                loyalty_mult = 0.55
            elif tier_roll < 0.85:
                loyalty_mult = 1.25
            else:
                loyalty_mult = 2.10

            users.append(
                {
                    "user_key": email,
                    "name": full_name,
                    "email": email,
                    "password": DEMO_PASSWORD_HASH,
                    "role": "customer",
                    "created_at": signup_dt,
                }
            )
            cohort_profiles.append(
                {
                    "user_key": email,
                    "full_name": full_name,
                    "phone_number": phone,
                    "address": address,
                    "city": city,
                    "signup_day": signup_day,
                    "signup_dt": signup_dt,
                    "loyalty_mult": loyalty_mult,
                }
            )

        # Survival-based cohort retention across M0..max_offset (strictly monotonic decay, right-censored)
        active_users = list(cohort_profiles)
        prev_rate = 1.0

        for offset in range(0, max_offset + 1):
            ord_year, ord_month = _add_months((cohort_year, cohort_month), offset)
            if offset > 0:
                base_ret = RETENTION_BY_OFFSET.get(offset, 0.10)
                noisy_rate = base_ret + rng.uniform(-0.015, 0.015)
                target_rate = max(0.0, min(prev_rate - 0.015, noisy_rate))
                target_count = min(len(active_users), max(0, round(cohort_size * target_rate)))
                prev_rate = target_count / cohort_size
                active_users = _weighted_sample_without_replacement(rng, active_users, target_count)

            for uprof in active_users:
                loyalty_mult = uprof["loyalty_mult"]
                if offset == 0:
                    if loyalty_mult < 1.0:
                        n_orders = rng.choices([1, 2], weights=[0.55, 0.45], k=1)[0]
                    elif loyalty_mult < 1.8:
                        n_orders = rng.choices([2, 3, 4], weights=[0.45, 0.35, 0.20], k=1)[0]
                    else:
                        n_orders = rng.choices([3, 4, 5], weights=[0.35, 0.40, 0.25], k=1)[0]
                else:
                    if loyalty_mult < 1.0:
                        n_orders = rng.choices([1, 2], weights=[0.60, 0.40], k=1)[0]
                    elif loyalty_mult < 1.8:
                        n_orders = rng.choices([2, 3, 4], weights=[0.40, 0.40, 0.20], k=1)[0]
                    else:
                        n_orders = rng.choices([3, 4, 5], weights=[0.30, 0.40, 0.30], k=1)[0]

                for ord_i in range(n_orders):
                    if offset == 0 and ord_i == 0:
                        order_dt = uprof["signup_dt"]
                    else:
                        min_day = uprof["signup_day"] if offset == 0 else 1
                        d = _pick_day_with_weekend_peak(rng, ord_year, ord_month, min_day=min_day)
                        h = rng.choices(hours, weights=h_weights, k=1)[0]
                        order_dt = datetime(ord_year, ord_month, d, h, rng.randint(0, 59), rng.randint(0, 59))

                    # Build basket (2-4 items; 42% include a realistic co-purchase bundle)
                    basket_prods: List[Dict[str, Any]] = []
                    seen_pids = set()
                    if bundles and rng.random() < 0.42:
                        bundle = rng.choice(bundles)
                        for bp in bundle:
                            if bp["product_id"] not in seen_pids:
                                basket_prods.append(bp)
                                seen_pids.add(bp["product_id"])

                    target_size = rng.choices([1, 2, 3, 4], weights=[0.18, 0.37, 0.30, 0.15], k=1)[0]
                    while len(basket_prods) < target_size:
                        cand = rng.choices(sorted_products, weights=prod_weights, k=1)[0]
                        if cand["product_id"] not in seen_pids:
                            basket_prods.append(cand)
                            seen_pids.add(cand["product_id"])

                    items_payload = []
                    subtotal = 0.0
                    for p in basket_prods:
                        qty = rng.choices([1, 2, 3], weights=[0.74, 0.21, 0.05], k=1)[0]
                        unit_price = round(float(p["price"]), 2)
                        line_sub = round(unit_price * qty, 2)
                        subtotal += line_sub
                        items_payload.append(
                            {
                                "product_id": int(p["product_id"]),
                                "name": p["name"],
                                "price": unit_price,
                                "quantity": qty,
                                "image_path": p.get("image_path") or "/static/product-placeholder.svg",
                                "subtotal": line_sub,
                            }
                        )

                    delivery_fee = 0.0 if subtotal >= 500.0 else 30.0
                    total_amount = round(subtotal + delivery_fee, 2)

                    # Keep first order in every active month Delivered so monotonic cohort counts never dip from cancellations
                    is_cancelled = (ord_i > 0) and rng.random() < 0.085
                    status = "Cancelled" if is_cancelled else "Delivered"

                    is_razorpay = rng.random() < 0.68
                    payment_method = "Razorpay" if is_razorpay else "COD"
                    payment_id = f"pay_demo_{seed}_{len(orders) + 1:06d}" if is_razorpay else None

                    # Delivery duration (97-98% under 10 min SLA; slightly slower in evening peak)
                    base_dur = city_sla[uprof["city"]] + (0.45 if 18 <= order_dt.hour <= 21 else 0.0)
                    duration = round(max(3.5, rng.gauss(base_dur, 1.15)), 1)

                    orders.append(
                        {
                            "user_key": uprof["user_key"],
                            "full_name": uprof["full_name"],
                            "phone_number": uprof["phone_number"],
                            "address": uprof["address"],
                            "city": uprof["city"],
                            "delivery_duration_minutes": duration,
                            "products_ordered": json.dumps(items_payload),
                            "total_amount": total_amount,
                            "status": status,
                            "payment_method": payment_method,
                            "payment_id": payment_id,
                            "order_date": order_dt,
                            "items": items_payload,
                        }
                    )

    return users, orders


def reset_demo_data() -> Tuple[int, int]:
    """
    Delete ONLY marked synthetic demo rows (@demo.dailydrop.local, non-admin).
    Never touches real customer or admin accounts.

    Returns:
        Tuple of (deleted_users, deleted_orders).
    """
    pattern = f"%{DEMO_EMAIL_DOMAIN}"
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id FROM users
                WHERE email LIKE %s AND role != 'admin'
                """,
                (pattern,),
            )
            demo_user_ids = [r[0] for r in cur.fetchall()]
            if not demo_user_ids:
                return 0, 0

            cur.execute(
                "DELETE FROM order_items WHERE order_id IN (SELECT order_id FROM orders WHERE user_id = ANY(%s))",
                (demo_user_ids,),
            )
            cur.execute("DELETE FROM orders WHERE user_id = ANY(%s)", (demo_user_ids,))
            deleted_orders = cur.rowcount
            cur.execute("DELETE FROM users WHERE id = ANY(%s)", (demo_user_ids,))
            deleted_users = cur.rowcount
            return deleted_users, deleted_orders


def generate_and_insert_demo_data(seed: int = DEFAULT_SEED, reset: bool = False) -> Dict[str, Any]:
    """
    Insert deterministic synthetic demo dataset into PostgreSQL.
    Idempotent: if @demo.dailydrop.local users already exist and reset=False, skips without duplicating.
    """
    if reset:
        del_u, del_o = reset_demo_data()
        print(f"🧹 Reset complete: removed {del_u:,} demo users and {del_o:,} demo orders ({DEMO_EMAIL_DOMAIN}).")

    pattern = f"%{DEMO_EMAIL_DOMAIN}"
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE email LIKE %s", (pattern,))
            existing_row = cur.fetchone()
            existing_count = int(existing_row["cnt"]) if existing_row else 0
            if existing_count > 0:
                print(
                    f"ℹ️  Demo dataset already present ({existing_count:,} {DEMO_EMAIL_DOMAIN} users). "
                    "Skipping insert to preserve idempotency (pass --reset to remove)."
                )
                return {"skipped": True, "users": 0, "orders": 0, "order_items": 0}

            cur.execute("SELECT product_id, name, price, category, image_path FROM products ORDER BY product_id ASC")
            products = [dict(r) for r in cur.fetchall()]
            if not products:
                raise RuntimeError("Products table is empty. Run `python seed.py` first.")

            users, orders = build_synthetic_dataset(products, seed=seed)

            # 1. Bulk insert demo users
            user_rows = [
                (u["name"], u["email"], u["password"], u["role"], u["created_at"], u["created_at"]) for u in users
            ]
            inserted_users = execute_values(
                cur,
                """
                INSERT INTO users (name, email, password, role, created_at, updated_at)
                VALUES %s
                RETURNING id, email
                """,
                user_rows,
                fetch=True,
            )
            email_to_id = {r["email"]: int(r["id"]) for r in inserted_users}

            # 2. Bulk insert orders
            order_rows = [
                (
                    email_to_id[o["user_key"]],
                    o["full_name"],
                    o["phone_number"],
                    o["address"],
                    o["city"],
                    o["delivery_duration_minutes"],
                    o["products_ordered"],
                    o["total_amount"],
                    o["status"],
                    o["payment_method"],
                    o["payment_id"],
                    o["order_date"],
                )
                for o in orders
            ]
            inserted_orders = execute_values(
                cur,
                """
                INSERT INTO orders (
                    user_id, full_name, phone_number, address, city,
                    delivery_duration_minutes, products_ordered, total_amount,
                    status, payment_method, payment_id, order_date
                )
                VALUES %s
                RETURNING order_id
                """,
                order_rows,
                fetch=True,
            )

            # 3. Bulk insert normalized order_items
            item_rows = []
            for ord_rec, ord_obj in zip(inserted_orders, orders):
                oid = int(ord_rec["order_id"])
                for it in ord_obj["items"]:
                    item_rows.append(
                        (
                            oid,
                            it["product_id"],
                            it["name"],
                            it["price"],
                            it["quantity"],
                            it["image_path"],
                            it["subtotal"],
                        )
                    )

            execute_values(
                cur,
                """
                INSERT INTO order_items (order_id, product_id, product_name, price, quantity, image_path, subtotal)
                VALUES %s
                """,
                item_rows,
            )

    summary = {
        "skipped": False,
        "seed": seed,
        "users": len(users),
        "orders": len(orders),
        "order_items": len(item_rows),
    }
    print(
        f"✅ Inserted synthetic demo dataset (seed={seed}): "
        f"{summary['users']:,} users, {summary['orders']:,} orders, {summary['order_items']:,} order_items."
    )
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic synthetic demo data generator for DailyDrop analytics.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"Random seed (default: {DEFAULT_SEED})")
    parser.add_argument(
        "--reset",
        action="store_true",
        help=f"Delete ONLY marked {DEMO_EMAIL_DOMAIN} demo rows and exit (never touches real/admin accounts).",
    )
    args = parser.parse_args(argv)

    if args.reset:
        del_u, del_o = reset_demo_data()
        print(f"🧹 Deleted {del_u:,} demo users and {del_o:,} demo orders ({DEMO_EMAIL_DOMAIN}).")
        return 0

    generate_and_insert_demo_data(seed=args.seed, reset=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
