"""
Server-rendered Jinja2 HTML UI routes for the DailyDrop storefront and admin console.

Provides Jinja2 template context helpers (`url_for`, `csrf_token()`, `csp_nonce`,
`session`, `get_flashed_messages`, `from_json_or_list`) powered by FastAPI + Starlette.
"""

from __future__ import annotations

import hmac
import json
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, AuthorizationError
from app.integrations.razorpay import razorpay_client
from app.repositories.contact_repo import ContactRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.product_repo import ProductRepository
from app.schemas.contact import ContactMessageResponse
from app.schemas.order import OrderResponse
from app.schemas.product import ProductResponse
from app.services.analytics_service import AnalyticsService
from app.services.auth_service import AuthService
from app.services.contact_service import ContactService
from app.services.order_service import compute_order_tracking
from app.services.wishlist_service import WishlistService

templates = Jinja2Templates(directory="templates")


def _from_json_or_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            return []
    return []


templates.env.filters["from_json_or_list"] = _from_json_or_list
ui_router = APIRouter(include_in_schema=False)

_NAMED_ROUTES: Dict[str, str] = {
    "intro": "/",
    "main.intro": "/",
    "index": "/shop",
    "main.index": "/shop",
    "home": "/shop",
    "store": "/shop",
    "categories": "/categories",
    "login": "/login",
    "auth.login": "/login",
    "signup": "/signup",
    "auth.signup": "/signup",
    "logout": "/logout",
    "auth.logout": "/logout",
    "cart": "/cart",
    "main.cart": "/cart",
    "payment": "/payment",
    "main.payment": "/payment",
    "orders": "/orders",
    "main.orders": "/orders",
    "wishlist": "/wishlist",
    "main.wishlist": "/wishlist",
    "about_us": "/about",
    "main.about_us": "/about",
    "contact_us": "/contact",
    "main.contact_us": "/contact",
    "faqs": "/faqs",
    "main.faqs": "/faqs",
    "terms": "/terms",
    "terms_login": "/terms",
    "terms_signup": "/terms",
    "terms_signup_home": "/terms",
    "main.terms": "/terms",
    "privacy_policy": "/privacy",
    "privacy_policy_home": "/privacy",
    "privacy_policy_login": "/privacy",
    "privacy_policy_signup": "/privacy",
    "privacy_policy_signup_home": "/privacy",
    "main.privacy": "/privacy",
    # Storefront aisles
    "vegetables": "/vegetables",
    "grocery": "/grocery",
    "dairy_breakfast": "/dairy_breakfast",
    "snacks": "/snacks",
    "baby_care": "/baby_care",
    "personal_care": "/personal_care",
    "household_items": "/household_items",
    "home_kitchen": "/home_kitchen",
    "beverages": "/beverages",
    "frozen_foods": "/frozen_foods",
    # Admin routes
    "admin_login": "/admin/login",
    "admin.admin_login": "/admin/login",
    "admin.admin_dashboard": "/admin/dashboard",
    "admin.admin_orders": "/admin/orders",
    "admin.admin_orders_page": "/admin/orders",
    "admin.admin_inquiries_page": "/admin/inquiries",
    "admin_dashboard": "/admin/dashboard",
    "admin_orders": "/admin/orders",
    "admin_inquiries_page": "/admin/inquiries",
}

