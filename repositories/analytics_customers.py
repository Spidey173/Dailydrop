"""
Customer analytics queries: RFM lifecycle segmentation and monthly cohort retention.
"""

import logging
from typing import Any, Dict, List


def fetch_rfm_summary(cursor: Any) -> List[Dict[str, Any]]:
    """Fetch aggregated customer counts per RFM lifecycle segment."""
    try:
        cursor.execute("""
            WITH customer_aggregates AS (
                SELECT
                    o.user_id,
                    COUNT(o.order_id) AS total_orders,
                    SUM(o.total_amount) AS total_spend,
                    EXTRACT(DAY FROM (CURRENT_TIMESTAMP - MAX(o.order_date)))::integer AS recency_days
                FROM orders o
                WHERE o.status = 'Delivered'
                GROUP BY o.user_id
            ),
            rfm_scores AS (
                SELECT
                    user_id,
                    NTILE(5) OVER (ORDER BY recency_days DESC) AS r_score,
                    NTILE(5) OVER (ORDER BY total_orders ASC) AS f_score,
                    NTILE(5) OVER (ORDER BY total_spend ASC) AS m_score
                FROM customer_aggregates
            )
            SELECT
                CASE
                    WHEN r_score >= 4 AND f_score >= 4 AND m_score >= 4 THEN 'Champions (VIP)'
                    WHEN r_score >= 3 AND f_score >= 3 THEN 'Loyal Customers'
                    WHEN r_score >= 4 AND f_score <= 2 THEN 'Recent / Promising'
                    WHEN r_score <= 2 AND f_score >= 3 THEN 'At Risk (High Value Churn)'
                    WHEN r_score <= 2 AND f_score <= 2 THEN 'Hibernating / Lost'
                    ELSE 'Needs Attention'
                END AS segment,
                COUNT(*) as count
            FROM rfm_scores
            GROUP BY 1
            ORDER BY count DESC;
        """)
        return [dict(r) for r in cursor.fetchall()]
    except Exception:
        return []


def fetch_rfm_customers(cursor: Any, log: logging.Logger) -> List[Dict[str, Any]]:
    """Fetch individual customer profiles scored by RFM segmentation."""
    rfm_customers: List[Dict[str, Any]] = []
    try:
        cursor.execute("""
            WITH customer_aggregates AS (
                SELECT
                    o.user_id,
                    MAX(o.full_name) as full_name,
                    MAX(o.phone_number) as phone,
                    MAX(COALESCE(o.city, 'Bangalore')) as city,
                    COUNT(o.order_id) AS total_orders,
                    SUM(o.total_amount) AS total_spend,
                    MAX(o.order_date) as last_order_date,
                    EXTRACT(DAY FROM (CURRENT_TIMESTAMP - MAX(o.order_date)))::integer AS recency_days
                FROM orders o
                WHERE o.status = 'Delivered'
                GROUP BY o.user_id
            ),
            rfm_scores AS (
                SELECT
                    ca.*,
                    NTILE(5) OVER (ORDER BY recency_days DESC) AS r_score,
                    NTILE(5) OVER (ORDER BY total_orders ASC) AS f_score,
                    NTILE(5) OVER (ORDER BY total_spend ASC) AS m_score
                FROM customer_aggregates ca
            ),
            segmented AS (
                SELECT
                    s.*,
                    COALESCE(u.email, 'customer@dailydrop.com') as user_email,
                    COALESCE(u.name, s.full_name) as customer_name,
                    CASE
                        WHEN r_score >= 4 AND f_score >= 4 AND m_score >= 4 THEN 'Champions (VIP)'
                        WHEN r_score >= 3 AND f_score >= 3 THEN 'Loyal Regulars'
                        WHEN r_score >= 4 AND f_score <= 2 THEN 'Recent / Promising'
                        WHEN r_score <= 2 AND f_score >= 3 THEN 'At Risk (High Value Churn)'
                        WHEN r_score <= 2 AND f_score <= 2 THEN 'Hibernating / Lost'
                        ELSE 'Needs Attention'
                    END AS segment
                FROM rfm_scores s
                LEFT JOIN users u ON s.user_id = u.id
            )
            SELECT
                user_id,
                customer_name as name,
                user_email as email,
                phone,
                city,
                total_orders,
                ROUND(total_spend, 2) as total_spend,
                ROUND(total_spend / total_orders, 2) as avg_order_value,
                recency_days,
                TO_CHAR(last_order_date, 'YYYY-MM-DD HH24:MI') as last_order_str,
                segment
            FROM segmented
            ORDER BY total_spend DESC;
        """)
        for r in cursor.fetchall():
            rfm_customers.append(
                {
                    "user_id": int(r["user_id"]),
                    "name": str(r["name"] or "Valued Customer"),
                    "email": str(r["email"] or "customer@dailydrop.com"),
                    "phone": str(r["phone"] or "+91 98765 00000"),
                    "city": str(r["city"] or "Bangalore"),
                    "total_orders": int(r["total_orders"] or 0),
                    "total_spend": float(r["total_spend"] or 0.0),
                    "avg_order_value": float(r["avg_order_value"] or 0.0),
                    "recency_days": int(r["recency_days"] or 0),
                    "last_order_str": str(r["last_order_str"] or "N/A"),
                    "segment": str(r["segment"]),
                }
            )
    except Exception as e:
        log.debug(f"SQL rfm_customers error: {e}")
    return rfm_customers


