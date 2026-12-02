"""
Inventory and product affinity analytics queries: ABC Pareto stratification and market basket pairs.
"""

from typing import Any, Dict, List


def fetch_abc_summary(cursor: Any) -> List[Dict[str, Any]]:
    """Fetch Pareto 80/20 ABC inventory GMV stratification across delivered orders."""
    try:
        cursor.execute("""
            WITH product_sales AS (
                SELECT
                    oi.product_id,
                    SUM(oi.subtotal) AS total_revenue
                FROM order_items oi
                JOIN orders o ON oi.order_id = o.order_id
                WHERE o.status = 'Delivered'
                GROUP BY oi.product_id
            ),
            ranked AS (
                SELECT
                    product_id,
                    total_revenue,
                    SUM(total_revenue) OVER () as overall,
                    SUM(total_revenue) OVER (ORDER BY total_revenue DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as cum
                FROM product_sales
            )
            SELECT
                CASE
                    WHEN (cum * 100.0) / overall <= 80.0 THEN 'Class A (80% GMV)'
                    WHEN (cum * 100.0) / overall <= 95.0 THEN 'Class B (15% GMV)'
                    ELSE 'Class C (5% GMV)'
                END as abc_class,
                COUNT(*) as count,
                ROUND(SUM(total_revenue), 2) as revenue
            FROM ranked
            GROUP BY 1;
        """)
        return [dict(r) for r in cursor.fetchall()]
    except Exception:
        return []


def fetch_market_basket(cursor: Any) -> List[Dict[str, Any]]:
    """Fetch top frequently bought together product pairs across active non-cancelled checkouts."""
    market_basket: List[Dict[str, Any]] = []
    try:
        cursor.execute("""
            WITH active_orders AS (
                SELECT order_id
                FROM orders
                WHERE status <> 'Cancelled'
            ),
            item_pairs AS (
                SELECT
                    oi1.product_name AS product_a,
                    oi2.product_name AS product_b,
                    COUNT(DISTINCT oi1.order_id) AS pair_orders
                FROM order_items oi1
                JOIN active_orders ao ON oi1.order_id = ao.order_id
                JOIN order_items oi2 ON oi1.order_id = oi2.order_id AND oi1.product_id < oi2.product_id
                GROUP BY oi1.product_name, oi2.product_name
            ),
            item_counts AS (
                SELECT oi.product_name, COUNT(DISTINCT oi.order_id) AS item_orders
                FROM order_items oi
                JOIN active_orders ao ON oi.order_id = ao.order_id
                GROUP BY oi.product_name
            ),
            total_active AS (
                SELECT COUNT(DISTINCT order_id) AS total_orders FROM active_orders
            )
            SELECT
                p.product_a,
                p.product_b,
                p.pair_orders,
                ROUND(
                    (p.pair_orders::numeric * t.total_orders)
                    / NULLIF(c1.item_orders * c2.item_orders, 0),
                    2
                ) AS lift
            FROM item_pairs p
            CROSS JOIN total_active t
            JOIN item_counts c1 ON p.product_a = c1.product_name
            JOIN item_counts c2 ON p.product_b = c2.product_name
            ORDER BY p.pair_orders DESC, lift DESC
            LIMIT 6;
        """)
        for r in cursor.fetchall():
            market_basket.append(
                {
                    "product_a": str(r["product_a"]),
                    "product_b": str(r["product_b"]),
                    "pair_orders": int(r["pair_orders"]),
                    "lift": float(r["lift"]) if r["lift"] is not None else 1.0,
                }
            )
    except Exception:
        return []
    return market_basket
