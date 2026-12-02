"""
Sales, revenue, hourly volume, and metro delivery SLA analytics queries.
"""

import logging
from typing import Any, Dict, List

import psycopg2

from core.database import DatabaseError

logger = logging.getLogger("dailydrop.repositories.analytics.sales")


def fetch_unified_summary(cursor: Any) -> Dict[str, Any]:
    """Fetch core counts, revenue, daily sales, hourly counts, and category revenue in one SQL query."""
    cursor.execute("""
        SELECT
            (SELECT COUNT(*) FROM orders) AS total_orders,
            (SELECT COUNT(*) FROM users) AS total_users,
            (SELECT COUNT(*) FROM products) AS total_products,
            (SELECT COUNT(*) FROM contact_messages) AS total_contacts,
            (SELECT COALESCE(SUM(total_amount), 0) FROM orders) AS total_revenue,
            (
                SELECT COALESCE(json_agg(s), '[]'::json) FROM (
                    SELECT order_date::date::text as sale_date, SUM(total_amount) as daily_total
                    FROM orders
                    WHERE order_date::date >= CURRENT_DATE - INTERVAL '30 days'
                    GROUP BY sale_date
                    ORDER BY sale_date
                ) s
            ) AS sales_rows,
            (
                SELECT COALESCE(json_agg(h), '[]'::json) FROM (
                    SELECT TO_CHAR(order_date, 'HH24') as order_hour, COUNT(*) as count
                    FROM orders
                    GROUP BY order_hour
                ) h
            ) AS hourly_rows,
            (
                SELECT COALESCE(json_agg(c), '[]'::json) FROM (
                    SELECT COALESCE(p.category, 'Grocery') as category, SUM(oi.subtotal) as cat_revenue
                    FROM order_items oi
                    LEFT JOIN products p ON oi.product_id = p.product_id
                    GROUP BY 1
                ) c
            ) AS category_rows;
    """)
    row = cursor.fetchone()
    return dict(row) if row else {}


def fetch_city_sla(cursor: Any) -> List[Dict[str, Any]]:
    """Fetch 10-minute delivery SLA metrics grouped by metro hub city."""
    try:
        cursor.execute("""
            SELECT
                COALESCE(city, 'Bangalore') as city,
                COUNT(order_id) as orders,
                ROUND(AVG(total_amount), 2) as aov,
                ROUND(AVG(COALESCE(delivery_duration_minutes, 7.2)), 2) as avg_duration,
                ROUND((SUM(CASE WHEN COALESCE(delivery_duration_minutes, 7.2) <= 10.0 THEN 1.0 ELSE 0.0 END) / COUNT(order_id)) * 100.0, 1) as sla_pct
            FROM orders
            WHERE status = 'Delivered'
            GROUP BY COALESCE(city, 'Bangalore')
            ORDER BY orders DESC;
        """)
        return [dict(r) for r in cursor.fetchall()]
    except (psycopg2.Error, DatabaseError) as exc:
        logger.warning("Failed to fetch city SLA metrics: %s", exc)
        return []
