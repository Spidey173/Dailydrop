"""
Main blueprint handling home/landing pages, contact inquiries, and informational static views.
"""

import logging
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from services.product_service import ProductService
from services.contact_service import ContactService
from services.auth_service import AuthService
from blueprints.helpers import require_login

logger = logging.getLogger(__name__)

main_bp = Blueprint("main", __name__)


@main_bp.route("/", endpoint="intro")
@main_bp.route("/intro", endpoint="intro_page")
def intro() -> str:
    """Render the introductory page for guests, or storefront for authenticated customers."""
    if session.get("user_role") == "admin":
        return redirect(url_for("admin.admin_dashboard"))
    if "user_id" in session and session.get("user_role") == "customer":
        products = ProductService.get_products_by_category(limit=16)
        return render_template("index.html", products=products)
    return render_template("intro.html")


@main_bp.route("/index", endpoint="index")
@main_bp.route("/store", endpoint="store")
@main_bp.route("/shop", endpoint="shop")
def index() -> str:
    """Render the home page with featured products."""
    products = ProductService.get_products_by_category(limit=16)
    return render_template("index.html", products=products)


@main_bp.route("/dashboard", endpoint="dashboard")
@require_login
def dashboard():
    """Redirect to the appropriate dashboard based on user role."""
    if session.get("user_role") == "admin":
        return redirect(url_for("admin.admin_dashboard"))
    return redirect(url_for("cart.orders"))


@main_bp.route("/contact_us", methods=["GET", "POST"], endpoint="contact_us")
@main_bp.route("/contact-us", methods=["GET", "POST"])
def contact_us():
    """Handle contact form submissions."""
    user = None
    user_id = session.get("user_id")
    if user_id:
        user = AuthService.get_user_by_id(user_id)

    if request.method == "POST":
        name = request.form.get("name", user["name"] if user else "")
        email = request.form.get("email", user["email"] if user else "")
        phone = request.form.get("phone", "")
        subject = request.form.get("subject", "")
        message = request.form.get("message", "")

        success, msg, msg_id = ContactService.submit_message(
            user_id=user_id, name=name, email=email, phone=phone, subject=subject, message=message
        )

        if success:
            flash(msg, "success")
            return redirect(url_for("main.contact_us"))
        else:
            flash(msg, "error")
            return render_template("contact_us.html", user=user, name=name, email=email)

    return render_template("contact_us.html", user=user)


# ==================== Static Informational & Legal Pages ====================


@main_bp.route("/privacy_policy_signup", endpoint="privacy_policy_signup")
def privacy_policy_signup() -> str:
    """Display privacy policy for signup page."""
    return render_template("privacy_policy.html", back_url=url_for("auth.signup"), back_text="Back to Signup")


@main_bp.route("/privacy_policy_login", endpoint="privacy_policy_login")
def privacy_policy_login() -> str:
    """Display privacy policy for login page."""
    return render_template("privacy_policy.html", back_url=url_for("auth.login"), back_text="Back to Login")


@main_bp.route("/privacy_policy_signup_home", endpoint="privacy_policy_signup_home")
@main_bp.route("/privacy_policy", endpoint="privacy_policy")
@main_bp.route("/privacy", endpoint="privacy")
def privacy_policy_signup_home() -> str:
    """Display privacy policy for home page."""
    return render_template("privacy_policy.html", back_url=url_for("main.index"), back_text="Back to Home")


@main_bp.route("/terms_login", endpoint="terms_login")
def terms_login() -> str:
    """Display terms and conditions for login page."""
    return render_template("terms.html", back_url=url_for("auth.login"), back_text="Back to Login")


@main_bp.route("/terms_signup", endpoint="terms_signup")
def terms_signup() -> str:
    """Display terms and conditions for signup page."""
    return render_template("terms.html", back_url=url_for("auth.signup"), back_text="Back to Signup")


@main_bp.route("/terms_signup_home", endpoint="terms_signup_home")
@main_bp.route("/terms", endpoint="terms")
def terms_signup_home() -> str:
    """Display terms and conditions for home page."""
    return render_template("terms.html", back_url=url_for("main.index"), back_text="Back to Home")


@main_bp.route("/faqs", endpoint="faqs")
def faqs() -> str:
    """Display frequently asked questions."""
    return render_template("faqs.html")


@main_bp.route("/about_us", endpoint="about_us")
@main_bp.route("/about-us")
@main_bp.route("/about")
def about_us() -> str:
    """Display about us page."""
    return render_template("about_us.html")


# ==================== System Health & Observability ====================


def _collect_outbox_health(db_connected: bool) -> dict:
    """Query live transactional outbox counts without letting failures crash /healthz."""
    outbox: dict = {
        "relay": "transactional_outbox",
        "status": "unavailable",
        "pending": None,
        "in_progress": None,
        "dead_letter": None,
    }
    if not db_connected:
        return outbox

    import psycopg2
    from core.database import DatabaseError, get_db_connection

    try:
        counts = {"PENDING": 0, "IN_PROGRESS": 0, "DEAD_LETTER": 0}
        with get_db_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT status, COUNT(*) FROM outbox_events GROUP BY status")
                for row in cursor.fetchall():
                    st = row["status"] if isinstance(row, dict) else row[0]
                    cnt = row["count"] if isinstance(row, dict) else row[1]
                    if st in counts:
                        counts[st] = int(cnt)
        outbox.update(
            {
                "status": "degraded" if counts["DEAD_LETTER"] > 0 else "healthy",
                "pending": counts["PENDING"],
                "in_progress": counts["IN_PROGRESS"],
                "dead_letter": counts["DEAD_LETTER"],
            }
        )
    except (psycopg2.Error, DatabaseError) as exc:
        logger.warning(f"Failed to query outbox health metrics: {exc}")
    return outbox