def fetch_cohort_matrix(cursor: Any) -> List[Dict[str, Any]]:
    """Fetch monthly customer repeat-purchase cohort retention matrix across non-cancelled orders."""
    try:
        cursor.execute("""
            WITH user_first_order AS (
                SELECT user_id, DATE_TRUNC('month', MIN(order_date)) AS cohort_month
                FROM orders
                WHERE status <> 'Cancelled'
                GROUP BY user_id
            ),
            user_activities AS (
                SELECT
                    o.user_id,
                    ufo.cohort_month,
                    (EXTRACT(YEAR FROM o.order_date) - EXTRACT(YEAR FROM ufo.cohort_month)) * 12 +
                    (EXTRACT(MONTH FROM o.order_date) - EXTRACT(MONTH FROM ufo.cohort_month)) AS month_number
                FROM orders o
                JOIN user_first_order ufo ON o.user_id = ufo.user_id
                WHERE o.status <> 'Cancelled'
                GROUP BY o.user_id, ufo.cohort_month, month_number
            ),
            cohort_sizes AS (
                SELECT cohort_month, COUNT(DISTINCT user_id) as total_users
                FROM user_first_order
                GROUP BY cohort_month
            ),
            cohort_retention AS (
                SELECT
                    TO_CHAR(ua.cohort_month, 'YYYY-MM') as cohort,
                    cs.total_users,
                    ua.month_number,
                    COUNT(DISTINCT ua.user_id) as active_users,
                    ROUND((COUNT(DISTINCT ua.user_id)::numeric / cs.total_users) * 100.0, 1) as retention_rate
                FROM user_activities ua
                JOIN cohort_sizes cs ON ua.cohort_month = cs.cohort_month
                GROUP BY ua.cohort_month, cs.total_users, ua.month_number
                ORDER BY cohort, month_number
            )
            SELECT * FROM cohort_retention ORDER BY cohort DESC, month_number ASC;
        """)
        cohort_map: Dict[str, Dict[str, Any]] = {}
        for r in cursor.fetchall():
            c_name = str(r["cohort"])
            if c_name not in cohort_map:
                cohort_map[c_name] = {
                    "cohort": c_name,
                    "total_users": int(r["total_users"]),
                    "m0": None,
                    "m1": None,
                    "m2": None,
                    "m3": None,
                    "m4": None,
                    "m5": None,
                }
            m_idx = int(r["month_number"])
            if 0 <= m_idx <= 5:
                cohort_map[c_name][f"m{m_idx}"] = float(r["retention_rate"])
        return list(cohort_map.values())
    except Exception:
        return []
