"""
Admin blueprint managing dashboard analytics, customer order management, and product catalog controls.
"""

from decimal import Decimal
import logging
from typing import Any

import psycopg2
from flask import Blueprint, render_template, request, jsonify
from werkzeug.exceptions import RequestEntityTooLarge

from core.database import DatabaseError
from services.currency_service import ZERO, CurrencyService
from services.product_service import ProductService
from services.order_service import OrderService
from services.contact_service import ContactService
from services.image_service import process_and_persist_image
from blueprints.helpers import admin_required
from core.utils import sanitize_string
from repositories.product_repository import normalize_category, clear_product_cache

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/admin", endpoint="admin_root")
@admin_bp.route("/admin/dashboard", endpoint="admin_dashboard")
@admin_required
def admin_dashboard():
    """Render the Admin Portal dashboard with Redis-cached analytics and latest customer inquiries."""
    analytics = OrderService.get_analytics(days=30)
    # Full catalog fetch is fine for 241 seeded SKUs; paginate like admin_orders if catalog grows large.
    products = ProductService.get_products_by_category()
    low_stock = ProductService.get_low_stock(threshold=10)
    contact_messages, total_inquiries = ContactService.get_messages_paginated(limit=10, offset=0)

    rfm_customers = analytics.get("rfm_customers", [])
    at_risk_customers = analytics.get("at_risk_customers", [])
    vip_customers = analytics.get("vip_customers", [])
    at_risk_count = analytics.get("at_risk_count", len(at_risk_customers))
    at_risk_spend = analytics.get("at_risk_spend", 0.0)

    return render_template(
        "admin_dashboard.html",
        stats=analytics.get("stats", {}),
        products=products,
        low_stock=low_stock,
        sales_info=analytics.get("sales", {}),
        contact_messages=contact_messages,
        total_inquiries=total_inquiries,
        category_revenue=analytics.get("categories", {}),
        hourly_distribution=analytics.get("hourly", {}),
        city_sla=analytics.get("city_sla", []),
        rfm_summary=analytics.get("rfm_summary", []),
        rfm_customers=rfm_customers,
        at_risk_customers=at_risk_customers,
        vip_customers=vip_customers,
        at_risk_count=at_risk_count,
        at_risk_spend=at_risk_spend,
        abc_summary=analytics.get("abc_summary", []),
        cohort_matrix=analytics.get("cohort_matrix", []),
        market_basket=analytics.get("market_basket", []),
    )


@admin_bp.route(
    "/api/v1/admin/messages/<int:message_id>/delete", methods=["POST", "DELETE"], endpoint="api_delete_message"
)
@admin_required
def api_delete_message(message_id: int):
    """API endpoint to delete or dismiss a customer contact message."""
    success, message = ContactService.delete_message(message_id)
    if success:
        return jsonify({"success": True, "message": message, "message_id": message_id}), 200
    return jsonify({"success": False, "error": message}), 400


@admin_bp.route("/api/v1/admin/analytics", methods=["GET"], endpoint="api_admin_analytics")
@admin_required
def api_admin_analytics():
    """API endpoint serving live analytics metrics for dynamic charts."""
    analytics = OrderService.get_analytics(days=30)
    low_stock = ProductService.get_low_stock(threshold=10)
    critical_stock = ProductService.get_low_stock(threshold=5)

    return (
        jsonify(
            {
                "success": True,
                "stats": analytics.get("stats", {}),
                "sales_info": analytics.get("sales", {}),
                "category_revenue": analytics.get("categories", {}),
                "hourly_distribution": analytics.get("hourly", {}),
                "city_sla": analytics.get("city_sla", []),
                "rfm_summary": analytics.get("rfm_summary", []),
                "rfm_customers": analytics.get("rfm_customers", []),
                "at_risk_count": analytics.get("at_risk_count", 0),
                "at_risk_spend": analytics.get("at_risk_spend", 0.0),
                "vip_count": analytics.get("vip_count", 0),
                "abc_summary": analytics.get("abc_summary", []),
                "cohort_matrix": analytics.get("cohort_matrix", []),
                "market_basket": analytics.get("market_basket", []),
                "low_stock_count": len(low_stock),
                "critical_stock_count": len(critical_stock),
            }
        ),
        200,
    )


