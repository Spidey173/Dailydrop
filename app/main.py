"""
DailyDrop FastAPI Application Factory.

Configures:
- Async lifespan (SQLAlchemy 2.0 AsyncEngine, async Redis pool, async Razorpay httpx client,
  startup config validation, optional OpenTelemetry instrumentation).
- Versioned REST API under `/api/v1/` with OpenAPI (`/docs`, `/redoc`, `/openapi.json`).
- Centralized JSON error envelope (`{"error": {"code", "message", "request_id"}}`).
- Health probes (`/health/live`, `/health/ready`, `/healthz`) and Prometheus `/metrics`.
- Security headers (per-request CSP nonce, HSTS in production, X-Content-Type-Options, etc.).
- Server-rendered Jinja2 UI routes and static files mount.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import hmac
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import db_manager
from app.core.exceptions import AuthorizationError, register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextAndMetricsMiddleware, SecurityHeadersMiddleware
from app.core.observability import render_prometheus_metrics, setup_opentelemetry
from app.integrations.razorpay import razorpay_client
from app.integrations.redis import redis_manager
from app.schemas.common import HealthLiveResponse, HealthReadyResponse
from app.ui.routes import ui_router

logger = logging.getLogger(__name__)


def create_app(settings_override: Optional[Settings] = None) -> FastAPI:
    """Create and configure the DailyDrop FastAPI ASGI application."""
    cfg = settings_override or get_settings()
    configure_logging(json_format=cfg.is_production)
    cfg.validate_startup()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        logger.info("Starting %s v%s (env=%s)", cfg.APP_NAME, cfg.APP_VERSION, cfg.env)
        db_manager.init(cfg)
        await redis_manager.init(cfg)
        razorpay_client.init(cfg)
        setup_opentelemetry(application, cfg)
        yield
        await razorpay_client.close()
        await redis_manager.close()
        await db_manager.dispose()
        logger.info("Shut down %s cleanly.", cfg.APP_NAME)

    application = FastAPI(
        title=cfg.APP_NAME,
        version=cfg.APP_VERSION,
        description=(
            "Production-grade asynchronous FastAPI backend for DailyDrop quick-commerce. "
            "Features JWT + rotating refresh token auth, two-tier atomic inventory locking "
            "(Redis Lua + PostgreSQL row locks), Razorpay payments & webhooks, transactional "
            "outbox relay, and Prometheus/OpenTelemetry observability."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # 1. Centralized JSON exception handlers
    register_exception_handlers(application)

    # 2. Middleware stack (last added runs outermost)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(
        SessionMiddleware,
        secret_key=cfg.SECRET_KEY,
        https_only=cfg.SESSION_COOKIE_SECURE or cfg.is_production,
        same_site="lax",
    )
    application.add_middleware(SecurityHeadersMiddleware)
    application.add_middleware(RequestContextAndMetricsMiddleware)

    # 3. Health & Observability Endpoints
    @application.get(
        "/health/live",
        response_model=HealthLiveResponse,
        tags=["Observability"],
        summary="Liveness probe (process is running)",
    )
    async def health_live() -> HealthLiveResponse:
        return HealthLiveResponse(
            status="alive",
            service=cfg.APP_NAME,
            version=cfg.APP_VERSION,
        )

    @application.get(
        "/health/ready",
        response_model=HealthReadyResponse,
        tags=["Observability"],
        summary="Readiness probe verifying PostgreSQL and Redis connectivity",
    )
    @application.get("/healthz", response_model=HealthReadyResponse, include_in_schema=False)
    async def health_ready() -> Response:
        checks = {"database": "ok", "redis": "ok"}
        degraded: list[str] = []

        try:
            db_ok = await db_manager.health_check()
            if not db_ok:
                checks["database"] = "unavailable"
                degraded.append("database")
        except Exception:
            checks["database"] = "unavailable"
            degraded.append("database")

        redis_ok = await redis_manager.ping()
        if not redis_ok:
            checks["redis"] = "unavailable"
            degraded.append("redis")

        is_ready = len(degraded) == 0
        payload = HealthReadyResponse(
            status="ready" if is_ready else "degraded",
            service=cfg.APP_NAME,
            version=cfg.APP_VERSION,
            checks=checks,
            degraded_reasons=degraded if degraded else None,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(exclude_none=True),
        )

    @application.get(
        "/metrics",
        tags=["Observability"],
        summary="Prometheus metrics endpoint",
    )
    async def metrics_endpoint(
        request: Request,
        authorization: Optional[str] = Header(default=None),
    ) -> Response:
        required_token = (cfg.METRICS_TOKEN or "").strip()
        if required_token:
            provided = ""
            if authorization and authorization.lower().startswith("bearer "):
                provided = authorization[7:].strip()
            elif request.headers.get("X-Metrics-Token"):
                provided = request.headers["X-Metrics-Token"].strip()
            if not provided or not hmac.compare_digest(provided, required_token):
                raise AuthorizationError(
                    "Valid metrics token required.", code="METRICS_UNAUTHORIZED"
                )

        body, content_type = render_prometheus_metrics()
        return Response(content=body, media_type=content_type)

    # 4. Versioned REST API Router
    application.include_router(api_v1_router)

    # 5. Static files & server-rendered Jinja2 UI routes
    static_dir = Path("static")
    if static_dir.is_dir():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    application.include_router(ui_router)

    return application


app = create_app()
