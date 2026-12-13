"""
FastAPI middleware:
1. Request ID assignment & ContextVar propagation.
2. Defensive security headers (per-request CSP nonce, HSTS in production, static caching).
"""

from __future__ import annotations

import re
import secrets
import uuid

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import get_settings
from app.core.logging import set_request_id

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns validated X-Request-ID and per-request CSP nonce."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = (request.headers.get("X-Request-ID") or "").strip()
        req_id = incoming if (incoming and _REQUEST_ID_RE.match(incoming)) else str(uuid.uuid4())
        request.state.request_id = req_id
        request.state.csp_nonce = secrets.token_urlsafe(16)
        set_request_id(req_id)

        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply defensive HTTP security headers and static asset cache policies."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)

        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response

        settings = get_settings()
        nonce = getattr(request.state, "csp_nonce", "")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        # Swagger UI / ReDoc need inline scripts/styles on /docs and /redoc; keep strict nonce CSP everywhere else
        if request.url.path not in ("/docs", "/redoc", "/openapi.json"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                f"script-src 'self' 'nonce-{nonce}'; "
                f"style-src 'self' 'nonce-{nonce}'; "
                "style-src-attr 'unsafe-inline'; "
                "img-src 'self' data: https:; "
                "font-src 'self' data:; "
                "connect-src 'self'; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self'; "
                "frame-ancestors 'none'"
            )

        if settings.is_production and not settings.is_debug and not settings.is_testing:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        return response
