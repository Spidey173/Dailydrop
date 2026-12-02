"""
Tests for the Transactional Outbox Relay (Task 4):
1. Successful relay of ORDER_CREATED event.
2. Retry with backoff then success.
3. Dead-letter transition after max retries.
4. REFUND_REQUIRED routed to refund path and handled exactly once (idempotent).
5. Unknown event types fail loudly into DEAD_LETTER (never silently skipped).
6. Two relays running concurrently without double-processing.
7. Graceful shutdown of continuous relay loop.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from psycopg2.extras import RealDictCursor

from core.database import get_db_connection
from services.outbox_service import OutboxService


def _fetch_event(event_id: str):
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM outbox_events WHERE event_id = %s", (event_id,))
            return dict(cur.fetchone())


def _record(event_type: str, aggregate_type: str, aggregate_id: str, payload: dict) -> str:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            return OutboxService.record_event(cur, event_type, aggregate_type, aggregate_id, payload)


def test_outbox_relay_successful_dispatch():
    """A pending ORDER_CREATED event is claimed, dispatched, and marked PROCESSED."""
    event_id = _record(
        "ORDER_CREATED",
        "order",
        "101",
        {
            "order_id": 101,
            "email": "buyer@example.com",
            "full_name": "Buyer One",
            "total_amount": 250.0,
            "payment_method": "COD",
            "products": [{"product_id": 1, "quantity": 2}],
        },
    )

    with (
        patch("services.task_service.TaskService.enqueue_order_confirmation", return_value=True) as mock_confirm,
        patch("services.task_service.TaskService.enqueue_low_stock_check", return_value=True) as mock_stock,
    ):
        processed = OutboxService.relay_events(limit=10)

    assert processed == 1
    mock_confirm.assert_called_once()
    mock_stock.assert_called_once_with([1])

    row = _fetch_event(event_id)
    assert row["status"] == "PROCESSED"
    assert row["processed_at"] is not None
    assert row["retry_count"] == 0


def test_outbox_relay_retry_with_backoff_then_success():
    """A failing event increments retry_count, waits out backoff, then succeeds on retry."""
    event_id = _record(
        "ORDER_CREATED",
        "order",
        "202",
        {"order_id": 202, "email": "retry@example.com", "full_name": "Retry User", "total_amount": 100.0},
    )

    # First attempt fails -> PENDING with retry_count=1 and future next_retry_at
    with patch(
        "services.task_service.TaskService.enqueue_order_confirmation",
        side_effect=RuntimeError("Transient broker outage"),
    ):
        processed = OutboxService.relay_events(limit=10, max_retries=3, backoff_base_seconds=60.0)

    assert processed == 0
    row = _fetch_event(event_id)
    assert row["status"] == "PENDING"
    assert row["retry_count"] == 1
    assert row["next_retry_at"] is not None
    assert "Transient broker outage" in row["error_message"]

    # Immediate poll respects backoff window (does not claim yet)
    assert OutboxService.relay_events(limit=10) == 0

    # Simulate backoff elapsed
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE outbox_events SET next_retry_at = CURRENT_TIMESTAMP - INTERVAL '1 second' WHERE event_id = %s",
                (event_id,),
            )

    # Second attempt succeeds
    with patch("services.task_service.TaskService.enqueue_order_confirmation", return_value=True) as mock_confirm:
        processed_retry = OutboxService.relay_events(limit=10, max_retries=3, backoff_base_seconds=60.0)

    assert processed_retry == 1
    mock_confirm.assert_called_once()
    final_row = _fetch_event(event_id)
    assert final_row["status"] == "PROCESSED"
    assert final_row["retry_count"] == 1


def test_outbox_relay_dead_letter_after_max_retries():
    """An event that fails N times moves to DEAD_LETTER and is never claimed again."""
    event_id = _record(
        "ORDER_CREATED",
        "order",
        "303",
        {"order_id": 303, "email": "dlq@example.com", "full_name": "DLQ User", "total_amount": 75.0},
    )

    max_retries = 3
    with patch(
        "services.task_service.TaskService.enqueue_order_confirmation",
        side_effect=RuntimeError("Permanent failure"),
    ):
        for attempt in range(max_retries):
            # Make immediately eligible for each retry attempt
            if attempt > 0:
                with get_db_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE outbox_events SET next_retry_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
                            "WHERE event_id = %s",
                            (event_id,),
                        )
            OutboxService.relay_events(limit=10, max_retries=max_retries, backoff_base_seconds=1.0)

    row = _fetch_event(event_id)
    assert row["status"] == "DEAD_LETTER"
    assert row["retry_count"] == max_retries
    assert "Permanent failure" in row["error_message"]

    # Dead-lettered event is never claimed again
    assert OutboxService.claim_pending_events(limit=10) == []


def test_outbox_relay_unknown_event_type_fails_loudly_into_dead_letter():
    """Unknown event types must never be silently skipped; they route directly to DEAD_LETTER."""
    event_id = _record("UNKNOWN_MYSTERY_EVENT", "order", "404", {"foo": "bar"})

    processed = OutboxService.relay_events(limit=10)
    assert processed == 0

    row = _fetch_event(event_id)
    assert row["status"] == "DEAD_LETTER"
    assert "UNKNOWN_MYSTERY_EVENT" in (row["error_message"] or "")


def test_outbox_relay_refund_required_handled_exactly_once():
    """REFUND_REQUIRED routes to PaymentService.initiate_refund and executes at most once per payment_id."""
    payment_id = "pay_refund_idem_001"
    event_id = _record(
        "REFUND_REQUIRED",
        "payment",
        payment_id,
        {"payment_id": payment_id, "order_id": "rzp_ord_999", "amount": 499.0, "reason": "Stock exhausted"},
    )

    with patch(
        "services.payment_service.PaymentService.initiate_refund",
        return_value=(True, "Refund initiated", {"id": "rfnd_123"}),
    ) as mock_refund:
        first_count = OutboxService.relay_events(limit=10)
        assert first_count == 1
        assert mock_refund.call_count == 1

        # Simulate a duplicate/replayed REFUND_REQUIRED event for the same payment_id
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE outbox_events SET status = 'PENDING', processed_at = NULL WHERE event_id = %s",
                    (event_id,),
                )

        second_count = OutboxService.relay_events(limit=10)
        assert second_count == 1
        # Must still have been invoked only ONCE due to idempotency key
        assert mock_refund.call_count == 1

    row = _fetch_event(event_id)
    assert row["status"] == "PROCESSED"


def test_outbox_two_concurrent_relays_no_double_processing():
    """Two relay instances running concurrently must never double-process any event."""
    total_events = 12
    for idx in range(total_events):
        _record(
            "ORDER_CREATED",
            "order",
            f"conc_{idx}",
            {"order_id": 500 + idx, "email": f"u{idx}@example.com", "full_name": f"User {idx}", "total_amount": 50.0},
        )

    processed_order_ids = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def _fake_confirm(order_id, *args, **kwargs):
        with lock:
            processed_order_ids.append(order_id)
        return True

    def _worker():
        barrier.wait()
        count = 0
        while True:
            n = OutboxService.relay_events(limit=4)
            count += n
            if n == 0:
                break
        return count

    with patch("services.task_service.TaskService.enqueue_order_confirmation", side_effect=_fake_confirm):
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            c1 = f1.result(timeout=15)
            c2 = f2.result(timeout=15)

    assert c1 + c2 == total_events
    assert len(processed_order_ids) == total_events
    assert len(set(processed_order_ids)) == total_events


def test_outbox_relay_loop_graceful_shutdown():
    """run_relay_loop exits cleanly when stop_event is signaled."""
    _record(
        "ORDER_CREATED",
        "order",
        "777",
        {"order_id": 777, "email": "loop@example.com", "full_name": "Loop User", "total_amount": 99.0},
    )
    stop_event = threading.Event()

    def _stop_soon():
        stop_event.set()

    with patch("services.task_service.TaskService.enqueue_order_confirmation", return_value=True):
        timer = threading.Timer(0.15, _stop_soon)
        timer.start()
        try:
            processed = OutboxService.run_relay_loop(poll_interval=0.05, batch_size=10, stop_event=stop_event)
        finally:
            timer.cancel()

    assert processed == 1


def test_order_create_records_customer_email_for_confirmation_relay():
    """OrderService.create_order must include customer email in ORDER_CREATED so confirmations reach SMTP/MailHog."""
    from services.auth_service import AuthService
    from services.order_service import OrderService

    _, _, user_id = AuthService.register_user("Email Relay User", "email_relay@example.com", "Password@1234")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, name, price FROM products WHERE stock >= 5 LIMIT 1")
            row = cur.fetchone()
            pid = row["product_id"] if isinstance(row, dict) else row[0]
            pname = row["name"] if isinstance(row, dict) else row[1]
            price = float(row["price"] if isinstance(row, dict) else row[2])

    total = price if price >= 500.0 else price + 30.0
    with patch("services.task_service.TaskService.enqueue_order_confirmation", return_value=True) as mock_confirm:
        ok, msg, order_id = OrderService.create_order(
            user_id=user_id,
            full_name="Email Relay User",
            phone_number="9876543210",
            address="100 MailHog Lane, Bangalore - 560001",
            products=[{"product_id": pid, "name": pname, "quantity": 1}],
            total_amount=total,
            payment_method="COD",
        )
    assert ok is True, msg
    mock_confirm.assert_called_once()
    call_kwargs = mock_confirm.call_args.kwargs
    assert call_kwargs["recipient_email"] == "email_relay@example.com"
    assert call_kwargs["order_id"] == order_id


def test_outbox_relay_refund_required_retries_and_dead_letters_loudly(caplog):
    """Failing REFUND_REQUIRED initiates exponential backoff retries and logs DEAD_LETTER after max_retries."""
    import logging

    payment_id = "pay_refund_dlq_001"
    event_id = _record(
        "REFUND_REQUIRED",
        "payment",
        payment_id,
        {
            "payment_id": payment_id,
            "razorpay_order_id": "rzp_ord_dlq_001",
            "amount": 250.0,
            "reason": "Gateway timeout",
        },
    )

    max_retries = 3
    with (
        caplog.at_level(logging.ERROR),
        patch(
            "services.payment_service.PaymentService.initiate_refund",
            return_value=(False, "Razorpay refund API error 502", None),
        ) as mock_refund,
    ):
        for attempt in range(max_retries):
            if attempt > 0:
                with get_db_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE outbox_events SET next_retry_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
                            "WHERE event_id = %s",
                            (event_id,),
                        )
            OutboxService.relay_events(limit=10, max_retries=max_retries, backoff_base_seconds=1.0)

    assert mock_refund.call_count == max_retries
    row = _fetch_event(event_id)
    assert row["status"] == "DEAD_LETTER"
    assert row["retry_count"] == max_retries
    assert "Razorpay refund API error 502" in (row["error_message"] or "")
    assert any("DEAD_LETTER" in rec.message and event_id in rec.message for rec in caplog.records)
    assert OutboxService.claim_pending_events(limit=10) == []
