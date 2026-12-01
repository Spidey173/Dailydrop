"""
Tests for X-Request-ID propagation, structured JSON logging, log sanitization,
and background logging without a Flask request context.
"""

import io
import json
import logging
import uuid

from app import create_app
from core.utils import JsonLogFormatter, RequestIdFilter, SanitizingLogFormatter
from tasks import send_order_confirmation_task


def test_response_includes_generated_request_id():
    """Verify responses include a generated UUID4 X-Request-ID when none is sent."""
    app = create_app("testing")
    with app.test_client() as client:
        res = client.get("/healthz")
        req_id = res.headers.get("X-Request-ID")
        assert req_id is not None
        parsed = uuid.UUID(req_id, version=4)
        assert str(parsed) == req_id


def test_valid_incoming_request_id_is_echoed():
    """Verify a valid incoming X-Request-ID is echoed back unchanged."""
    app = create_app("testing")
    incoming_id = "req_trace-123.abc_XYZ"
    with app.test_client() as client:
        res = client.get("/healthz", headers={"X-Request-ID": incoming_id})
        assert res.headers.get("X-Request-ID") == incoming_id


def test_invalid_or_overlong_request_id_is_replaced():
    """Verify invalid characters or >64 char X-Request-ID values are replaced with a UUID4."""
    app = create_app("testing")
    bad_ids = [
        "invalid id with spaces",
        "bad;header/chars!",
        "a" * 65,
    ]
    with app.test_client() as client:
        for bad_id in bad_ids:
            res = client.get("/healthz", headers={"X-Request-ID": bad_id})
            returned = res.headers.get("X-Request-ID")
            assert returned != bad_id
            parsed = uuid.UUID(returned, version=4)
            assert str(parsed) == returned


def test_request_log_line_contains_request_id_and_parses_as_json():
    """Verify logs emitted during a request include the request_id and parse with json.loads."""
    app = create_app("testing")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(RequestIdFilter())

    test_logger = logging.getLogger("dailydrop.test.request_id")
    test_logger.setLevel(logging.INFO)
    test_logger.addHandler(handler)

    @app.route("/_test_req_id_log")
    def _test_req_id_log():
        test_logger.info("Handling test request with password=SuperSecret99")
        return {"ok": True}, 200

    incoming_id = "corr-id-98765"
    try:
        with app.test_client() as client:
            res = client.get("/_test_req_id_log", headers={"X-Request-ID": incoming_id})
            assert res.status_code == 200
            assert res.headers.get("X-Request-ID") == incoming_id

        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        assert len(lines) == 1
        parsed = json.loads(lines[0])
        assert parsed["request_id"] == incoming_id
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "dailydrop.test.request_id"
        assert parsed["timestamp"].endswith("Z")
        assert "SuperSecret99" not in parsed["message"]
        assert "password=[REDACTED]" in parsed["message"]
    finally:
        test_logger.removeHandler(handler)


def test_background_logging_without_request_context_does_not_crash():
    """Verify worker/background logging outside a Flask request context succeeds with request_id='-'."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(RequestIdFilter())

    worker_logger = logging.getLogger("dailydrop.worker")
    worker_logger.setLevel(logging.INFO)
    worker_logger.addHandler(handler)

    try:
        result = send_order_confirmation_task(
            order_id=42,
            recipient_name="Background User",
            recipient_email="bg@example.com",
            total_amount=250.0,
            payment_method="COD",
        )
        assert result["status"] == "delivered"

        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        assert len(lines) >= 1
        for line in lines:
            parsed = json.loads(line)
            assert parsed["request_id"] == "-"
            assert "timestamp" in parsed
            assert "level" in parsed
            assert "logger" in parsed
            assert "message" in parsed

        # Also confirm SanitizingLogFormatter works cleanly without a request context
        plain_formatter = SanitizingLogFormatter("[%(request_id)s] %(levelname)s %(message)s")
        record = logging.LogRecord(
            name="dailydrop.outbox",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Outbox relay token=secret_abc_123",
            args=(),
            exc_info=None,
        )
        formatted = plain_formatter.format(record)
        assert "[-]" in formatted
        assert "secret_abc_123" not in formatted
        assert "token=[REDACTED]" in formatted
    finally:
        worker_logger.removeHandler(handler)