_CATEGORY_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "vegetables": {
        "title": "Vegetables & Fruits",
        "heading": "Vegetables & Fruits",
        "db_name": "Fruits & Vegetables",
        "icon": "fa-carrot",
        "placeholder": "Search in Vegetables & Fruits...",
        "description": "Farm-fresh vegetables and seasonal fruits delivered in minutes.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🧺"},
            {"slug": "vegetables", "name": "Fresh Vegetables", "icon": "🥕"},
            {"slug": "fruits", "name": "Fresh Fruits", "icon": "🍎"},
            {"slug": "exotics", "name": "Exotics", "icon": "🫐"},
            {"slug": "leafy", "name": "Leafy & Herbs", "icon": "🌿"},
            {"slug": "melons", "name": "Melons & Seasonal", "icon": "🍉"},
        ],
    },
    "fruits-vegetables": {
        "title": "Vegetables & Fruits",
        "heading": "Vegetables & Fruits",
        "db_name": "Fruits & Vegetables",
        "icon": "fa-carrot",
        "placeholder": "Search in Vegetables & Fruits...",
        "description": "Farm-fresh vegetables and seasonal fruits delivered in minutes.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🧺"},
            {"slug": "vegetables", "name": "Fresh Vegetables", "icon": "🥕"},
            {"slug": "fruits", "name": "Fresh Fruits", "icon": "🍎"},
            {"slug": "exotics", "name": "Exotics", "icon": "🫐"},
            {"slug": "leafy", "name": "Leafy & Herbs", "icon": "🌿"},
            {"slug": "melons", "name": "Melons & Seasonal", "icon": "🍉"},
        ],
    },
    "grocery": {
        "title": "Premium Grocery",
        "heading": "Premium Grocery",
        "db_name": "Grocery",
        "icon": "fa-wheat-awn",
        "placeholder": "Search groceries...",
        "description": "Everyday grains, pulses, oils, and pantry staples.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🛒"},
            {"slug": "atta", "name": "Atta & Flours", "icon": "🌾"},
            {"slug": "dals", "name": "Dals & Pulses", "icon": "🫘"},
            {"slug": "rice", "name": "Rice & Grains", "icon": "🍚"},
            {"slug": "spices", "name": "Spices & Masalas", "icon": "🌶️"},
            {"slug": "salt", "name": "Salt & Sugar", "icon": "🧂"},
            {"slug": "ready", "name": "Ready to Eat", "icon": "🍲"},
            {"slug": "besan", "name": "Besan & Others", "icon": "🥞"},
        ],
    },
    "staples": {
        "title": "Grocery & Staples",
        "heading": "Grocery & Staples",
        "db_name": "Staples",
        "icon": "fa-wheat-awn",
        "placeholder": "Search staples...",
        "description": "Everyday grains, pulses, oils, and pantry staples.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🛒"},
            {"slug": "atta", "name": "Atta & Flours", "icon": "🌾"},
            {"slug": "dals", "name": "Dals & Pulses", "icon": "🫘"},
            {"slug": "rice", "name": "Rice & Grains", "icon": "🍚"},
        ],
    },
    "dairy_breakfast": {
        "title": "Dairy & Breakfast",
        "heading": "Dairy & Breakfast",
        "db_name": "Dairy & Breakfast",
        "icon": "fa-cheese",
        "placeholder": "Search dairy & breakfast...",
        "description": "Fresh milk, bread, eggs, curd, and breakfast essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🥛"},
            {"slug": "milk", "name": "Milk & Dairy", "icon": "🧈"},
            {"slug": "breakfast", "name": "Bread & Breakfast", "icon": "🍞"},
            {"slug": "chocos", "name": "Cereals & Chocos", "icon": "🥣"},
        ],
    },
    "dairy-bakery": {
        "title": "Dairy & Bakery",
        "heading": "Dairy & Bakery",
        "db_name": "Dairy & Bakery",
        "icon": "fa-cheese",
        "placeholder": "Search dairy & bakery...",
        "description": "Fresh milk, bread, eggs, curd, and breakfast essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🥛"},
            {"slug": "milk", "name": "Milk & Dairy", "icon": "🧈"},
            {"slug": "breakfast", "name": "Bread & Breakfast", "icon": "🍞"},
        ],
    },
    "snacks": {
        "title": "Snacks & Munchies",
        "heading": "Snacks & Munchies",
        "db_name": "Snacks",
        "icon": "fa-cookie-bite",
        "placeholder": "Search snacks...",
        "description": "Chips, biscuits, namkeen, and quick bites.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🍿"},
            {"slug": "chips", "name": "Chips & Crisps", "icon": "🥔"},
            {"slug": "cookie", "name": "Biscuits & Cookies", "icon": "🍪"},
        ],
    },
    "snacks-beverages": {
        "title": "Snacks & Beverages",
        "heading": "Snacks & Beverages",
        "db_name": "Snacks & Beverages",
        "icon": "fa-cookie-bite",
        "placeholder": "Search snacks & beverages...",
        "description": "Chips, biscuits, namkeen, and refreshing drinks.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🍿"},
            {"slug": "chips", "name": "Chips & Crisps", "icon": "🥔"},
            {"slug": "cookie", "name": "Biscuits & Cookies", "icon": "🍪"},
        ],
    },
    "beverages": {
        "title": "Beverages & Drinks",
        "heading": "Beverages & Drinks",
        "db_name": "Beverages",
        "icon": "fa-mug-hot",
        "placeholder": "Search beverages...",
        "description": "Juices, soft drinks, energy drinks, tea, and coffee.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🥤"},
            {"slug": "soft drinks", "name": "Soft Drinks", "icon": "🥫"},
            {"slug": "lassi", "name": "Lassi & Yogurt", "icon": "🥛"},
            {"slug": "dairy", "name": "Dairy Drinks", "icon": "🧋"},
            {"slug": "energy bars", "name": "Juices & Energy", "icon": "🧃"},
        ],
    },
    "personal_care": {
        "title": "Personal Care",
        "heading": "Personal Care",
        "db_name": "Personal Care",
        "icon": "fa-pump-soap",
        "placeholder": "Search personal care...",
        "description": "Bath, body, hair care, and grooming essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🧼"},
            {"slug": "personal care", "name": "Daily Grooming", "icon": "🪒"},
            {"slug": "facewash", "name": "Facewash", "icon": "🫧"},
            {"slug": "hair care", "name": "Hair Care", "icon": "🧴"},
            {"slug": "deodrant", "name": "Deodorants", "icon": "🌸"},
            {"slug": "femine care", "name": "Feminine Care", "icon": "💖"},
            {"slug": "sunscreen", "name": "Sunscreen", "icon": "☀️"},
        ],
    },
    "personal-care": {
        "title": "Personal Care",
        "heading": "Personal Care",
        "db_name": "Personal Care",
        "icon": "fa-pump-soap",
        "placeholder": "Search personal care...",
        "description": "Bath, body, hair care, and grooming essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🧼"},
            {"slug": "personal care", "name": "Daily Grooming", "icon": "🪒"},
            {"slug": "facewash", "name": "Facewash", "icon": "🫧"},
            {"slug": "hair care", "name": "Hair Care", "icon": "🧴"},
        ],
    },
    "household_items": {
        "title": "Household Items",
        "heading": "Household Items",
        "db_name": "Household",
        "icon": "fa-broom",
        "placeholder": "Search household items...",
        "description": "Detergents, cleaners, and home hygiene essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🏠"},
            {"slug": "cleaning tools", "name": "Cleaning & Detergents", "icon": "🧹"},
            {"slug": "freshners", "name": "Fresheners & Air Care", "icon": "💐"},
        ],
    },
    "household": {
        "title": "Household",
        "heading": "Household",
        "db_name": "Household",
        "icon": "fa-broom",
        "placeholder": "Search household...",
        "description": "Detergents, cleaners, and home hygiene essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🏠"},
            {"slug": "cleaning tools", "name": "Cleaning & Detergents", "icon": "🧹"},
            {"slug": "freshners", "name": "Fresheners & Air Care", "icon": "💐"},
        ],
    },
    "baby_care": {
        "title": "Baby Care",
        "heading": "Baby Care",
        "db_name": "Baby Care",
        "icon": "fa-baby",
        "placeholder": "Search baby care...",
        "description": "Diapers, wipes, baby food, and gentle care.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "👶"},
            {"slug": "hygiene", "name": "Baby Hygiene", "icon": "🧴"},
            {"slug": "daipers", "name": "Diapers & Wipes", "icon": "🧷"},
            {"slug": "baby food", "name": "Baby Food", "icon": "🍼"},
        ],
    },
    "home_kitchen": {
        "title": "Home & Kitchen",
        "heading": "Home & Kitchen",
        "db_name": "Home & Kitchen",
        "icon": "fa-kitchen-set",
        "placeholder": "Search home & kitchen...",
        "description": "Kitchen tools, storage containers, and utility essentials.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "🍳"},
            {"slug": "kitchen", "name": "Kitchen Tools", "icon": "🔪"},
            {"slug": "dainning needs", "name": "Dining Essentials", "icon": "🍽️"},
            {"slug": "pooja needs", "name": "Pooja Needs", "icon": "🪔"},
        ],
    },
    "frozen_foods": {
        "title": "Frozen Foods",
        "heading": "Frozen Foods",
        "db_name": "Frozen Foods",
        "icon": "fa-snowflake",
        "placeholder": "Search frozen foods...",
        "description": "Frozen snacks, ice creams, and instant meals.",
        "subcategories": [
            {"slug": "all", "name": "All", "icon": "❄️"},
            {"slug": "ice cream", "name": "Ice Cream & Desserts", "icon": "🍨"},
        ],
    },
}


