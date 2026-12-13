"""Async SQLAlchemy 2.0 repository for Transactional Outbox events."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import desc, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent

MAX_OUTBOX_RETRIES = 5


class OutboxRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue_event(
        self,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: Dict[str, Any],
        event_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Insert an outbox event within the caller's active database transaction.
        Preserves idempotent ON CONFLICT DO NOTHING semantics (especially for
        REFUND_REQUIRED via uq_outbox_refund_required_aggregate_id).
        Returns the event_id if inserted, or None if deduplicated.
        """
        eid = event_id or str(uuid.uuid4())
        serialized_payload = (
            payload if isinstance(payload, str) else json.dumps(payload, default=str)
        )
        stmt = (
            pg_insert(OutboxEvent)
            .values(
                event_id=eid,
                event_type=event_type,
                aggregate_type=aggregate_type,
                aggregate_id=str(aggregate_id),
                payload=serialized_payload,
                status="PENDING",
                retry_count=0,
            )
            .on_conflict_do_nothing()
            .returning(OutboxEvent.event_id)
        )
        result = await self.session.execute(stmt)
        row = result.fetchone()
        return str(row[0]) if row is not None else None

    async def claim_batch(
        self, batch_size: int = 20, *, lease_seconds: int = 300
    ) -> List[OutboxEvent]:
        """
        Atomically claim a batch of ready PENDING/FAILED or expired-lease PROCESSING events
        using FOR UPDATE SKIP LOCKED and set an explicit `locked_until` lease timestamp.
        Callers should commit immediately after claiming so row locks are released
        before executing external HTTP/network I/O.
        """
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        locked_until = now + timedelta(seconds=max(10, int(lease_seconds)))
        stale_cutoff = now - timedelta(seconds=max(10, int(lease_seconds)))

        result = await self.session.execute(
            text(
                """
                WITH candidate AS (
                    SELECT id
                    FROM outbox_events
                    WHERE (
                        status IN ('PENDING', 'FAILED')
                        AND (next_retry_at IS NULL OR next_retry_at <= :now)
                    ) OR (
                        status = 'PROCESSING'
                        AND (
                            (locked_until IS NOT NULL AND locked_until <= :now)
                            OR (locked_until IS NULL AND claimed_at IS NOT NULL AND claimed_at <= :stale_cutoff)
                        )
                    )
                    ORDER BY created_at ASC, id ASC
                    LIMIT :batch_size
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE outbox_events o
                SET status = 'PROCESSING',
                    claimed_at = :now,
                    locked_until = :locked_until
                FROM candidate c
                WHERE o.id = c.id
                RETURNING o.id
                """
            ),
            {
                "now": now,
                "locked_until": locked_until,
                "stale_cutoff": stale_cutoff,
                "batch_size": int(batch_size),
            },
        )
        claimed_ids = [int(r[0]) for r in result.fetchall()]
        if not claimed_ids:
            return []

        events_res = await self.session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.id.in_(claimed_ids))
            .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
        )
        return list(events_res.scalars().all())

    async def mark_processed(self, event_id: str) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        await self.session.execute(
            text(
                "UPDATE outbox_events "
                "SET status = 'PROCESSED', processed_at = :now, "
                "    locked_until = NULL, error_message = NULL "
                "WHERE event_id = :eid"
            ),
            {"now": now, "eid": event_id},
        )
        await self.session.flush()

    async def mark_retry_or_dead_letter(
        self,
        event_id: str,
        *,
        current_retry_count: int,
        error_message: str,
        max_retries: int = MAX_OUTBOX_RETRIES,
    ) -> str:
        """
        Increment retry count with exponential backoff (2^retry * 30s), or transition
        to DEAD_LETTER once max_retries is exhausted.
        """
        next_retries = int(current_retry_count) + 1
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        if next_retries >= max_retries:
            new_status = "DEAD_LETTER"
            next_retry_at = None
        else:
            new_status = "FAILED"
            backoff_seconds = min(3600, (2**next_retries) * 30)
            next_retry_at = now + timedelta(seconds=backoff_seconds)

        await self.session.execute(
            text(
                "UPDATE outbox_events "
                "SET status = :status, retry_count = :retries, "
                "    error_message = :err, next_retry_at = :next_retry, "
                "    locked_until = NULL "
                "WHERE event_id = :eid"
            ),
            {
                "status": new_status,
                "retries": next_retries,
                "err": error_message[:1000],
                "next_retry": next_retry_at,
                "eid": event_id,
            },
        )
        await self.session.flush()
        return new_status

    async def list_recent(
        self, *, limit: int = 50, status: Optional[str] = None
    ) -> List[OutboxEvent]:
        stmt = select(OutboxEvent)
        if status:
            stmt = stmt.where(OutboxEvent.status == status)
        result = await self.session.execute(
            stmt.order_by(desc(OutboxEvent.created_at), desc(OutboxEvent.id)).limit(limit)
        )
        return list(result.scalars().all())

    async def count_by_status(self) -> Dict[str, int]:
        result = await self.session.execute(
            select(OutboxEvent.status, func.count(OutboxEvent.id)).group_by(OutboxEvent.status)
        )
        return {str(row[0]): int(row[1]) for row in result.fetchall()}
