"""
Transactional Outbox Service.

Implements the Transactional Outbox Pattern to guarantee 100% reliable event dispatching:
- Order and payment events are committed in the SAME atomic PostgreSQL transaction as the entity state.
- Guarantees zero lost events, zero ghost tasks, and at-least-once delivery semantics even if processes crash.
- Provides continuous relay execution with SKIP LOCKED claims, exponential retry backoff,
  dead-letter routing, idempotent REFUND_REQUIRED handling, and graceful shutdown.
"""

import json
import logging
import os
import signal
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2 import errors as pg_errors

logger = logging.getLogger(__name__)

_TRANSIENT_PG_ERRORS = (
    psycopg2.OperationalError,
    pg_errors.SerializationFailure,
    pg_errors.DeadlockDetected,
)

DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_MAX_RETRIES = 5
DEFAULT_RETRY_BACKOFF_BASE_SECONDS = 2.0
REFUND_IDEMPOTENCY_TTL_SECONDS = 7 * 24 * 3600  # 7 days
REFUND_LOCK_TTL_SECONDS = 300  # 5 minutes


def _get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _get_env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        return default


class OutboxService:
    """Manages transactional outbox events and continuous relay execution."""

    @staticmethod
    def record_event(
        cursor: Any, event_type: str, aggregate_type: str, aggregate_id: Any, payload: Dict[str, Any]
    ) -> Optional[str]:
        """
        Record an event atomically within an existing database transaction cursor.

        For REFUND_REQUIRED events, uses ON CONFLICT DO NOTHING against the partial unique
        index on (aggregate_id) so duplicate refund requests for the same payment are
        idempotently ignored.
        """
        event_id = f"evt_{uuid.uuid4().hex}"
        payload_json = json.dumps(payload, default=str)

        if event_type == "REFUND_REQUIRED":
            cursor.execute(
                """
                INSERT INTO outbox_events (event_id, event_type, aggregate_type, aggregate_id, payload, status)
                VALUES (%s, %s, %s, %s, %s, 'PENDING')
                ON CONFLICT (aggregate_id) WHERE event_type = 'REFUND_REQUIRED' DO NOTHING
                RETURNING event_id
                """,
                (event_id, event_type, aggregate_type, str(aggregate_id), payload_json),
            )
            inserted_row = cursor.fetchone()
            if not inserted_row:
                logger.info(
                    f"Transactional Outbox: REFUND_REQUIRED already queued for {aggregate_type} #{aggregate_id}; skipping duplicate"
                )
                return None
            logger.debug(
                f"Transactional Outbox: Recorded {event_type} for {aggregate_type} #{aggregate_id} ({event_id})"
            )
            return event_id

        cursor.execute(
            """
            INSERT INTO outbox_events (event_id, event_type, aggregate_type, aggregate_id, payload, status)
            VALUES (%s, %s, %s, %s, %s, 'PENDING')
            """,
            (event_id, event_type, aggregate_type, str(aggregate_id), payload_json),
        )
        logger.debug(f"Transactional Outbox: Recorded {event_type} for {aggregate_type} #{aggregate_id} ({event_id})")
        return event_id

    @classmethod
    def record_refund_required(
        cls,
        payment_id: str,
        razorpay_order_id: str,
        user_id: Optional[int],
        amount: float,
        reason: str,
        products: Any,
        cursor: Any = None,
    ) -> Optional[str]:
        """
        Atomically record a REFUND_REQUIRED event in the outbox so financial reconciliation
        can process the refund reliably when order persistence fails post-payment.

        Uses the caller's transaction cursor when supplied, or commits in a dedicated
        transaction whose failure propagates so callers never falsely report INITIATED.
        Returns the generated event_id when newly inserted, or None if a REFUND_REQUIRED
        row for this payment_id was already queued (idempotent success).
        """
        from core.database import get_db_connection

        payload = {
            "payment_id": payment_id,
            "razorpay_order_id": razorpay_order_id,
            "user_id": user_id,
            "amount": amount,
            "reason": reason,
            "products": products,
        }
        try:
            if cursor is not None:
                return cls.record_event(
                    cursor=cursor,
                    event_type="REFUND_REQUIRED",
                    aggregate_type="payment",
                    aggregate_id=payment_id,
                    payload=payload,
                )
            with get_db_connection() as conn:
                with conn.cursor() as tx_cursor:
                    return cls.record_event(
                        cursor=tx_cursor,
                        event_type="REFUND_REQUIRED",
                        aggregate_type="payment",
                        aggregate_id=payment_id,
                        payload=payload,
                    )
        except Exception as outbox_err:
            logger.error(
                f"CRITICAL: Failed to persist REFUND_REQUIRED outbox event for Razorpay payment {payment_id} "
                f"(order {razorpay_order_id}): {outbox_err}"
            )
            raise

    @staticmethod
    def fetch_pending_events(limit: int = 50) -> List[Dict[str, Any]]:
        """Fetch unhandled outbox events ready for dispatch (read-only inspection)."""
        from core.database import get_db_connection
        from psycopg2.extras import RealDictCursor

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT * FROM outbox_events
                    WHERE status = 'PENDING'
                      AND (next_retry_at IS NULL OR next_retry_at <= CURRENT_TIMESTAMP)
                    ORDER BY created_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (limit,),
                )
                rows = cursor.fetchall()
                events = []
                for row in rows:
                    ev = dict(row)
                    if isinstance(ev.get("payload"), str):
                        try:
                            ev["payload"] = json.loads(ev["payload"])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    events.append(ev)
                return events

    @classmethod
    def claim_pending_events(
        cls,
        limit: int = 50,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.05,
    ) -> List[Dict[str, Any]]:
        """
        Atomically claim pending outbox events for execution by transitioning status
        to 'IN_PROGRESS' within the SAME database transaction before row locks are released.
        Uses PostgreSQL FOR UPDATE SKIP LOCKED exclusively (never falls back to an unlocked query).
        Retries the same locked query with bounded backoff on transient psycopg2 errors.
        """
        from core.database import DatabaseError, get_db_connection
        from psycopg2.extras import RealDictCursor

        for attempt in range(1, max_attempts + 1):
            try:
                with get_db_connection() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                        cursor.execute(
                            """
                            SELECT * FROM outbox_events
                            WHERE (status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= CURRENT_TIMESTAMP))
                               OR (status = 'IN_PROGRESS' AND claimed_at < NOW() - INTERVAL '10 minutes')
                            ORDER BY created_at ASC
                            LIMIT %s
                            FOR UPDATE SKIP LOCKED
                            """,
                            (limit,),
                        )
                        rows = cursor.fetchall()
                        if not rows:
                            return []

                        event_ids = [r["event_id"] if isinstance(r, dict) else r[1] for r in rows]
                        format_strings = ",".join(["%s"] * len(event_ids))
                        cursor.execute(
                            f"""
                            UPDATE outbox_events
                            SET status = 'IN_PROGRESS', claimed_at = CURRENT_TIMESTAMP
                            WHERE event_id IN ({format_strings})
                            """,
                            tuple(event_ids),
                        )

                        events = []
                        for row in rows:
                            ev = dict(row)
                            if isinstance(ev.get("payload"), str):
                                try:
                                    ev["payload"] = json.loads(ev["payload"])
                                except (json.JSONDecodeError, TypeError):
                                    pass
                            events.append(ev)
                        return events
            except _TRANSIENT_PG_ERRORS as exc:
                if attempt >= max_attempts:
                    logger.error(f"Transient PostgreSQL error claiming outbox events after {attempt} attempts: {exc}")
                    raise
                delay = backoff_base_seconds * (2 ** (attempt - 1))
                logger.warning(
                    f"Transient PostgreSQL error claiming outbox events (attempt {attempt}/{max_attempts}); "
                    f"retrying locked query in {delay:.2f}s: {exc}"
                )
                time.sleep(delay)
            except DatabaseError as exc:
                if isinstance(exc.__cause__, _TRANSIENT_PG_ERRORS) and attempt < max_attempts:
                    delay = backoff_base_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        f"Transient database error claiming outbox events (attempt {attempt}/{max_attempts}); "
                        f"retrying locked query in {delay:.2f}s: {exc}"
                    )
                    time.sleep(delay)
                    continue
                logger.error(f"Database error claiming outbox events: {exc}")
                raise
        return []

    @staticmethod
    def mark_processed(event_id: str) -> bool:
        """Mark an outbox event as successfully processed/relayed."""
        from core.database import DatabaseError, get_db_connection

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE outbox_events
                        SET status = 'PROCESSED',
                            processed_at = CURRENT_TIMESTAMP,
                            next_retry_at = NULL
                        WHERE event_id = %s
                        """,
                        (event_id,),
                    )
            return True
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error marking outbox event {event_id} processed: {e}", exc_info=True)
            return False

    @staticmethod
    def mark_failed(
        event_id: str,
        error_message: str,
        max_retries: Optional[int] = None,
        backoff_base_seconds: Optional[float] = None,
    ) -> bool:
        """
        Record per-event failure, increment retry_count, schedule exponential backoff,
        and transition to DEAD_LETTER once retry_count reaches max_retries.
        """
        from core.database import DatabaseError, get_db_connection

        effective_max = (
            max_retries if max_retries is not None else _get_env_int("OUTBOX_MAX_RETRIES", DEFAULT_MAX_RETRIES)
        )
        effective_backoff = (
            backoff_base_seconds
            if backoff_base_seconds is not None
            else _get_env_float("OUTBOX_RETRY_BACKOFF_BASE_SECONDS", DEFAULT_RETRY_BACKOFF_BASE_SECONDS)
        )

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE outbox_events
                        SET retry_count = retry_count + 1,
                            status = CASE
                                WHEN retry_count + 1 >= %s THEN 'DEAD_LETTER'
                                ELSE 'PENDING'
                            END,
                            next_retry_at = CASE
                                WHEN retry_count + 1 >= %s THEN NULL
                                ELSE CURRENT_TIMESTAMP + (
                                    (%s * POWER(2, retry_count)) * INTERVAL '1 second'
                                )
                            END,
                            error_message = %s
                        WHERE event_id = %s
                        RETURNING status, retry_count
                        """,
                        (effective_max, effective_max, effective_backoff, str(error_message)[:1000], event_id),
                    )
                    updated = cursor.fetchone()
                    if updated:
                        new_status = updated[0] if not isinstance(updated, dict) else updated["status"]
                        new_retries = updated[1] if not isinstance(updated, dict) else updated["retry_count"]
                        if new_status == "DEAD_LETTER":
                            logger.error(
                                "Outbox event %s moved to DEAD_LETTER after %s failed attempts: %s",
                                event_id,
                                new_retries,
                                error_message,
                            )
                        else:
                            logger.warning(
                                "Outbox event %s scheduled for retry #%s with backoff: %s",
                                event_id,
                                new_retries,
                                error_message,
                            )
            return True
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error marking outbox event {event_id} failed: {e}", exc_info=True)
            return False

    @staticmethod
    def mark_dead_letter(event_id: str, error_message: str) -> bool:
        """Immediately transition an unrecoverable or unknown event to DEAD_LETTER."""
        from core.database import DatabaseError, get_db_connection

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE outbox_events
                        SET status = 'DEAD_LETTER',
                            next_retry_at = NULL,
                            error_message = %s
                        WHERE event_id = %s
                        """,
                        (str(error_message)[:1000], event_id),
                    )
            return True
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error moving outbox event {event_id} to DEAD_LETTER: {e}", exc_info=True)
            return False

    @classmethod
    def _handle_refund_required(cls, event: Dict[str, Any]) -> None:
        """
        Route a REFUND_REQUIRED outbox event to the payment refund path idempotently.

        Idempotency is keyed on payment_id / order_id / aggregate_id (falling back to event_id)
        so duplicate or replayed REFUND_REQUIRED events never trigger more than one refund.
        """
        from services.payment_service import PaymentService
        from services.redis_service import RedisService

        event_id = event["event_id"]
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}

        payment_id = payload.get("payment_id") or event.get("aggregate_id")
        order_id = payload.get("order_id") or payload.get("razorpay_order_id")
        amount = payload.get("amount")
        reason = payload.get("reason") or "Automated outbox refund"

        idempotency_subject = str(payment_id or order_id or event_id)
        done_key = f"outbox:refund:done:{idempotency_subject}"
        lock_key = f"outbox:refund:lock:{idempotency_subject}"

        redis_client = RedisService.get_client()
        if redis_client is not None:
            if redis_client.get(done_key):
                logger.info(
                    "REFUND_REQUIRED idempotent skip: refund already completed for %s (event=%s)",
                    idempotency_subject,
                    event_id,
                )
                return
            acquired = redis_client.set(lock_key, event_id, nx=True, ex=REFUND_LOCK_TTL_SECONDS)
            if not acquired:
                if redis_client.get(done_key):
                    logger.info(
                        "REFUND_REQUIRED idempotent skip: refund completed concurrently for %s (event=%s)",
                        idempotency_subject,
                        event_id,
                    )
                    return
                raise RuntimeError(f"Refund already in progress for {idempotency_subject}")

        try:
            logger.info(
                "Relaying REFUND_REQUIRED event %s for payment=%s order=%s amount=%s reason=%s",
                event_id,
                payment_id,
                order_id,
                amount,
                reason,
            )
            success, message, _ = PaymentService.initiate_refund(
                payment_id=str(payment_id),
                amount_rupees=amount,
                reason=reason,
                idempotency_key=idempotency_subject,
            )
            if not success:
                raise RuntimeError(f"Refund failed for {idempotency_subject}: {message}")

            if redis_client is not None:
                redis_client.set(done_key, event_id, ex=REFUND_IDEMPOTENCY_TTL_SECONDS)
            logger.info(
                "REFUND_REQUIRED processed successfully for %s (event=%s): %s",
                idempotency_subject,
                event_id,
                message,
            )
        finally:
            if redis_client is not None:
                from redis.exceptions import RedisError

                try:
                    redis_client.delete(lock_key)
                except RedisError as lock_err:
                    logger.warning("Failed to release refund lock %s: %s", lock_key, lock_err)

    @classmethod
    def relay_events(
        cls,
        limit: int = 50,
        max_retries: Optional[int] = None,
        backoff_base_seconds: Optional[float] = None,
    ) -> int:
        """
        Poll pending events and relay them to downstream handlers with atomic SKIP LOCKED claims.
        Returns number of events successfully processed.
        """
        events = cls.claim_pending_events(limit=limit)
        if not events:
            return 0

        from services.task_service import TaskService

        processed_count = 0
        for ev in events:
            event_id = ev["event_id"]
            event_type = ev["event_type"]
            payload = ev.get("payload", {})

            try:
                if event_type in ("ORDER_CREATED", "PAYMENT_CAPTURED"):
                    order_id = payload.get("order_id")
                    recipient_email = payload.get("email")
                    if not recipient_email and payload.get("user_id") is not None:
                        try:
                            from core.database import DatabaseError
                            from repositories.user_repository import get_user_by_id

                            user = get_user_by_id(int(payload["user_id"]))
                            if user and user.get("email"):
                                recipient_email = user["email"]
                        except (ValueError, TypeError, DatabaseError) as user_err:
                            logger.warning("Could not resolve customer email for order %s: %s", order_id, user_err)
                    if not recipient_email:
                        recipient_email = payload.get("phone_number")
                    recipient_name = payload.get("full_name", "Customer")
                    products = payload.get("products", [])

                    enqueued = TaskService.enqueue_order_confirmation(
                        order_id=order_id,
                        recipient_name=recipient_name,
                        recipient_email=recipient_email,
                        total_amount=payload.get("total_amount", 0),
                        payment_method=payload.get("payment_method", "COD"),
                    )
                    if not enqueued:
                        raise RuntimeError(f"Failed to enqueue order confirmation for order {order_id}")

                    p_ids: List[int] = []
                    for p in products:
                        if isinstance(p, dict):
                            raw_pid = p.get("product_id") or p.get("id")
                            if raw_pid is not None:
                                p_ids.append(int(raw_pid))
                    if p_ids:
                        TaskService.enqueue_low_stock_check(p_ids)

                elif event_type == "PAYMENT_CONFIRMED":
                    logger.info(
                        "Relayed PAYMENT_CONFIRMED event %s for order=%s payment=%s",
                        event_id,
                        payload.get("order_id"),
                        payload.get("payment_id"),
                    )

                elif event_type == "REFUND_REQUIRED":
                    cls._handle_refund_required(ev)

                else:
                    error_msg = f"Unknown outbox event type '{event_type}' for event {event_id}"
                    logger.error("%s; routing directly to DEAD_LETTER", error_msg)
                    cls.mark_dead_letter(event_id, error_msg)
                    continue

                cls.mark_processed(event_id)
                processed_count += 1
            except Exception as e:
                logger.error(f"Error relaying outbox event {event_id} ({event_type}): {e}", exc_info=True)
                cls.mark_failed(
                    event_id,
                    str(e),
                    max_retries=max_retries,
                    backoff_base_seconds=backoff_base_seconds,
                )

        return processed_count

    @classmethod
    def run_relay_loop(
        cls,
        poll_interval: Optional[float] = None,
        batch_size: int = 50,
        stop_event: Optional[threading.Event] = None,
        max_cycles: Optional[int] = None,
    ) -> int:
        """
        Continuously poll and relay outbox events until stop_event is set (or SIGTERM/SIGINT).
        Finishes the current batch cleanly before exiting. Returns total events processed.
        """
        interval = (
            poll_interval
            if poll_interval is not None
            else _get_env_float("OUTBOX_POLL_INTERVAL_SECONDS", DEFAULT_POLL_INTERVAL_SECONDS)
        )
        shutdown_event = stop_event or threading.Event()

        if stop_event is None and threading.current_thread() is threading.main_thread():

            def _handle_shutdown(signum, _frame):
                logger.info("Outbox relay received signal %s; shutting down gracefully...", signum)
                shutdown_event.set()

            signal.signal(signal.SIGTERM, _handle_shutdown)
            signal.signal(signal.SIGINT, _handle_shutdown)

        logger.info(
            "Starting DailyDrop outbox relay loop (poll_interval=%.2fs, batch_size=%d)",
            interval,
            batch_size,
        )

        total_processed = 0
        cycles = 0
        while not shutdown_event.is_set():
            try:
                count = cls.relay_events(limit=batch_size)
                total_processed += count
            except Exception as exc:
                logger.error("Unexpected error in outbox relay cycle: %s", exc, exc_info=True)
                count = 0

            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break

            # If a full batch was processed, poll immediately; otherwise wait poll_interval
            if count < batch_size:
                shutdown_event.wait(timeout=interval)

        logger.info("Outbox relay loop stopped cleanly (total_processed=%d)", total_processed)
        return total_processed
