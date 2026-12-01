"""
Daily Drop E-Commerce Application.

A Flask-based e-commerce platform for selling daily essentials and household items,
backed by high-performance Neon PostgreSQL and structured with modular Blueprints.
"""

import logging
import os
import json
import mimetypes
import re
import uuid
from typing import Tuple, Optional
from flask import Flask, g, render_template, request, redirect, url_for, flash, session
from flask_wtf.csrf import CSRFError
from werkzeug.middleware.proxy_fix import ProxyFix

# Ensure standard image MIME types are registered
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/svg+xml", ".svg")


from core.config import config_dict
from core.database import init_database, DatabaseError
from core.extensions import csrf, limiter
from blueprints import register_blueprints
from core.utils import configure_structured_logging

# Configure sanitized structured logging
configure_structured_logging()
logger = logging.getLogger(__name__)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def create_app(config_name: Optional[str] = None) -> Flask:
    """
    Application factory initializing configuration, extensions, error handlers, and blueprints.
    """
    app = Flask(__name__)

    # Mount ProxyFix to properly handle X-Forwarded-Proto, X-Forwarded-For behind reverse proxies (Vercel)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    env = config_name or os.getenv("FLASK_ENV", "development")
    config_cls = config_dict.get(env, config_dict["default"])
    app.config.from_object(config_cls)

    # Use JSON logging in production; plain text in debug/development
    configure_structured_logging(json_format=not app.debug)

    # Dynamic secure session cookie: secure only over https or when VERCEL is set, never over plain http
    class DynamicSessionInterface(app.session_interface.__class__):
        def get_cookie_secure(self, app):
            if bool(os.getenv("VERCEL")):
                return True
            explicit = app.config.get("SESSION_COOKIE_SECURE")
            if explicit is False:
                return False
            try:
                return request.is_secure
            except Exception:
                return bool(explicit)

    app.session_interface = DynamicSessionInterface()

    # Validate configuration (fails fast in production if required secrets/configs are missing)
    config_cls.validate_config(env)

    # Initialize extensions
    csrf.init_app(app)
    try:
        limiter.init_app(app)
    except Exception as limiter_err:
        logger.warning(
            f"Rate limiter failed to initialize with storage ({limiter_err}). Falling back to in-memory storage."
        )
        try:
            limiter._storage_uri = "memory://"
            limiter.init_app(app)
        except Exception:
            pass

    # Register template filters
    @app.template_filter("from_json_or_list")
    def from_json_or_list(val):
        """Custom template filter to parse JSON string into list/dict or return if already parsed."""
        if isinstance(val, (list, dict)):
            return val
        try:
            return json.loads(val)
        except Exception:
            return []

    # Register error handlers
    @app.errorhandler(404)
    def not_found_error(error) -> Tuple[str, int]:
        """Handle 404 errors."""
        logger.warning(f"404 error: {error}")
        try:
            return render_template("404.html"), 404
        except Exception:
            return (
                "<h2 style='color:#fff; background:#020805; padding:50px; text-align:center;'>404 - Page Not Found</h2>",
                404,
            )

    @app.errorhandler(500)
    def internal_error(error) -> Tuple[str, int]:
        """Handle 500 errors."""
        logger.error(f"500 error: {error}")
        try:
            return render_template("500.html"), 500
        except Exception:
            return (
                "<h2 style='color:#fff; background:#020805; padding:50px; text-align:center;'>500 - Internal Server Error</h2>",
                500,
            )

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        """Handle CSRF expiration without crashing with raw 400 Bad Request."""
        logger.warning(f"CSRF error handled: {error.description}")
        if (
            request.is_json
            or request.path.startswith("/api/")
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        ):
            return {
                "success": False,
                "message": "Security token expired or invalid. Please refresh the page and try again.",
                "error": "CSRF validation failed. Please refresh the page and try again.",
            }, 400
        flash("Your form session expired. Please try logging in again.", "error")
        return redirect(request.referrer or url_for("auth.login"))

    @app.errorhandler(429)
    def ratelimit_handler(e):
        """Handle rate limit error smoothly."""
        logger.warning(f"Rate limit exceeded: {e.description}")
        if (
            request.is_json
            or request.path.startswith("/api/")
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        ):
            return {
                "success": False,
                "message": "Too many attempts. Please wait a few seconds and try again.",
                "error": "Rate limit exceeded.",
            }, 429
        flash("Too many attempts. Please wait a few seconds and try again.", "error")
        return redirect(request.referrer or url_for("auth.login"))

    @app.before_request
    def assign_request_id():
        """Read a validated X-Request-ID from incoming headers or generate a UUID4."""
        incoming = (request.headers.get("X-Request-ID") or "").strip()
        if incoming and _REQUEST_ID_RE.match(incoming):
            g.request_id = incoming
        else:
            g.request_id = str(uuid.uuid4())

    @app.after_request
    def attach_request_id_header(response):
        """Echo the active request_id back in the X-Request-ID response header."""
        req_id = getattr(g, "request_id", None) or str(uuid.uuid4())
        response.headers["X-Request-ID"] = req_id
        return response

    @app.after_request
    def set_security_headers_and_auth_cookie(response):
        """Synchronize client-side cookie with session state and apply defensive security headers."""
        if request.path.startswith("/static/"):
            # Ultra-fast Edge CDN & Browser caching for static assets (images, css, js, fonts)
            response.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable"
            # Remove any cookie or session variation on static assets so Vercel CDN caches at the edge
            response.headers.pop("Set-Cookie", None)
            response.headers.pop("Vary", None)
            return response

        is_secure = bool(os.getenv("VERCEL")) or request.is_secure
        cookie_secure = bool(app.config.get("SESSION_COOKIE_SECURE", False) and is_secure)
        if "user_id" in session:
            response.set_cookie("is_logged_in", "true", samesite="Lax", secure=cookie_secure, path="/")
        else:
            response.set_cookie("is_logged_in", "false", samesite="Lax", secure=cookie_secure, path="/")

        # Defensive HTTP Security Headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://checkout.razorpay.com; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
            "font-src 'self' data: https://cdnjs.cloudflare.com https://fonts.gstatic.com; "
            "img-src 'self' data: https://images.unsplash.com https://*.razorpay.com; "
            "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com https://lumberjack-cx.razorpay.com; "
            "frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com; "
            "object-src 'none'; "
            "base-uri 'self'"
        )
        if not app.debug and not app.testing:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.context_processor
    def inject_global_auth():
        return {
            "is_logged_in": bool("user_id" in session),
            "current_user_name": session.get("name", ""),
            "current_user_role": session.get("user_role", ""),
        }

    # Register all modular blueprints
    register_blueprints(app)

    # Initialize database on startup
    with app.app_context():
        try:
            init_database()
            logger.info("Neon PostgreSQL Database initialized successfully")
        except DatabaseError as e:
            logger.error(f"Failed to initialize Neon PostgreSQL database: {e}")

        # Check Redis connection or report in-memory fallback
        if app.config.get("REDIS_ENABLED", False):
            try:
                from services.redis_service import RedisService

                if RedisService.is_available():
                    logger.info("Redis cache and inventory reservation connected successfully.")
                else:
                    logger.warning(
                        "Redis is enabled but unreachable; falling back gracefully to in-memory fallback cache/reservations."
                    )
            except Exception as _r_err:
                logger.warning(f"Redis check encountered error: {_r_err}; continuing with in-memory fallback.")
        else:
            logger.info("Redis is disabled; using in-memory fallback cache/reservations.")

    return app


# Default app instance for WSGI / CLI execution
try:
    app = create_app()
except Exception as _app_err:
    logger.warning(f"Default app initialization deferred: {_app_err}")
    app = None

if __name__ == "__main__":
    port = int(os.environ.get("PORT", os.environ.get("FLASK_RUN_PORT", 5000)))
    app.run(host="0.0.0.0", port=port, debug=app.config.get("DEBUG", True), threaded=True)
