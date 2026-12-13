"""
Observability module: Prometheus metrics and optional OpenTelemetry instrumentation.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# Prometheus Metrics
HTTP_REQUESTS_TOTAL = Counter(
    "dailydrop_http_requests_total",
    "Total HTTP requests processed by DailyDrop API",
    ["method", "path_template", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "dailydrop_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "path_template"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

HTTP_ERRORS_TOTAL = Counter(
    "dailydrop_http_errors_total",
    "Total HTTP 4xx and 5xx error responses",
    ["method", "path_template", "status_class"],
)

ORDERS_CREATED_TOTAL = Counter(
    "dailydrop_orders_created_total",
    "Total customer orders created",
    ["payment_method"],
)

PAYMENTS_VERIFIED_TOTAL = Counter(
    "dailydrop_payments_verified_total",
    "Total Razorpay payment verifications by outcome",
    ["outcome"],
)

DB_POOL_CHECKED_OUT = Gauge(
    "dailydrop_db_pool_checked_out",
    "Number of SQLAlchemy pool connections currently checked out",
)

DB_POOL_SIZE = Gauge(
    "dailydrop_db_pool_size",
    "Configured SQLAlchemy connection pool size",
)


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Serialize current Prometheus metrics payload and content type."""
    return generate_latest(), CONTENT_TYPE_LATEST


def setup_opentelemetry(app: FastAPI, settings: Optional[Settings] = None) -> bool:
    """
    Optionally enable OpenTelemetry tracing for FastAPI, HTTPX, and SQLAlchemy.
    Disabled by default in local dev so no collector is required.
    """
    cfg = settings or get_settings()
    if not cfg.OTEL_ENABLED:
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

        resource = Resource.create({"service.name": cfg.OTEL_SERVICE_NAME})
        provider = TracerProvider(resource=resource)
        if cfg.OTEL_EXPORTER_OTLP_ENDPOINT:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                    OTLPSpanExporter,
                )

                exporter = OTLPSpanExporter(endpoint=cfg.OTEL_EXPORTER_OTLP_ENDPOINT)
            except Exception:
                exporter = ConsoleSpanExporter()
        else:
            exporter = ConsoleSpanExporter()
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)

        FastAPIInstrumentor.instrument_app(app)
        HTTPXClientInstrumentor().instrument()
        logger.info(
            "OpenTelemetry instrumentation enabled for service '%s'.", cfg.OTEL_SERVICE_NAME
        )
        return True
    except Exception as exc:
        logger.warning("OpenTelemetry instrumentation could not be initialized: %s", exc)
        return False