@admin_bp.route("/api/v1/admin/customers/segments", methods=["GET"], endpoint="api_customer_segments")
@admin_required
def api_customer_segments():
    """API endpoint providing individual customer profiles segmented by RFM behavior."""
    segment_query = request.args.get("segment", "all").strip().lower()
    analytics = OrderService.get_analytics(days=30)
    all_customers = analytics.get("rfm_customers", [])

    if segment_query in ("at_risk", "at-risk", "churn"):
        filtered = [c for c in all_customers if "At Risk" in c.get("segment", "")]
    elif segment_query in ("vip", "champions"):
        filtered = [c for c in all_customers if "Champions" in c.get("segment", "")]
    elif segment_query in ("loyal", "regulars"):
        filtered = [c for c in all_customers if "Loyal" in c.get("segment", "")]
    elif segment_query in ("promising", "recent"):
        filtered = [c for c in all_customers if "Recent" in c.get("segment", "") or "Promising" in c.get("segment", "")]
    elif segment_query in ("hibernating", "lost"):
        filtered = [c for c in all_customers if "Hibernating" in c.get("segment", "")]
    else:
        filtered = all_customers

    return (
        jsonify(
            {
                "success": True,
                "count": len(filtered),
                "total_customers": len(all_customers),
                "segment": segment_query,
                "customers": filtered,
            }
        ),
        200,
    )


DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200


def _parse_pagination_params(default_limit: int = DEFAULT_PAGE_LIMIT, max_limit: int = MAX_PAGE_LIMIT):
    """Parse and validate limit/offset query parameters. Returns ((limit, offset), error_msg)."""
    raw_limit = request.args.get("limit")
    raw_offset = request.args.get("offset")

    if raw_limit is None or raw_limit == "":
        limit = default_limit
    else:
        try:
            limit = int(raw_limit)
        except (ValueError, TypeError):
            return None, "Invalid 'limit' parameter: must be an integer."
        if limit < 1 or limit > max_limit:
            return None, f"Invalid 'limit' parameter: must be between 1 and {max_limit}."

    if raw_offset is None or raw_offset == "":
        offset = 0
    else:
        try:
            offset = int(raw_offset)
        except (ValueError, TypeError):
            return None, "Invalid 'offset' parameter: must be a non-negative integer."
        if offset < 0:
            return None, "Invalid 'offset' parameter: must be >= 0."

    return (limit, offset), None


def _build_pagination_meta(total: int, limit: int, offset: int) -> dict:
    has_prev = offset > 0
    has_next = (offset + limit) < total
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_prev": has_prev,
        "has_next": has_next,
        "prev_offset": max(0, offset - limit) if has_prev else None,
        "next_offset": (offset + limit) if has_next else None,
    }


def _wants_json_response() -> bool:
    if request.args.get("format", "").strip().lower() == "json":
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]


@admin_bp.route("/admin/orders", endpoint="admin_orders_page")
@admin_bp.route("/admin_orders", endpoint="admin_orders")
@admin_required
def admin_orders():
    """Render dedicated Customer Orders Management page (or paginated JSON) for Admin."""
    params, err = _parse_pagination_params()
    if err:
        return jsonify({"success": False, "error": err}), 400
    limit, offset = params

    all_orders, total = OrderService.get_orders_paginated(limit=limit, offset=offset)
    pagination = _build_pagination_meta(total=total, limit=limit, offset=offset)

    if _wants_json_response():
        return (
            jsonify(
                {
                    "success": True,
                    "orders": all_orders,
                    "pagination": pagination,
                    **pagination,
                }
            ),
            200,
        )

    analytics = OrderService.get_analytics(days=30)
    return render_template(
        "admin_orders.html",
        stats=analytics.get("stats", {}),
        all_orders=all_orders,
        pagination=pagination,
    )


@admin_bp.route("/admin/inquiries", endpoint="admin_inquiries_page")
@admin_bp.route("/admin_inquiries", endpoint="admin_inquiries")
@admin_bp.route("/inquiries", endpoint="inquiries")
@admin_required
def admin_inquiries():
    """Render dedicated Customer Contact Inquiries page (or paginated JSON) for Admin."""
    params, err = _parse_pagination_params()
    if err:
        return jsonify({"success": False, "error": err}), 400
    limit, offset = params

    contact_messages, total = ContactService.get_messages_paginated(limit=limit, offset=offset)
    pagination = _build_pagination_meta(total=total, limit=limit, offset=offset)

    if _wants_json_response():
        return (
            jsonify(
                {
                    "success": True,
                    "inquiries": contact_messages,
                    "pagination": pagination,
                    **pagination,
                }
            ),
            200,
        )

    return render_template(
        "admin_inquiries.html",
        contact_messages=contact_messages,
        pagination=pagination,
    )


@admin_bp.route(
    "/api/v1/admin/orders/<int:order_id>/status", methods=["POST", "PATCH"], endpoint="api_update_order_status"
)
@admin_required
def api_update_order_status(order_id: int):
    """API to update a customer order delivery status."""
    data = request.get_json(silent=True) or request.form
    new_status = sanitize_string(data.get("status", "Processing"))
    if not new_status:
        return jsonify({"success": False, "error": "Status is required"}), 400

    success, message = OrderService.update_status(order_id, new_status)
    if success:
        return jsonify({"success": True, "message": message, "order_id": order_id, "new_status": new_status}), 200
    return jsonify({"success": False, "error": message}), 400


