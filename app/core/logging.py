"""
Structured, sanitized logging with async ContextVar request_id propagation.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
from typing import Optional

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")


def set_request_id(req_id: str) -> None:
    request_id_ctx.set(req_id or "-")


def get_request_id() -> str:
    return request_id_ctx.get()


class RequestIdFilter(logging.Filter):
    """Attach active request_id from ContextVar to every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        return True


class SanitizingLogFormatter(logging.Formatter):
    """Sanitize passwords, tokens, secrets, signatures, and card numbers before emitting logs."""

    SENSITIVE_PATTERNS = [
        (
            re.compile(
                r'(?i)(password|passwd|pwd|secret|key_secret|token|api_key|authorization|bearer)\s*[:=]\s*["\']?([^"\'\s,;]+)'
            ),
            r"\1=[REDACTED]",
        ),
        (
            re.compile(r'(?i)(razorpay_signature|signature)\s*[:=]\s*["\']?([a-fA-F0-9]{32,64})'),
            r"\1=[REDACTED_SIGNATURE]",
        ),
        (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
    ]

    @classmethod
    def sanitize_text(cls, text: str) -> str:
        sanitized = text
        for pattern, replacement in cls.SENSITIVE_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
        return sanitized

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_ctx.get()
        original = super().format(record)
        return self.sanitize_text(original)


class JsonLogFormatter(SanitizingLogFormatter):
    """Emit structured JSON logs with ISO 8601 UTC timestamp, level, logger, and request_id."""

    def format(self, record: logging.LogRecord) -> str:
        req_id = getattr(record, "request_id", None) or request_id_ctx.get()
        timestamp = (
            datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
        message = self.sanitize_text(record.getMessage())

        payload = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": message,
            "request_id": req_id,
        }
        if record.exc_info:
            payload["exception"] = self.sanitize_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: int = logging.INFO, json_format: Optional[bool] = None) -> None:
    """Configure root logger with request_id propagation and secret redaction."""
    if json_format is None:
        from app.core.config import get_settings

        json_format = get_settings().is_production

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    formatter: logging.Formatter = (
        JsonLogFormatter()
        if json_format
        else SanitizingLogFormatter(
            "%(asctime)s - [%(process)d] - [%(request_id)s] - %(name)s - %(levelname)s - %(message)s"
        )
    )
    req_filter = RequestIdFilter()

    existing = next(
        (h for h in root_logger.handlers if isinstance(h.formatter, SanitizingLogFormatter)), None
    )
    if existing is not None:
        existing.setFormatter(formatter)
        if not any(isinstance(f, RequestIdFilter) for f in existing.filters):
            existing.addFilter(req_filter)
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        handler.addFilter(req_filter)
        root_logger.handlers = [handler]