def _ensure_csrf_token(request: Request) -> str:
    session = request.session
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return str(token)


def _verify_form_csrf(request: Request, submitted_token: Optional[str]) -> None:
    """Validate hidden csrf_token field on HTML form POST endpoints."""
    settings = get_settings()
    if not settings.CSRF_ENABLED:
        return
    expected = request.session.get("csrf_token")
    provided = (
        submitted_token or request.headers.get("X-CSRFToken") or request.headers.get("X-CSRF-Token")
    )
    if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
        raise AuthorizationError("CSRF token missing or invalid.", code="CSRF_INVALID")


def _set_browser_auth_cookies(
    resp: Response, access_token: str, refresh_token: str, expires_in: int
) -> None:
    settings = get_settings()
    secure = settings.SESSION_COOKIE_SECURE or settings.is_production
    resp.set_cookie(
        "access_token",
        access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=expires_in,
        path="/",
    )
    resp.set_cookie(
        "refresh_token",
        refresh_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path="/api/v1/auth",
    )


def _flash(request: Request, message: str, category: str = "info") -> None:
    flashes = list(request.session.get("_flashes", []))
    flashes.append([category, message])
    request.session["_flashes"] = flashes


def _build_url_for(request: Request):
    def _url_for(endpoint: str, **values: Any) -> str:
        if endpoint == "static":
            filename = str(values.pop("filename", "")).lstrip("/")
            base = f"/static/{filename}"
            return f"{base}?{urlencode(values)}" if values else base

        if endpoint in ("category_page", "category"):
            slug = values.pop("category_name", values.pop("slug", ""))
            base = f"/category/{slug}"
            return f"{base}?{urlencode(values)}" if values else base

        base = _NAMED_ROUTES.get(endpoint, f"/{endpoint.lstrip('/')}")
        if values:
            return f"{base}?{urlencode(values)}"
        return base

    return _url_for