def _parse_positive_price(raw_price: Any) -> Decimal:
    """Parse and validate a positive monetary price using CurrencyService.to_decimal."""
    if raw_price is None or isinstance(raw_price, bool) or (isinstance(raw_price, str) and not raw_price.strip()):
        raise ValueError("Invalid price format")
    try:
        parsed = CurrencyService.to_decimal(raw_price)
    except ValueError as exc:
        raise ValueError("Invalid price format") from exc
    if not parsed.is_finite() or parsed <= ZERO:
        raise ValueError("Price must be greater than zero")
    return parsed


@admin_bp.route(
    "/api/v1/admin/products/<int:product_id>/price", methods=["POST", "PATCH"], endpoint="api_update_product_price"
)
@admin_required
def api_update_product_price(product_id: int):
    """API to update a product price dynamically via inline AJAX."""
    data = request.get_json(silent=True)
    if data is None:
        data = request.form

    raw_price = data.get("price") if data else None
    try:
        new_price = _parse_positive_price(raw_price)
    except ValueError as ve:
        return jsonify({"success": False, "error": str(ve)}), 400

    try:
        success, message = ProductService.update_price(product_id, new_price, raise_on_error=True)
    except (DatabaseError, psycopg2.Error) as e:
        logger.error(f"Database error updating price for product #{product_id}: {e}", exc_info=True)
        return jsonify({"success": False, "error": "Failed to update price"}), 500

    if success:
        return (
            jsonify(
                {
                    "success": True,
                    "message": f"Price updated to ₹{new_price:.2f}",
                    "product_id": product_id,
                    # JSON numbers require float/int for Flask's DefaultJSONProvider compatibility
                    # with existing numeric API consumers; Decimal precision is preserved through DB write.
                    "new_price": float(new_price),
                }
            ),
            200,
        )
    return jsonify({"success": False, "error": message}), 400


@admin_bp.route(
    "/api/v1/admin/products/<int:product_id>/stock", methods=["POST", "PATCH"], endpoint="api_update_product_stock"
)
@admin_required
def api_update_product_stock(product_id: int):
    """API to update product stock quantity via inline AJAX."""
    data = request.get_json(silent=True) or request.form
    try:
        new_stock = int(data.get("stock", 0))
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Invalid stock number"}), 400

    success, message = ProductService.update_stock(product_id, new_stock)
    if success:
        return (
            jsonify(
                {
                    "success": True,
                    "message": f"Stock updated to {new_stock} units",
                    "product_id": product_id,
                    "new_stock": new_stock,
                }
            ),
            200,
        )
    return jsonify({"success": False, "error": message}), 400


