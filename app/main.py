"""
DailyDrop FastAPI Application Factory.

Configures:
- Async lifespan (SQLAlchemy 2.0 AsyncEngine, startup config validation).
- Versioned REST API under `/api/v1/` with OpenAPI (`/docs`, `/redoc`, `/openapi.json`).
- Centralized JSON error envelope (`{"error": {"code", "message", "request_id"}}`).
- Health probes (`/health/live`, `/health/ready`, `/healthz`).
- Security headers (per-request CSP nonce, HSTS in production, X-Content-Type-Options, etc.).
- Server-rendered Jinja2 UI routes and static files mount.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import db_manager
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware, SecurityHeadersMiddleware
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
        yield
        await db_manager.dispose()
        logger.info("Shut down %s cleanly.", cfg.APP_NAME)

    application = FastAPI(
        title=cfg.APP_NAME,
        version=cfg.APP_VERSION,
        description=(
            "Asynchronous FastAPI backend for DailyDrop quick-commerce. "
            "Features JWT + Argon2id auth, atomic PostgreSQL inventory updates, "
            "Decimal server-side pricing, and idempotent Cash on Delivery checkout."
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
    application.add_middleware(RequestContextMiddleware)

    # 3. Health Endpoints
    @application.get(
        "/health/live",
        response_model=HealthLiveResponse,
        tags=["Health"],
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
        tags=["Health"],
        summary="Readiness probe verifying PostgreSQL connectivity",
    )
    @application.get("/healthz", response_model=HealthReadyResponse, include_in_schema=False)
    async def health_ready() -> Response:
        checks = {"database": "ok"}
        degraded: list[str] = []

        try:
            db_ok = await db_manager.health_check()
            if not db_ok:
                checks["database"] = "unavailable"
                degraded.append("database")
        except Exception:
            checks["database"] = "unavailable"
            degraded.append("database")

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

    # 4. Versioned REST API Router
    application.include_router(api_v1_router)

    # 5. Static files & server-rendered Jinja2 UI routes
    static_dir = Path("static")
    if static_dir.is_dir():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    application.include_router(ui_router)

    return application


app = create_app()