def _collect_rq_worker_health(redis_connected: bool) -> dict:
    """Inspect active RQ workers via Redis without letting inspection errors crash /healthz."""
    rq_info: dict = {
        "queue": "dailydrop_tasks",
        "status": "unavailable",
        "active_workers": None,
        "workers": [],
    }
    if not redis_connected:
        return rq_info

    from redis.exceptions import RedisError
    from rq import Worker
    from services.redis_service import RedisService

    try:
        raw_client = RedisService.get_raw_client()
        if raw_client is None:
            rq_info["status"] = "unavailable"
            return rq_info

        workers = Worker.all(connection=raw_client)
        worker_names = [str(getattr(w, "name", w)) for w in workers]
        active_count = len(workers)
        rq_info.update(
            {
                "status": "active" if active_count > 0 else "no_active_workers",
                "active_workers": active_count,
                "workers": worker_names,
            }
        )
    except (RedisError, Exception) as exc:
        logger.warning(f"Failed to inspect RQ workers: {exc}")
        rq_info["status"] = "error"
        rq_info["error"] = "Worker inspection failed"
    return rq_info


@main_bp.route("/healthz", methods=["GET"], endpoint="healthz")
@main_bp.route("/api/v1/health", methods=["GET"], endpoint="api_health")
def health_check():
    """
    Application Health Check Endpoint.
    Checks PostgreSQL database ping latency, Redis availability, live RQ worker
    liveness, transactional outbox counts, and storage configuration.
    Returns HTTP 200 when critical dependencies (PostgreSQL and Redis) are connected,
    or HTTP 503 if a critical dependency is degraded.
    """
    import time
    from redis.exceptions import RedisError
    from core.database import get_db_connection
    from services.redis_service import RedisService
    from flask import current_app, jsonify

    health_status: dict = {
        "status": "healthy",
        "timestamp": time.time(),
        "environment": current_app.config.get("ENV", "development"),
        "components": {
            "database": {"status": "unknown"},
            "redis": {"status": "unknown"},
            "storage": {"status": "unknown"},
            "worker": {"status": "unknown"},
        },
    }

    # 1. Check PostgreSQL Database
    db_connected = False
    t0 = time.time()
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        db_latency_ms = round((time.time() - t0) * 1000, 2)
        db_connected = True
        health_status["components"]["database"] = {
            "status": "connected",
            "type": "PostgreSQL",
            "latency_ms": db_latency_ms,
        }
    except Exception:
        health_status["status"] = "degraded"
        health_status["components"]["database"] = {"status": "disconnected", "error": "Database connection failed"}

    # 2. Check Redis Availability
    redis_connected = False
    try:
        t_redis = time.time()
        is_ready = RedisService.is_available()
        redis_latency_ms = round((time.time() - t_redis) * 1000, 2)
        if is_ready:
            redis_connected = True
            health_status["components"]["redis"] = {
                "status": "connected",
                "latency_ms": redis_latency_ms,
            }
        else:
            health_status["status"] = "degraded"
            health_status["components"]["redis"] = {
                "status": "degraded",
                "latency_ms": redis_latency_ms,
            }
    except (RedisError, Exception):
        health_status["status"] = "degraded"
        health_status["components"]["redis"] = {"status": "error", "error": "Redis connection failed"}

    # 3. Check Storage & Uploads
    if current_app.config.get("DISABLE_FILE_UPLOADS", False):
        health_status["components"]["storage"] = {"status": "disabled", "uploads": "disabled"}
    else:
        health_status["components"]["storage"] = {
            "status": "local_filesystem",
            "folder": current_app.config.get("UPLOAD_FOLDER", "static/uploads"),
        }

    # 4. Background RQ Worker Liveness & Live Transactional Outbox Health
    outbox_info = _collect_outbox_health(db_connected=db_connected)
    rq_info = _collect_rq_worker_health(redis_connected=redis_connected)

    if outbox_info["status"] == "unavailable" and rq_info["status"] in ("unavailable", "error"):
        worker_status = "unavailable"
    elif outbox_info["status"] == "degraded" or rq_info["status"] in ("unavailable", "error"):
        worker_status = "degraded"
    elif (rq_info["active_workers"] or 0) > 0:
        worker_status = "healthy"
    else:
        worker_status = "idle"

    health_status["components"]["worker"] = {
        "queue": "dailydrop_tasks",
        "relay": "transactional_outbox",
        "status": worker_status,
        "active_workers": rq_info["active_workers"],
        "pending": outbox_info["pending"],
        "dead_letter": outbox_info["dead_letter"],
        "rq": rq_info,
        "outbox": outbox_info,
    }

    status_code = 200 if health_status["status"] == "healthy" else 503
    return jsonify(health_status), status_code