@admin_bp.route("/api/v1/admin/products/add", methods=["POST"], endpoint="api_add_product")
@admin_required
def api_add_product():
    """API to create a new product in the catalog with permanent cloud database persistence."""
    data = request.form if request.form else (request.get_json(silent=True) or {})
    try:
        name = sanitize_string(data.get("name", ""))
        price = _parse_positive_price(data.get("price") if data else None)
        raw_category = sanitize_string(data.get("category", "Grocery"))
        category = normalize_category(raw_category)
        subcategory = sanitize_string(data.get("subcategory", ""))
        stock = int(data.get("stock", 50))
        image_path = sanitize_string(data.get("image_path", ""))

        # If subcategory is empty, intelligently infer it for Produce
        if not subcategory and category == "Fruits & Vegetables":
            name_lower = name.lower()
            if any(
                f in name_lower
                for f in (
                    "apple",
                    "banana",
                    "melon",
                    "fruit",
                    "mango",
                    "orange",
                    "grape",
                    "berry",
                    "watermelon",
                    "pineapple",
                )
            ):
                subcategory = "fruits"
            else:
                subcategory = "vegetables"

        if "image_file" in request.files:
            file = request.files["image_file"]
            if file and file.filename:
                image_path = process_and_persist_image(file)

        if not image_path:
            cat_lower = category.lower()
            if "veg" in cat_lower or "fruit" in cat_lower:
                image_path = (
                    "/static/fruits-vegetables/pineapple.jpeg"
                    if "pineapple" in name.lower()
                    else "/static/fruits-vegetables/apples.jpeg"
                )
            else:
                image_path = "/static/product-placeholder.svg"

        success, message, new_id = ProductService.create_product(
            name=name,
            price=price,
            category=category,
            subcategory=subcategory,
            image_path=image_path,
            description="",
            stock=stock,
        )

        if success:
            clear_product_cache(new_id)
            return (
                jsonify(
                    {
                        "success": True,
                        "message": message,
                        "product_id": new_id,
                        "category": category,
                        "subcategory": subcategory,
                        "image_path": image_path,
                    }
                ),
                201,
            )
        return jsonify({"success": False, "error": message}), 400
    except RequestEntityTooLarge:
        raise
    except ValueError as ve:
        return jsonify({"success": False, "error": str(ve)}), 400
    except (DatabaseError, psycopg2.Error, OSError) as e:
        logger.error(f"Error adding product: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500
    except Exception:
        logger.exception("Unexpected error adding product")
        raise


@admin_bp.route("/api/v1/admin/products/<int:product_id>/edit", methods=["POST", "PUT"], endpoint="api_edit_product")
@admin_required
def api_edit_product(product_id: int):
    """API to update an existing product with permanent cloud database persistence."""
    data = request.form if request.form else (request.get_json(silent=True) or {})
    try:
        kwargs = {}
        if "name" in data and data.get("name"):
            kwargs["name"] = sanitize_string(data.get("name"))
        if "price" in data:
            kwargs["price"] = _parse_positive_price(data.get("price"))
        if "category" in data and data.get("category"):
            kwargs["category"] = normalize_category(sanitize_string(data.get("category")))
        if "subcategory" in data:
            kwargs["subcategory"] = sanitize_string(data.get("subcategory"))
        if "stock" in data and data.get("stock") != "":
            kwargs["stock"] = int(data.get("stock"))
        if "description" in data:
            kwargs["description"] = sanitize_string(data.get("description"))

        # Check if a new image was uploaded
        if "image_file" in request.files:
            file = request.files["image_file"]
            if file and file.filename:
                kwargs["image_path"] = process_and_persist_image(file)
        elif "image_path" in data and data.get("image_path"):
            kwargs["image_path"] = sanitize_string(data.get("image_path"))

        success, message = ProductService.update_product(product_id, **kwargs)
        if success:
            clear_product_cache(product_id)
            return (
                jsonify(
                    {
                        "success": True,
                        "message": f"Product #{product_id} updated permanently in database",
                        "product_id": product_id,
                        "updated_fields": list(kwargs.keys()),
                    }
                ),
                200,
            )
        return jsonify({"success": False, "error": message}), 400
    except RequestEntityTooLarge:
        raise
    except ValueError as ve:
        return jsonify({"success": False, "error": str(ve)}), 400
    except (DatabaseError, psycopg2.Error, OSError) as e:
        logger.error(f"Error editing product #{product_id}: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500
    except Exception:
        logger.exception("Unexpected error editing product #%s", product_id)
        raise


@admin_bp.route(
    "/api/v1/admin/products/<int:product_id>/delete", methods=["POST", "DELETE"], endpoint="api_delete_product"
)
@admin_required
def api_delete_product(product_id: int):
    """API to delete a product by ID."""
    success, message = ProductService.remove_product(product_id)
    if success:
        return jsonify({"success": True, "message": message, "product_id": product_id}), 200
    return jsonify({"success": False, "error": message}), 404


@admin_bp.route("/api/v1/admin/traffic/pulse", methods=["POST"], endpoint="api_traffic_pulse")
@admin_required
def api_traffic_pulse():
    """API endpoint to spawn one or more realistic quick-commerce orders on demand (dev tool only)."""
    try:
        from dev_tools.traffic_simulator_service import TrafficSimulatorService
    except ImportError:
        return jsonify({"success": False, "error": "Traffic simulator is a dev tool not available in production"}), 404

    data = request.get_json(silent=True) or {}
    try:
        count = int(data.get("count", 1))
    except (ValueError, TypeError):
        count = 1
    count = max(1, min(count, 10))

    orders = TrafficSimulatorService.pulse(count=count, status="Delivered")
    if orders:
        latest = orders[0]
        return (
            jsonify(
                {
                    "success": True,
                    "message": f"Live order #{latest['order_id']} dispatched in {latest['city']} ({latest['duration']}m SLA • ₹{latest['total_amount']:.2f})",
                    "orders": orders,
                    "count": len(orders),
                }
            ),
            200,
        )
    return jsonify({"success": False, "error": "Failed to generate simulated order"}), 500


@admin_bp.route("/api/v1/admin/traffic/catchup", methods=["POST"], endpoint="api_traffic_catchup")
@admin_required
def api_traffic_catchup():
    """API endpoint to force daily activity catchup across missing dates (dev tool only)."""
    try:
        from dev_tools.traffic_simulator_service import TrafficSimulatorService
    except ImportError:
        return jsonify({"success": False, "error": "Traffic simulator is a dev tool not available in production"}), 404

    total = TrafficSimulatorService.ensure_daily_activity()
    return (
        jsonify(
            {
                "success": True,
                "message": f"Activity catch-up complete. Generated {total} orders to bridge any calendar gaps.",
                "orders_created": total,
            }
        ),
        200,
    )
