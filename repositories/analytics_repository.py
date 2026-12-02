"""
Analytics Data Repository.
Orchestrates unified multi-table executive aggregation with Redis caching, delegating
sales, customer RFM/cohort, and inventory/market-basket queries to focused modules.
"""

import logging
from typing import Any, Dict, List

from psycopg2.extras import RealDictCursor

from core.cache_codec import (
    analytics_cache_key,
    get_cached_analytics,
    invalidate_analytics_cache,
    set_cached_analytics,
)
from core.database import get_db_connection
from .analytics_customers import fetch_cohort_matrix, fetch_rfm_customers, fetch_rfm_summary
from .analytics_inventory import fetch_abc_summary, fetch_market_basket
from .analytics_sales import fetch_city_sla, fetch_unified_summary
from .analytics_shared import (
    accumulate_category_revenue,
    build_date_window,
    build_rfm_customer_fallback,
    default_category_totals,
    default_hourly_counts,
)
from .order_repository import get_all_orders_with_user_info
from .product_repository import get_all_products

logger = logging.getLogger("dailydrop.repositories.analytics")

_DEFAULT_CUSTOMER_PROFILES: List[Dict[str, Any]] = []


def _get_fallback_rfm_customers() -> List[Dict[str, Any]]:
    """Compute customer RFM segments in Python over existing orders, returning empty list if insufficient data."""
    try:
        orders = get_all_orders_with_user_info()
        return build_rfm_customer_fallback(orders)
    except Exception as e:
        logger.debug(f"Fallback customer segmentation: {e}")
    return []


def clear_analytics_cache() -> None:
    """Invalidate shared Redis analytics cache when orders/messages/products change."""
    invalidate_analytics_cache(log=logger)


def get_unified_analytics(days: int = 30) -> Dict[str, Any]:
    """
    Retrieve all dashboard stats, 30-day sales data, category revenue breakdown,
    and hourly order distributions in ONE single combined SQL transaction with Redis caching.
    """
    cache_key = analytics_cache_key("repo_unified", days=days)
    cached_data = get_cached_analytics(cache_key, log=logger)
    if isinstance(cached_data, dict):
        return cached_data

    start_date, end_date, date_list = build_date_window(days)

    try:
        all_products = get_all_products()
        prod_cat_map = {p["name"].lower(): p.get("category", "Grocery") for p in all_products}
        category_totals = default_category_totals()

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                row = fetch_unified_summary(cursor)

                total_orders = int(row["total_orders"] or 0)
                total_revenue = float(row["total_revenue"] or 0.0)
                avg_order_value = round(total_revenue / total_orders, 2) if total_orders > 0 else 0.0

                sales_dict = {
                    str(item["sale_date"]): float(item["daily_total"] or 0) for item in (row["sales_rows"] or [])
                }
                sales_data = [sales_dict.get(date, 0.0) for date in date_list]

                hour_counts = default_hourly_counts()
                for h in row["hourly_rows"] or []:
                    if h.get("order_hour") is not None:
                        h_str = f"{int(h['order_hour']):02d}:00"
                        hour_counts[h_str] = int(h["count"])

                for c in row.get("category_rows") or []:
                    if isinstance(c, dict) and c.get("category"):
                        cat_name = c["category"]
                        rev = float(c.get("cat_revenue") or 0.0)
                        category_totals[cat_name] = round(category_totals.get(cat_name, 0.0) + rev, 2)

                # Fallback if order_items has not yet been populated
                if sum(category_totals.values()) == 0.0 and total_orders > 0:
                    cursor.execute("SELECT products_ordered FROM orders LIMIT 200")
                    for cord in cursor.fetchall():
                        raw_items = cord["products_ordered"] if isinstance(cord, dict) else cord[0]
                        accumulate_category_revenue(category_totals, raw_items, prod_cat_map)

                city_sla = fetch_city_sla(cursor)
                rfm_summary = fetch_rfm_summary(cursor)
                rfm_customers = fetch_rfm_customers(cursor, log=logger)
                if not rfm_customers:
                    rfm_customers = _get_fallback_rfm_customers()

                abc_summary = fetch_abc_summary(cursor)
                market_basket = fetch_market_basket(cursor)
                cohort_matrix = fetch_cohort_matrix(cursor)

                at_risk_list = [c for c in rfm_customers if "At Risk" in c.get("segment", "")]
                vip_list = [c for c in rfm_customers if "Champions" in c.get("segment", "")]
                loyal_list = [c for c in rfm_customers if "Loyal" in c.get("segment", "")]
                at_risk_spend_val = sum(float(c.get("total_spend", 0.0)) for c in at_risk_list)
                vip_spend_val = sum(float(c.get("total_spend", 0.0)) for c in vip_list)

                analytics_result = {
                    "stats": {
                        "total_orders": total_orders,
                        "total_users": int(row["total_users"] or 0),
                        "total_products": int(row["total_products"] or 0),
                        "total_contacts": int(row["total_contacts"] or 0),
                        "total_revenue": total_revenue,
                        "avg_order_value": avg_order_value,
                    },
                    "sales": {
                        "labels": date_list,
                        "data": sales_data,
                        "min_date": start_date.strftime("%Y-%m-%d"),
                        "max_date": end_date.strftime("%Y-%m-%d"),
                    },
                    "categories": category_totals,
                    "hourly": hour_counts,
                    "city_sla": city_sla,
                    "rfm_summary": rfm_summary,
                    "rfm_customers": rfm_customers,
                    "at_risk_customers": at_risk_list,
                    "vip_customers": vip_list,
                    "loyal_customers": loyal_list,
                    "at_risk_count": len(at_risk_list),
                    "vip_count": len(vip_list),
                    "at_risk_spend": at_risk_spend_val,
                    "vip_spend": vip_spend_val,
                    "abc_summary": abc_summary,
                    "cohort_matrix": cohort_matrix,
                    "market_basket": market_basket,
                }

                set_cached_analytics(cache_key, analytics_result, log=logger)
                return analytics_result
    except Exception as e:
        logger.warning(f"Combined SQL analytics query failed, using relational fallback: {e}")
        return _compute_relational_fallback_analytics(
            cache_key=cache_key,
            start_date=start_date,
            end_date=end_date,
            date_list=date_list,
            prod_cat_map=prod_cat_map,
        )


