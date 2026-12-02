"""
Shared analytics utilities for date windows, category totals, hourly buckets, and RFM fallback.
"""

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, List, Tuple

DEFAULT_CATEGORIES: Tuple[str, ...] = (
    "Grocery",
    "Vegetables",
    "Dairy & Breakfast",
    "Snacks",
    "Beverages",
    "Frozen Foods",
    "Household",
    "Home & Kitchen",
    "Personal Care",
    "Baby Care",
)


def build_date_window(days: int) -> Tuple[datetime, datetime, List[str]]:
    """Generate inclusive start/end datetimes and YYYY-MM-DD labels for the trailing `days` window."""
    end_date = datetime.now()
    start_date = end_date - timedelta(days=days - 1)
    date_list: List[str] = []
    current_date = start_date
    while current_date <= end_date:
        date_list.append(current_date.strftime("%Y-%m-%d"))
        current_date += timedelta(days=1)
    return start_date, end_date, date_list


def default_category_totals() -> Dict[str, float]:
    """Return zero-initialized revenue buckets for standard catalog categories."""
    return {cat: 0.0 for cat in DEFAULT_CATEGORIES}


def default_hourly_counts() -> Dict[str, int]:
    """Return zero-initialized 24-hour bucket counts ('00:00' - '23:00')."""
    return {f"{h:02d}:00": 0 for h in range(24)}


def accumulate_category_revenue(
    category_totals: Dict[str, float],
    raw_products: Any,
    prod_cat_map: Dict[str, str],
) -> None:
    """Parse an order's serialized line items and add item revenue into category_totals in place."""
    try:
        items = json.loads(raw_products) if isinstance(raw_products, str) else raw_products
        if not isinstance(items, list):
            return
        for item in items:
            name = (item.get("name") or "").lower()
            price = float(item.get("price", 0))
            qty = int(item.get("quantity", 1))
            cat = prod_cat_map.get(name, "Grocery")
            category_totals[cat] = round(category_totals.get(cat, 0.0) + (price * qty), 2)
    except Exception:
        return


def build_rfm_customer_fallback(orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Compute customer RFM segments in Python over existing orders, returning [] if insufficient data."""
    if len(orders) < 3:
        return []

    users_map: Dict[int, Dict[str, Any]] = {}
    now = datetime.now(timezone.utc)
    for o in orders:
        uid = o.get("user_id")
        if not uid:
            continue
        if uid not in users_map:
            users_map[uid] = {
                "user_id": uid,
                "name": str(o.get("full_name") or "Customer"),
                "email": str(o.get("user_email") or ""),
                "phone": str(o.get("phone_number") or ""),
                "city": str(o.get("city") or "Bangalore"),
                "total_orders": 0,
                "total_spend": 0.0,
                "last_order_date": None,
            }
        u = users_map[uid]
        u["total_orders"] += 1
        u["total_spend"] += float(o.get("total_amount") or 0.0)
        odate = o.get("order_date")
        if isinstance(odate, str):
            try:
                dt = datetime.fromisoformat(odate[:19])
            except Exception:
                dt = now
        elif isinstance(odate, datetime):
            dt = odate
        else:
            dt = now
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if u["last_order_date"] is None or dt > u["last_order_date"]:
            u["last_order_date"] = dt

    if not users_map:
        return []

    cust_list = list(users_map.values())
    for c in cust_list:
        c["total_spend"] = round(c["total_spend"], 2)
        c["avg_order_value"] = round(c["total_spend"] / c["total_orders"], 2) if c["total_orders"] > 0 else 0.0
        rec = (now - c["last_order_date"]).days if c["last_order_date"] else 99
        c["recency_days"] = max(0, rec)
        c["last_order_str"] = c["last_order_date"].strftime("%Y-%m-%d %H:%M") if c["last_order_date"] else "N/A"
        if c["recency_days"] >= 15:
            c["segment"] = "At Risk (High Value Churn)"
        elif c["total_spend"] >= 5000:
            c["segment"] = "Champions (VIP)"
        elif c["total_orders"] >= 5:
            c["segment"] = "Loyal Regulars"
        else:
            c["segment"] = "Recent / Promising"

    cust_list.sort(key=lambda x: x["total_spend"], reverse=True)
    return cust_list
