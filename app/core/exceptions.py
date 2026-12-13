"""
Domain exception hierarchy and centralized FastAPI JSON error envelope handlers.

All API errors follow the consistent structure:
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "The requested resource was not found.",
    "request_id": "unique-request-id"
  }
}
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_request_id

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base application/domain exception mapped to a structured JSON error envelope."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "APPLICATION_ERROR",
        status_code: int = status.HTTP_400_BAD_REQUEST,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.extra = extra or {}


class ValidationError(AppError):
    def __init__(
        self, message: str, code: str = "VALIDATION_ERROR", extra: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_400_BAD_REQUEST, extra=extra)


class AuthenticationError(AppError):
    def __init__(
        self, message: str = "Authentication required.", code: str = "AUTHENTICATION_REQUIRED"
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_401_UNAUTHORIZED)


class AuthorizationError(AppError):
    def __init__(
        self,
        message: str = "You do not have permission to perform this action.",
        code: str = "FORBIDDEN",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_403_FORBIDDEN)


class NotFoundError(AppError):
    def __init__(
        self,
        message: str = "The requested resource was not found.",
        code: str = "RESOURCE_NOT_FOUND",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_404_NOT_FOUND)


class ConflictError(AppError):
    def __init__(
        self, message: str, code: str = "CONFLICT", extra: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_409_CONFLICT, extra=extra)


class InsufficientStockError(AppError):
    def __init__(self, message: str, code: str = "INSUFFICIENT_STOCK") -> None:
        super().__init__(message, code=code, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)


class PayloadTooLargeError(AppError):
    def __init__(
        self,
        message: str = "Uploaded payload exceeds the allowed size limit.",
        code: str = "PAYLOAD_TOO_LARGE",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_413_CONTENT_TOO_LARGE)


class RateLimitError(AppError):
    def __init__(
        self,
        message: str = "Too many requests. Please wait and try again.",
        code: str = "RATE_LIMIT_EXCEEDED",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_429_TOO_MANY_REQUESTS)


class ExternalServiceError(AppError):
    def __init__(
        self,
        message: str = "External service request failed.",
        code: str = "EXTERNAL_SERVICE_ERROR",
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)


class DatabaseOperationError(AppError):
    def __init__(
        self,
        message: str = "A temporary database error occurred. Please retry.",
        code: str = "DATABASE_ERROR",
        status_code: int = status.HTTP_503_SERVICE_UNAVAILABLE,
        retryable: bool = True,
    ) -> None:
        super().__init__(
            message, code=code, status_code=status_code, extra={"retryable": retryable}
        )


def build_error_payload(
    code: str,
    message: str,
    request: Optional[Request] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct the canonical JSON error envelope."""
    req_id = getattr(getattr(request, "state", None), "request_id", None) or get_request_id()
    body: Dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "request_id": req_id,
        }
    }
    if extra:
        body["error"].update(extra)
    return body


_HTTP_STATUS_CODE_MAP = {
    400: "BAD_REQUEST",
    401: "AUTHENTICATION_REQUIRED",
    403: "FORBIDDEN",
    404: "RESOURCE_NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    500: "INTERNAL_SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized exception handlers guaranteeing JSON error envelopes."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("AppError [%s]: %s", exc.code, exc.message, exc_info=True)
        else:
            logger.warning("AppError [%s]: %s", exc.code, exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                exc.code, exc.message, request=request, extra=exc.extra or None
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
        msg = first.get("msg", "Request validation failed.")
        readable = f"{loc}: {msg}" if loc else msg
        details = [
            {
                "field": ".".join(str(p) for p in err.get("loc", ()) if p != "body"),
                "message": err.get("msg", "Invalid value"),
            }
            for err in errors
        ]
        logger.warning("Validation error on %s %s: %s", request.method, request.url.path, readable)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=build_error_payload(
                "VALIDATION_ERROR",
                readable,
                request=request,
                extra={"details": details},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_STATUS_CODE_MAP.get(exc.status_code, f"HTTP_{exc.status_code}")
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(code, detail, request=request),
        )

    @app.exception_handler(IntegrityError)
    async def handle_integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning(
            "Database integrity violation on %s %s: %s", request.method, request.url.path, exc
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=build_error_payload(
                "DATABASE_INTEGRITY_ERROR",
                "The operation conflicts with existing data or database constraints.",
                request=request,
            ),
        )

    @app.exception_handler(OperationalError)
    async def handle_operational_error(request: Request, exc: OperationalError) -> JSONResponse:
        logger.error(
            "Database operational failure on %s %s", request.method, request.url.path, exc_info=True
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=build_error_payload(
                "DATABASE_UNAVAILABLE",
                "Database is temporarily unavailable. Please retry.",
                request=request,
                extra={"retryable": True},
            ),
        )

    @app.exception_handler(SQLAlchemyError)
    async def handle_sqlalchemy_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error(
            "Unexpected SQLAlchemy error on %s %s", request.method, request.url.path, exc_info=True
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(
                "DATABASE_ERROR",
                "An unexpected database error occurred.",
                request=request,
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(
                "INTERNAL_SERVER_ERROR",
                "An unexpected internal error occurred.",
                request=request,
            ),
        )