def _compute_relational_fallback_analytics(
    cache_key: str,
    start_date: Any,
    end_date: Any,
    date_list: List[str],
    prod_cat_map: Dict[str, str],
) -> Dict[str, Any]:
    """Relational fallback when the combined JSON/CTE analytics SQL fails."""
    category_totals = default_category_totals()
    try:
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SELECT COUNT(*) as c FROM orders")
                r_ord = cursor.fetchone()
                total_orders = int(r_ord["c"] if isinstance(r_ord, dict) else r_ord[0]) if r_ord else 0

                cursor.execute("SELECT COUNT(*) as c FROM users")
                r_usr = cursor.fetchone()
                total_users = int(r_usr["c"] if isinstance(r_usr, dict) else r_usr[0]) if r_usr else 0

                cursor.execute("SELECT COUNT(*) as c FROM products")
                r_prd = cursor.fetchone()
                total_products = int(r_prd["c"] if isinstance(r_prd, dict) else r_prd[0]) if r_prd else 0

                cursor.execute("SELECT COUNT(*) as c FROM contact_messages")
                r_cnt = cursor.fetchone()
                total_contacts = int(r_cnt["c"] if isinstance(r_cnt, dict) else r_cnt[0]) if r_cnt else 0

                cursor.execute("SELECT COALESCE(SUM(total_amount), 0) as s FROM orders")
                r_rev = cursor.fetchone()
                total_revenue = float(r_rev["s"] if isinstance(r_rev, dict) else r_rev[0]) if r_rev else 0.0

                avg_order_value = round(total_revenue / total_orders, 2) if total_orders > 0 else 0.0

                cursor.execute("SELECT order_date, total_amount, products_ordered FROM orders")
                all_ord_rows = cursor.fetchall()

                sales_dict: Dict[str, float] = {}
                hour_counts = default_hourly_counts()
                for orow in all_ord_rows:
                    odate = orow.get("order_date") if isinstance(orow, dict) else orow[0]
                    otot = orow.get("total_amount") if isinstance(orow, dict) else orow[1]
                    oprod = orow.get("products_ordered") if isinstance(orow, dict) else orow[2]
                    if odate:
                        dt_str = str(odate)[:10]
                        sales_dict[dt_str] = round(sales_dict.get(dt_str, 0.0) + float(otot or 0), 2)
                        try:
                            h_int = int(str(odate)[11:13]) if len(str(odate)) >= 13 else 0
                            h_str = f"{h_int:02d}:00"
                            hour_counts[h_str] = hour_counts.get(h_str, 0) + 1
                        except Exception:
                            pass
                    accumulate_category_revenue(category_totals, oprod, prod_cat_map)

                sales_data = [sales_dict.get(date, 0.0) for date in date_list]

                fallback_cust = _get_fallback_rfm_customers()
                at_risk_fb = [c for c in fallback_cust if "At Risk" in c.get("segment", "")]
                vip_fb = [c for c in fallback_cust if "Champions" in c.get("segment", "")]
                loyal_fb = [c for c in fallback_cust if "Loyal" in c.get("segment", "")]

                analytics_result = {
                    "stats": {
                        "total_orders": total_orders,
                        "total_users": total_users,
                        "total_products": total_products,
                        "total_contacts": total_contacts,
                        "total_revenue": total_revenue,
                        "avg_order_value": avg_order_value,
                    },
                    "sales": {
                        "labels": date_list,
                        "data": sales_data,
                        "min_date": start_date.strftime("%Y-%m-%d"),
                        "max_date": end_date.strftime("%Y-%m-%d"),
                    },
                    "categories": category_totals,
                    "hourly": hour_counts,
                    "city_sla": [],
                    "rfm_summary": [],
                    "rfm_customers": fallback_cust,
                    "at_risk_customers": at_risk_fb,
                    "vip_customers": vip_fb,
                    "loyal_customers": loyal_fb,
                    "at_risk_count": len(at_risk_fb),
                    "vip_count": len(vip_fb),
                    "at_risk_spend": sum(float(c.get("total_spend", 0.0)) for c in at_risk_fb),
                    "vip_spend": sum(float(c.get("total_spend", 0.0)) for c in vip_fb),
                    "abc_summary": [],
                    "cohort_matrix": [],
                    "market_basket": [],
                }
                set_cached_analytics(cache_key, analytics_result, log=logger)
                return analytics_result
    except Exception as fallback_e:
        logger.error(f"Fallback analytics calculation error: {fallback_e}")
        return {}


