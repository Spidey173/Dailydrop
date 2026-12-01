"""
Wishlist blueprint managing user saved wishlist views and AJAX endpoints.
"""

from typing import Any, Tuple
from flask import Blueprint, jsonify, render_template, request, session
from blueprints.helpers import require_login
from services.wishlist_service import WishlistService

wishlist_bp = Blueprint("wishlist", __name__)


@wishlist_bp.route("/wishlist", endpoint="wishlist")
@require_login
def wishlist() -> str:
    """Display user's saved wishlist products."""
    items = WishlistService.get_user_wishlist(session["user_id"])
    return render_template("wishlist.html", wishlist_items=items)


@wishlist_bp.route("/api/v1/wishlist/toggle", methods=["POST"], endpoint="api_toggle_wishlist")
@require_login
def api_toggle_wishlist() -> Tuple[Any, int]:
    """Toggle item in wishlist via AJAX."""
    data = request.get_json(silent=True) or request.form
    product_id = data.get("product_id")
    try:
        product_id = int(product_id)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid product ID"}), 400

    success, message, in_wishlist, count = WishlistService.toggle_item(session["user_id"], product_id)
    if success:
        return (
            jsonify(
                {
                    "success": True,
                    "message": message,
                    "in_wishlist": in_wishlist,
                    "count": count,
                    "product_id": product_id,
                }
            ),
            200,
        )
    return jsonify({"success": False, "message": message}), 400


@wishlist_bp.route("/api/v1/wishlist/remove", methods=["POST"], endpoint="api_remove_wishlist")
@require_login
def api_remove_wishlist() -> Tuple[Any, int]:
    """Remove item from wishlist via AJAX."""
    data = request.get_json(silent=True) or request.form
    product_id = data.get("product_id")
    try:
        product_id = int(product_id)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid product ID"}), 400

    success, message, count = WishlistService.remove_item(session["user_id"], product_id)
    if success:
        return jsonify({"success": True, "message": message, "count": count, "product_id": product_id}), 200
    return jsonify({"success": False, "message": message}), 400


@wishlist_bp.route("/api/v1/wishlist/ids", methods=["GET"], endpoint="api_wishlist_ids")
def api_wishlist_ids() -> Tuple[Any, int]:
    """Retrieve list of product IDs currently in user's wishlist."""
    if "user_id" not in session:
        return jsonify({"success": True, "ids": [], "count": 0, "logged_in": False}), 200

    ids = WishlistService.get_user_wishlist_ids(session["user_id"])
    return jsonify({"success": True, "ids": ids, "count": len(ids), "logged_in": True}), 200
