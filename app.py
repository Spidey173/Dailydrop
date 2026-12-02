"""
Daily Drop E-Commerce Application.

A Flask-based e-commerce platform for selling daily essentials and household items,
backed by PostgreSQL and structured with modular Blueprints.
"""

import logging
import os
import json
import mimetypes
import re
import secrets
import uuid
from typing import Tuple, Optional
from flask import Flask, g, render_template, request, redirect, url_for, flash, session
from flask_wtf.csrf import CSRFError

# Ensure standard image MIME types are registered
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/svg+xml", ".svg")


from core.config import config_dict
from core.database import init_database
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

    env = config_name or os.getenv("FLASK_ENV", "development")
    config_cls = config_dict.get(env, config_dict["default"])
    app.config.from_object(config_cls)

    # Use JSON logging in production; plain text in debug/development
    configure_structured_logging(json_format=not app.debug)

    # Validate configuration (fails fast in production if required secrets/configs are missing)
    config_cls.validate_config(env)

    # Initialize extensions (rate limiter uses Redis outside testing and fails fast if unavailable)
    csrf.init_app(app)
    limiter.init_app(app)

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

    @app.errorhandler(413)
    def request_entity_too_large(e):
        """Handle oversized file uploads exceeding MAX_CONTENT_LENGTH / MAX_FILE_SIZE."""
        max_mb = max(1, int(app.config.get("MAX_FILE_SIZE", 5 * 1024 * 1024)) // (1024 * 1024))
        msg = f"Uploaded file is too large. Maximum allowed size is {max_mb} MB."
        logger.warning(f"413 Request Entity Too Large: {e}")
        return {"success": False, "error": msg, "message": msg}, 413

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
        """Read a validated X-Request-ID from incoming headers or generate a UUID4, and generate a CSP nonce."""
        incoming = (request.headers.get("X-Request-ID") or "").strip()
        if incoming and _REQUEST_ID_RE.match(incoming):
            g.request_id = incoming
        else:
            g.request_id = str(uuid.uuid4())
        g.csp_nonce = secrets.token_urlsafe(16)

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
            # Browser caching for static assets (images, css, js, fonts)
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            response.headers.pop("Set-Cookie", None)
            response.headers.pop("Vary", None)
            return response

        cookie_secure = bool(app.config.get("SESSION_COOKIE_SECURE", False))
        if "user_id" in session:
            response.set_cookie("is_logged_in", "true", samesite="Lax", secure=cookie_secure, path="/")
        else:
            response.set_cookie("is_logged_in", "false", samesite="Lax", secure=cookie_secure, path="/")

        # Defensive HTTP Security Headers
        nonce = getattr(g, "csp_nonce", "")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}' https://checkout.razorpay.com; "
            f"style-src 'self' 'nonce-{nonce}'; "
            "style-src-attr 'unsafe-inline'; "
            "img-src 'self' data: https:; "
            "font-src 'self' data:; "
            "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com https://lumberjack-cx.razorpay.com; "
            "frame-src https://api.razorpay.com https://checkout.razorpay.com; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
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
            "csp_nonce": getattr(g, "csp_nonce", ""),
        }

    # Register all modular blueprints
    register_blueprints(app)

    # Initialize database and verify Redis on startup (skipped in testing; conftest wires Testcontainers)
    if not app.testing:
        with app.app_context():
            init_database()
            logger.info("PostgreSQL database initialized successfully")

            from services.redis_service import RedisService

            if RedisService.is_available():
                logger.info("Redis cache and inventory reservation connected successfully.")
            else:
                raise RuntimeError("Redis is required for DailyDrop but is unreachable. Check REDIS_URL.")

    return app


# Default app instance for Gunicorn / CLI execution (fails fast on misconfiguration)
app = create_app()

if __name__ == "__main__":
    host = os.environ.get("FLASK_RUN_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", os.environ.get("FLASK_RUN_PORT", 5000)))
    app.run(host=host, port=port, debug=app.config.get("DEBUG", True), threaded=True)