def get_dashboard_stats() -> Dict[str, Any]:
    """Retrieve dashboard statistics from unified analytics."""
    analytics = get_unified_analytics(days=30)
    return analytics.get(
        "stats",
        {
            "total_orders": 0,
            "total_users": 0,
            "total_products": 0,
            "total_contacts": 0,
            "total_revenue": 0.0,
            "avg_order_value": 0.0,
        },
    )


def get_sales_data(days: int = 30) -> Dict[str, Any]:
    """Retrieve sales data from unified analytics."""
    analytics = get_unified_analytics(days=days)
    return analytics.get("sales", {"labels": [], "data": [], "min_date": "", "max_date": ""})


def get_customer_audiences(days: int = 30) -> List[Dict[str, Any]]:
    """Retrieve detailed customer audience profiles scored by RFM segmentation."""
    analytics = get_unified_analytics(days=days)
    return analytics.get("rfm_customers", [])


def get_category_revenue() -> Dict[str, float]:
    """Retrieve total sales revenue broken down by product category using in-memory product mapping."""
    try:
        all_products = get_all_products()
        prod_cat_map = {p["name"].lower(): p.get("category", "Grocery") for p in all_products}
        category_totals = default_category_totals()

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SELECT products_ordered FROM orders")
                for row in cursor.fetchall():
                    accumulate_category_revenue(category_totals, row["products_ordered"], prod_cat_map)

                return category_totals
    except Exception as e:
        logger.error(f"Error retrieving category revenue: {e}")
        return {}


def get_hourly_order_distribution() -> Dict[str, int]:
    """Retrieve order volume across hours of the day (00:00 - 23:00)."""
    try:
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("""
                    SELECT TO_CHAR(order_date, 'HH24') as order_hour, COUNT(*) as count
                    FROM orders
                    GROUP BY order_hour
                """)
                rows = cursor.fetchall()
                hour_counts = default_hourly_counts()
                for r in rows:
                    if r["order_hour"] is not None:
                        h_str = f"{int(r['order_hour']):02d}:00"
                        hour_counts[h_str] = int(r["count"])
                return hour_counts
    except Exception as e:
        logger.error(f"Error retrieving hourly distribution: {e}")
        return {}
