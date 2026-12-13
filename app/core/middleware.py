"""
FastAPI middleware:
1. Request ID assignment & ContextVar propagation.
2. Prometheus request count, latency, and error-rate instrumentation.
3. Defensive security headers (per-request CSP nonce, HSTS in production, static caching).
"""

from __future__ import annotations

import re
import secrets
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import get_settings
from app.core.logging import set_request_id
from app.core.observability import (
    HTTP_ERRORS_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return str(path) if path else "__unmatched__"


class RequestContextAndMetricsMiddleware(BaseHTTPMiddleware):
    """Assigns validated X-Request-ID, CSP nonce, and records Prometheus HTTP metrics."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = (request.headers.get("X-Request-ID") or "").strip()
        req_id = incoming if (incoming and _REQUEST_ID_RE.match(incoming)) else str(uuid.uuid4())
        request.state.request_id = req_id
        request.state.csp_nonce = secrets.token_urlsafe(16)
        set_request_id(req_id)

        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            elapsed = time.perf_counter() - start
            path_tpl = _route_template(request)
            if not request.url.path.startswith("/static/"):
                HTTP_REQUESTS_TOTAL.labels(
                    method=request.method,
                    path_template=path_tpl,
                    status_code=str(status_code),
                ).inc()
                HTTP_REQUEST_DURATION_SECONDS.labels(
                    method=request.method,
                    path_template=path_tpl,
                ).observe(elapsed)
                if status_code >= 400:
                    HTTP_ERRORS_TOTAL.labels(
                        method=request.method,
                        path_template=path_tpl,
                        status_class=f"{status_code // 100}xx",
                    ).inc()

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

        if settings.is_production and not settings.is_debug and not settings.is_testing:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        return response
