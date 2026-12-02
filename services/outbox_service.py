"""
Transactional Outbox Service.

Implements the Transactional Outbox Pattern to guarantee 100% reliable event dispatching:
- Order and payment events are committed in the SAME atomic PostgreSQL transaction as the entity state.
- Guarantees zero lost events, zero ghost tasks, and at-least-once delivery semantics even if processes crash.
- Provides reconciliation utilities for payment webhooks and asynchronous downstream processing.
"""

import json
import logging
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


class OutboxService:
    """Manages transactional outbox events."""

    @staticmethod
    def record_event(
        cursor: Any, event_type: str, aggregate_type: str, aggregate_id: Any, payload: Dict[str, Any]
    ) -> Optional[str]:
        """
        Record an event atomically within an existing database transaction cursor.

        For REFUND_REQUIRED events, uses ON CONFLICT DO NOTHING against the partial unique
        index on (aggregate_id) so duplicate refund requests for the same payment are
        idempotently ignored.

        Args:
            cursor: Active database cursor with an open transaction.
            event_type: Name of the event (e.g., 'ORDER_CREATED', 'PAYMENT_CAPTURED').
            aggregate_type: Type of aggregate root ('order', 'payment', 'product').
            aggregate_id: Primary key / identifier of the aggregate.
            payload: Event data dictionary.

        Returns:
            Optional[str]: Generated unique event ID if a row was inserted, or None if
                a REFUND_REQUIRED row for this aggregate_id already existed.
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
                        except Exception:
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
                            WHERE status = 'PENDING'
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
                                except Exception:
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
        from core.database import get_db_connection

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE outbox_events
                        SET status = 'PROCESSED', processed_at = CURRENT_TIMESTAMP
                        WHERE event_id = %s
                        """,
                        (event_id,),
                    )
            return True
        except Exception as e:
            logger.error(f"Error marking outbox event {event_id} processed: {e}")
            return False

    @staticmethod
    def mark_failed(event_id: str, error_message: str) -> bool:
        """Record failure and increment retry counter."""
        from core.database import get_db_connection

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE outbox_events
                        SET status = CASE WHEN retry_count >= 5 THEN 'FAILED' ELSE 'PENDING' END,
                            retry_count = retry_count + 1,
                            error_message = %s
                        WHERE event_id = %s
                        """,
                        (str(error_message)[:1000], event_id),
                    )
            return True
        except Exception as e:
            logger.error(f"Error marking outbox event {event_id} failed: {e}")
            return False

    @classmethod
    def relay_events(cls, limit: int = 50) -> int:
        """
        Poll pending events and relay them to asynchronous worker tasks with atomic claims.
        Returns number of events processed.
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
                # Dispatch downstream background tasks depending on event type
                if event_type in ("ORDER_CREATED", "PAYMENT_CAPTURED"):
                    order_id = payload.get("order_id")
                    recipient_email = payload.get("email") or payload.get("phone_number")
                    recipient_name = payload.get("full_name", "Customer")
                    products = payload.get("products", [])

                    # Enqueue order receipt & notification task
                    TaskService.enqueue_order_confirmation(
                        order_id=order_id,
                        recipient_name=recipient_name,
                        recipient_email=recipient_email,
                        total_amount=payload.get("total_amount", 0),
                        payment_method=payload.get("payment_method", "COD"),
                    )

                    # Enqueue low stock inventory health checks
                    p_ids = [p.get("product_id") or p.get("id") for p in products if p.get("product_id") or p.get("id")]
                    if p_ids:
                        TaskService.enqueue_low_stock_check(p_ids)

                cls.mark_processed(event_id)
                processed_count += 1
            except Exception as e:
                logger.error(f"Error relaying outbox event {event_id}: {e}")
                cls.mark_failed(event_id, str(e))

        return processed_count