def _render(request: Request, template_name: str, **context: Any) -> HTMLResponse:
    token = _ensure_csrf_token(request)

    def _get_flashed_messages(with_categories: bool = False) -> List[Any]:
        flashes: List[Tuple[str, str]] = [
            (str(c), str(m)) for c, m in request.session.pop("_flashes", [])
        ]
        if with_categories:
            return flashes
        return [m for _, m in flashes]

    ctx = {
        "request": request,
        "session": request.session,
        "url_for": _build_url_for(request),
        "csrf_token": lambda: token,
        "csp_nonce": getattr(request.state, "csp_nonce", ""),
        "get_flashed_messages": _get_flashed_messages,
        **context,
    }
    return templates.TemplateResponse(request, template_name, ctx)


def _enrich_order_for_template(order_obj: Any, order_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Attach `tracking` and `products` fields expected by templates/orders.html."""
    base = compute_order_tracking(order_obj)
    status_val = str(order_dict.get("status", "Processing"))
    is_delivered = status_val == "Delivered"
    is_cancelled = status_val == "Cancelled"
    target_secs = max(60, int(base["delivery_duration_minutes"]) * 60)

    step_map = {
        "Paid": 1,
        "Processing": 1,
        "Packed": 2,
        "Shipped": 2,
        "Out for Delivery": 3,
        "Delivered": 4,
        "Cancelled": 0,
    }
    badge_map = {
        "Paid": (
            "status-processing",
            "fas fa-receipt",
            "Order Confirmed",
            "Order placed & confirmed",
        ),
        "Processing": (
            "status-processing",
            "fas fa-receipt",
            "Order Confirmed",
            "Order placed & confirmed with nearby hub",
        ),
        "Packed": (
            "status-packing",
            "fas fa-box-open",
            "Packing Order",
            "Items packed & quality checked at dark store",
        ),
        "Shipped": (
            "status-packing",
            "fas fa-box-open",
            "Packing Order",
            "Items dispatched from dark store",
        ),
        "Out for Delivery": (
            "status-delivery",
            "fas fa-motorcycle",
            "Out for Delivery",
            "Rider is on the way to your address",
        ),
        "Delivered": (
            "status-delivered",
            "fas fa-circle-check",
            "Delivered",
            "Delivered to your doorstep",
        ),
        "Cancelled": ("status-cancelled", "fas fa-ban", "Cancelled", "Order was cancelled"),
    }
    badge_class, badge_icon, badge_text, status_msg = badge_map.get(
        status_val, ("status-processing", "fas fa-receipt", status_val, "Fulfilling your order")
    )

    order_date_val = order_dict.get("order_date")
    order_date_iso = str(order_date_val) if order_date_val else ""

    order_dict["tracking"] = {
        **base,
        "order_date_iso": order_date_iso,
        "target_seconds": target_secs,
        "pack_seconds": int(target_secs * 0.25),
        "transit_seconds": int(target_secs * 0.625),
        "delivery_duration_text": f"Delivered in {base['delivery_duration_minutes']} mins",
        "is_delivered": is_delivered,
        "is_cancelled": is_cancelled,
        "current_step": step_map.get(status_val, 1),
        "badge_class": badge_class,
        "badge_icon": badge_icon,
        "badge_text": badge_text,
        "status_message": status_msg,
        "step1_time": "0 min",
        "step2_time": "2 mins",
        "step3_time": "5 mins",
        "step4_time": f"{base['delivery_duration_minutes']} mins",
        "step1_clock": "",
        "step2_clock": "",
        "step3_clock": "",
        "step4_clock": "",
    }
    order_dict["products"] = [
        {
            "name": it.get("product_name", "Item"),
            "price": it.get("price", "0.00"),
            "quantity": it.get("quantity", 1),
            "image": it.get("image_path") or "/static/product-placeholder.svg",
            "image_path": it.get("image_path") or "/static/product-placeholder.svg",
        }
        for it in order_dict.get("items", [])
    ]
    return order_dict


async def _render_category(slug: str, request: Request, db: AsyncSession) -> HTMLResponse:
    slug_key = slug.lower()
    cfg = _CATEGORY_DEFINITIONS.get(slug_key)
    if cfg is None:
        title = slug.replace("-", " ").replace("_", " ").title()
        cfg = {
            "title": title,
            "heading": title,
            "db_name": title,
            "icon": "fa-basket-shopping",
            "placeholder": f"Search {title.lower()}...",
            "description": f"Shop fresh {title} delivered in minutes.",
            "subcategories": [{"slug": "all", "name": "All", "icon": "🧺"}],
        }
    products = [
        ProductResponse.model_validate(p).model_dump(mode="json")
        for p in await ProductRepository(db).list_by_category(cfg["db_name"])
    ]
    return _render(
        request,
        "category.html",
        category_name=cfg["title"],
        category_slug=slug,
        category_config={
            "title": cfg["title"],
            "heading": cfg.get("heading", cfg["title"]),
            "name": cfg["title"],
            "db_name": cfg["db_name"],
            "slug": slug,
            "icon": cfg["icon"],
            "placeholder": cfg.get("placeholder", "Search products..."),
            "description": cfg["description"],
            "subcategories": cfg["subcategories"],
        },
        products=products,
    )


# ------------------------------------------------------------------
# Storefront & Info Pages
# ------------------------------------------------------------------


@ui_router.get("/", response_class=HTMLResponse)
async def intro_page(request: Request) -> HTMLResponse:
    return _render(request, "intro.html")


@ui_router.get("/shop", response_class=HTMLResponse)
@ui_router.get("/index", response_class=HTMLResponse)
@ui_router.get("/store", response_class=HTMLResponse)
@ui_router.get("/categories", response_class=HTMLResponse)
async def index_page(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    products = [
        ProductResponse.model_validate(p).model_dump(mode="json")
        for p in await ProductRepository(db).list_all()
    ]
    return _render(request, "index.html", products=products)


@ui_router.get("/category/{slug}", response_class=HTMLResponse)
async def category_page(
    slug: str, request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    return await _render_category(slug, request, db)


# Direct storefront aisle routes
@ui_router.get("/vegetables", response_class=HTMLResponse)
async def aisle_vegetables(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("vegetables", request, db)


@ui_router.get("/grocery", response_class=HTMLResponse)
async def aisle_grocery(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("grocery", request, db)


@ui_router.get("/dairy_breakfast", response_class=HTMLResponse)
async def aisle_dairy(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("dairy_breakfast", request, db)


@ui_router.get("/snacks", response_class=HTMLResponse)
async def aisle_snacks(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("snacks", request, db)


@ui_router.get("/baby_care", response_class=HTMLResponse)
async def aisle_baby_care(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("baby_care", request, db)


@ui_router.get("/personal_care", response_class=HTMLResponse)
async def aisle_personal_care(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("personal_care", request, db)


@ui_router.get("/household_items", response_class=HTMLResponse)
async def aisle_household(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("household_items", request, db)


@ui_router.get("/home_kitchen", response_class=HTMLResponse)
async def aisle_home_kitchen(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("home_kitchen", request, db)


@ui_router.get("/beverages", response_class=HTMLResponse)
async def aisle_beverages(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("beverages", request, db)


@ui_router.get("/frozen_foods", response_class=HTMLResponse)
async def aisle_frozen_foods(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    return await _render_category("frozen_foods", request, db)


@ui_router.get("/cart", response_class=HTMLResponse)
async def cart_page(request: Request) -> HTMLResponse:
    return _render(request, "cart.html")


@ui_router.get("/payment", response_class=HTMLResponse)
async def payment_page(request: Request) -> Response:
    if not request.session.get("user_id"):
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    return _render(
        request,
        "payment.html",
        razorpay_key_id=razorpay_client.key_id,
        demo_payments=razorpay_client.is_demo_mode,
    )


@ui_router.get("/orders", response_class=HTMLResponse)
async def orders_page(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    raw_orders = await OrderRepository(db).list_by_user(int(user_id))
    orders = [
        _enrich_order_for_template(o, OrderResponse.model_validate(o).model_dump(mode="json"))
        for o in raw_orders
    ]
    return _render(request, "orders.html", orders=orders)


@ui_router.get("/wishlist", response_class=HTMLResponse)
async def wishlist_page(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    items = [
        ProductResponse.model_validate(p).model_dump(mode="json")
        for p in await WishlistService(db).get_wishlist_items(int(user_id))
    ]
    return _render(request, "wishlist.html", products=items, wishlist_items=items)


@ui_router.get("/about", response_class=HTMLResponse)
@ui_router.get("/about_us", response_class=HTMLResponse)
@ui_router.get("/about-us", response_class=HTMLResponse)
async def about_page(request: Request) -> HTMLResponse:
    return _render(request, "about_us.html")


@ui_router.get("/faqs", response_class=HTMLResponse)
async def faqs_page(request: Request) -> HTMLResponse:
    return _render(request, "faqs.html")


@ui_router.get("/terms", response_class=HTMLResponse)
async def terms_page(request: Request) -> HTMLResponse:
    return _render(request, "terms.html")


@ui_router.get("/privacy", response_class=HTMLResponse)
@ui_router.get("/privacy_policy", response_class=HTMLResponse)
async def privacy_page(request: Request) -> HTMLResponse:
    return _render(request, "privacy_policy.html")


@ui_router.get("/contact", response_class=HTMLResponse)
@ui_router.get("/contact_us", response_class=HTMLResponse)
@ui_router.get("/contact-us", response_class=HTMLResponse)
async def contact_get(request: Request) -> HTMLResponse:
    return _render(
        request,
        "contact_us.html",
        name=request.session.get("user_name", ""),
        email=request.session.get("user_email", ""),
    )


@ui_router.post("/contact", response_class=HTMLResponse)
@ui_router.post("/contact_us", response_class=HTMLResponse)
@ui_router.post("/contact-us", response_class=HTMLResponse)
async def contact_post(
    request: Request,
    message: str = Form(...),
    name: Optional[str] = Form(default=None),
    email: Optional[str] = Form(default=None),
    phone: Optional[str] = Form(default=None),
    subject: str = Form(default="General Inquiry"),
    csrf_token: Optional[str] = Form(default=None),
    db: AsyncSession = Depends(get_db),
) -> Response:
    _verify_form_csrf(request, csrf_token)
    resolved_name = (name or request.session.get("user_name") or "Guest").strip()
    resolved_email = (email or request.session.get("user_email") or "guest@dailydrop.local").strip()
    user_id = request.session.get("user_id")
    await ContactService(db).submit_inquiry(
        name=resolved_name,
        email=resolved_email,
        phone=phone,
        subject=subject,
        message=message,
        user_id=int(user_id) if user_id else None,
    )
    _flash(request, "Thank you! Your inquiry has been received.", "success")
    return RedirectResponse(url="/contact", status_code=status.HTTP_303_SEE_OTHER)


# ------------------------------------------------------------------
# Browser Auth Pages (Login / Signup / Logout)
# ------------------------------------------------------------------


@ui_router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return _render(request, "login.html")


@ui_router.post("/login")
async def login_submit(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    content_type = (request.headers.get("content-type") or "").lower()
    is_json = "application/json" in content_type
    next_url: Optional[str] = None

    if is_json:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"success": False, "message": "Invalid JSON login payload."},
            )
        email = str(body.get("email") or "").strip()
        password = str(body.get("password") or "")
        next_url = str(body.get("next") or "").strip() or None
        csrf_token = body.get("csrf_token")
    else:
        form = await request.form()
        email = str(form.get("email") or "").strip()
        password = str(form.get("password") or "")
        next_url = str(form.get("next") or "").strip() or None
        raw_csrf = form.get("csrf_token")
        csrf_token = str(raw_csrf) if raw_csrf is not None else None

    _verify_form_csrf(request, csrf_token)
    if not email or not password:
        if is_json:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"success": False, "message": "Email and password are required."},
            )
        _flash(request, "Email and password are required.", "danger")
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    try:
        user, access_token, refresh_token, expires_in = await AuthService(db).authenticate(
            email=email, password=password
        )
    except AuthenticationError as exc:
        if is_json:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"success": False, "message": exc.message},
            )
        _flash(request, exc.message, "danger")
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    request.session["user_id"] = user.id
    request.session["user_name"] = user.name
    request.session["user_email"] = user.email
    request.session["role"] = user.role
    _ensure_csrf_token(request)

    default_redirect = "/admin/dashboard" if user.role == "admin" else "/shop"
    safe_next = (
        next_url
        if (next_url and next_url.startswith("/") and not next_url.startswith("//"))
        else None
    )
    redirect_url = safe_next or default_redirect

    if is_json:
        json_resp = JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "success": True,
                "redirect_url": redirect_url,
                "is_admin": user.role == "admin",
            },
        )
        _set_browser_auth_cookies(json_resp, access_token, refresh_token, expires_in)
        return json_resp

    resp = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
    _set_browser_auth_cookies(resp, access_token, refresh_token, expires_in)
    return resp


@ui_router.get("/signup", response_class=HTMLResponse)
async def signup_page(request: Request) -> HTMLResponse:
    return _render(request, "signup.html")


@ui_router.post("/signup")
async def signup_submit(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: Optional[str] = Form(default=None),
    db: AsyncSession = Depends(get_db),
) -> Response:
    _verify_form_csrf(request, csrf_token)
    try:
        user, access_token, refresh_token, expires_in = await AuthService(db).register(
            name=name, email=email, password=password
        )
    except Exception as exc:
        _flash(request, getattr(exc, "message", str(exc)), "danger")
        return RedirectResponse(url="/signup", status_code=status.HTTP_303_SEE_OTHER)

    request.session["user_id"] = user.id
    request.session["user_name"] = user.name
    request.session["user_email"] = user.email
    request.session["role"] = user.role
    _ensure_csrf_token(request)

    resp = RedirectResponse(url="/shop", status_code=status.HTTP_303_SEE_OTHER)
    _set_browser_auth_cookies(resp, access_token, refresh_token, expires_in)
    return resp


@ui_router.get("/logout")
async def logout_page(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    user_id = request.session.get("user_id")
    if user_id:
        await AuthService(db).logout(user_id=int(user_id))
    request.session.clear()
    resp = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    resp.delete_cookie("access_token", path="/")
    resp.delete_cookie("refresh_token", path="/api/v1/auth")
    return resp


# ------------------------------------------------------------------
# Admin UI Pages
# ------------------------------------------------------------------


@ui_router.get("/admin/login", response_class=HTMLResponse)
@ui_router.get("/admin_login", response_class=HTMLResponse)
async def admin_login_page(request: Request) -> HTMLResponse:
    return _render(request, "admin_login.html")


@ui_router.post("/admin/login")
@ui_router.post("/admin_login")
async def admin_login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: Optional[str] = Form(default=None),
    db: AsyncSession = Depends(get_db),
) -> Response:
    _verify_form_csrf(request, csrf_token)
    try:
        user, access_token, refresh_token, expires_in = await AuthService(db).authenticate(
            email=email, password=password, require_admin=True
        )
    except AuthenticationError as exc:
        _flash(request, exc.message, "danger")
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    request.session["user_id"] = user.id
    request.session["user_name"] = user.name
    request.session["user_email"] = user.email
    request.session["role"] = user.role
    _ensure_csrf_token(request)

    resp = RedirectResponse(url="/admin/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    _set_browser_auth_cookies(resp, access_token, refresh_token, expires_in)
    return resp


@ui_router.get("/admin/dashboard", response_class=HTMLResponse)
async def admin_dashboard_page(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    if request.session.get("role") != "admin":
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_302_FOUND)
    products = [
        ProductResponse.model_validate(p).model_dump(mode="json")
        for p in await ProductRepository(db).list_all()
    ]
    analytics = await AnalyticsService(db).get_full_analytics()
    overview = analytics.get("overview", {})
    contact_messages = [
        ContactMessageResponse.model_validate(m).model_dump(mode="json")
        for m in await ContactRepository(db).list_all()
    ]
    low_stock = [p for p in products if int(p.get("stock", 0)) <= 10]
    total_revenue_val = float(overview.get("total_revenue", 0))
    total_orders_val = int(overview.get("total_orders", 0))
    avg_order_value = (
        round(total_revenue_val / total_orders_val, 2) if total_orders_val > 0 else 0.0
    )
    stats = {
        "total_revenue": total_revenue_val,
        "total_orders": total_orders_val,
        "total_users": int(overview.get("total_customers", 0)),
        "avg_order_value": avg_order_value,
        "total_products": len(products),
        "low_stock_count": len(low_stock),
    }
    category_revenue = {
        str(c["category"]): float(c["revenue"])
        for c in analytics.get("category_breakdown", [])
        if isinstance(c, dict) and "category" in c
    }
    return _render(
        request,
        "admin_dashboard.html",
        products=products,
        analytics=analytics,
        overview=overview,
        stats=stats,
        sales_info=[],
        category_revenue=category_revenue,
        hourly_distribution=[],
        city_sla=[],
        rfm_summary=[],
        rfm_customers=[],
        abc_summary=[],
        cohort_matrix=[],
        market_basket=[],
        low_stock=low_stock,
        contact_messages=contact_messages,
    )


@ui_router.get("/admin/orders", response_class=HTMLResponse)
async def admin_orders_page(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if request.session.get("role") != "admin":
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_302_FOUND)
    page = (offset // limit) + 1
    raw_orders, total = await OrderRepository(db).list_all_paginated(page=page, per_page=limit)
    all_orders = []
    total_revenue = 0.0
    for o in raw_orders:
        d = OrderResponse.model_validate(o).model_dump(mode="json")
        d["products_ordered"] = [
            {"name": it["product_name"], "quantity": it["quantity"], "price": it["price"]}
            for it in d.get("items", [])
        ]
        total_revenue += float(d.get("total_amount", 0))
        all_orders.append(d)
    pagination = {
        "limit": limit,
        "offset": offset,
        "total": total,
        "has_prev": offset > 0,
        "has_next": offset + limit < total,
        "prev_offset": max(0, offset - limit),
        "next_offset": offset + limit,
    }
    return _render(
        request,
        "admin_orders.html",
        all_orders=all_orders,
        orders=all_orders,
        stats={"total_revenue": total_revenue},
        total_orders=total,
        pagination=pagination,
    )


@ui_router.get("/admin/inquiries", response_class=HTMLResponse)
async def admin_inquiries_page(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if request.session.get("role") != "admin":
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_302_FOUND)
    all_messages = [
        ContactMessageResponse.model_validate(m).model_dump(mode="json")
        for m in await ContactRepository(db).list_all()
    ]
    page_messages = all_messages[offset : offset + limit]
    pagination = {
        "limit": limit,
        "offset": offset,
        "total": len(all_messages),
        "has_prev": offset > 0,
        "has_next": offset + limit < len(all_messages),
        "prev_offset": max(0, offset - limit),
        "next_offset": offset + limit,
    }
    return _render(
        request,
        "admin_inquiries.html",
        contact_messages=page_messages,
        messages=page_messages,
        pagination=pagination,
    )
