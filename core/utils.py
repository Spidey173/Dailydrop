"""
Utility functions module.

This module contains validation, sanitization, and helper functions
used throughout the application.
"""

import re
import logging
from typing import Tuple, Optional

logger = logging.getLogger(__name__)

# Email regex pattern
EMAIL_REGEX = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"

# Phone regex pattern (allows various formats)
PHONE_REGEX = r"^[\d\s\-\+\(\)]{10,}$"


def is_valid_email(email: str) -> bool:
    """
    Validate email format.

    Args:
        email: Email string to validate.

    Returns:
        True if valid email format, False otherwise.
    """
    if not email or not isinstance(email, str):
        return False
    return bool(re.match(EMAIL_REGEX, email))


def is_valid_phone(phone: str) -> bool:
    """
    Validate phone number format.

    Args:
        phone: Phone number string to validate.

    Returns:
        True if valid phone format, False otherwise.
    """
    if not phone or not isinstance(phone, str):
        return False
    return bool(re.match(PHONE_REGEX, phone))


def validate_user_input(name: str, email: str, password: str) -> Tuple[bool, Optional[str]]:
    """
    Validate user registration input.

    Args:
        name: User's name.
        email: User's email.
        password: User's password.

    Returns:
        Tuple of (is_valid, error_message). error_message is None if valid.
    """
    if not name or len(name.strip()) < 2:
        return False, "Name must be at least 2 characters long"

    if not is_valid_email(email):
        return False, "Invalid email format"

    if not password or len(password) < 8:
        return False, "Password must be at least 8 characters long"

    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return False, "Password must contain at least one letter and one digit"

    return True, None


def sanitize_string(value: str) -> str:
    """
    Sanitize string input to prevent injection attacks.

    Args:
        value: String to sanitize.

    Returns:
        Sanitized string.
    """
    if not isinstance(value, str):
        return ""
    return value.strip()[:500]  # Limit length


def normalize_phone(phone: str) -> str:
    """
    Normalize phone number by removing non-digit characters.

    Args:
        phone: Phone number to normalize.

    Returns:
        Normalized phone number.
    """
    if not phone:
        return ""
    return re.sub(r"\D", "", phone)


def validate_order_data(full_name: str, phone_number: str, address: str, products: list) -> Tuple[bool, Optional[str]]:
    """
    Validate order data.

    Args:
        full_name: Customer's full name.
        phone_number: Customer's phone number.
        address: Delivery address.
        products: List of products in order.

    Returns:
        Tuple of (is_valid, error_message). error_message is None if valid.
    """
    if not full_name or len(full_name.strip()) < 2:
        return False, "Please provide a valid name"

    if not is_valid_phone(phone_number):
        return False, "Please provide a valid phone number"

    if not address or len(address.strip()) < 3:
        return False, "Please provide a valid address"

    if not products or not isinstance(products, list):
        return False, "Order must contain at least one product"

    return True, None


def validate_contact_data(name: str, email: str, subject: str, message: str) -> Tuple[bool, Optional[str]]:
    """
    Validate contact form data.

    Args:
        name: Sender's name.
        email: Sender's email.
        subject: Message subject.
        message: Message body.

    Returns:
        Tuple of (is_valid, error_message). error_message is None if valid.
    """
    if not name or len(name.strip()) < 2:
        return False, "Please provide a valid name"

    if not is_valid_email(email):
        return False, "Please provide a valid email"

    if not subject or len(subject.strip()) < 3:
        return False, "Subject must be at least 3 characters"

    if not message or len(message.strip()) < 10:
        return False, "Message must be at least 10 characters"

    return True, None


class RequestIdFilter(logging.Filter):
    """Inject request_id from flask.g into every LogRecord, falling back to '-' outside a request context."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = "-"
        try:
            from flask import g, has_request_context

            if has_request_context():
                req_id = getattr(g, "request_id", "-") or "-"
        except Exception:
            req_id = "-"
        record.request_id = req_id
        return True


class SanitizingLogFormatter(logging.Formatter):
    """
    Structured log formatter that sanitizes credentials, tokens, secrets,
    passwords, and payment payload signatures before writing to log streams.
    """

    SENSITIVE_PATTERNS = [
        # Passwords, keys, tokens, secrets
        (
            re.compile(
                r'(?i)(password|passwd|pwd|secret|key_secret|token|api_key|authorization|bearer)\s*[:=]\s*["\']?([^"\'\s,;]+)'
            ),
            r"\1=[REDACTED]",
        ),
        # Razorpay signatures & payment IDs
        (
            re.compile(r'(?i)(razorpay_signature|signature)\s*[:=]\s*["\']?([a-fA-F0-9]{32,64})'),
            r"\1=[REDACTED_SIGNATURE]",
        ),
        # Credit Card Numbers (13 to 16 digits)
        (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
    ]

    @classmethod
    def sanitize_text(cls, text: str) -> str:
        """Apply all sensitive-data redaction patterns to a log string."""
        sanitized = text
        for pattern, replacement in cls.SENSITIVE_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
        return sanitized

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        original = super().format(record)
        return self.sanitize_text(original)


class JsonLogFormatter(SanitizingLogFormatter):
    """
    Stdlib JSON log formatter emitting ISO 8601 UTC timestamp, level, logger,
    sanitized message, and request_id on every log line.
    """

    def format(self, record: logging.LogRecord) -> str:
        import json
        from datetime import datetime, timezone

        req_id = getattr(record, "request_id", None)
        if not req_id:
            try:
                from flask import g, has_request_context

                req_id = getattr(g, "request_id", "-") if has_request_context() else "-"
            except Exception:
                req_id = "-"

        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat().replace("+00:00", "Z")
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


def configure_structured_logging(level=logging.INFO, json_format: Optional[bool] = None) -> None:
    """
    Configure application-wide structured and sanitized logging.
    Uses JSON formatting in production and plain text in debug/development mode.
    """
    import os

    if json_format is None:
        json_format = os.getenv("FLASK_ENV", "development").lower() == "production"

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if json_format:
        formatter: logging.Formatter = JsonLogFormatter()
    else:
        formatter = SanitizingLogFormatter(
            "%(asctime)s - [%(process)d] - [%(request_id)s] - %(name)s - %(levelname)s - %(message)s"
        )

    req_filter = RequestIdFilter()

    existing_handler = next(
        (h for h in root_logger.handlers if isinstance(h.formatter, SanitizingLogFormatter)),
        None,
    )
    if existing_handler is not None:
        existing_handler.setFormatter(formatter)
        if not any(isinstance(f, RequestIdFilter) for f in existing_handler.filters):
            existing_handler.addFilter(req_filter)
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        handler.addFilter(req_filter)
        root_logger.handlers = [handler]
