"""
Transactional Outbox Relay Service.

Two-phase lease execution:
1. Phase 1: Atomically claim ready events (`FOR UPDATE SKIP LOCKED` + `locked_until` lease)
   and commit immediately so PostgreSQL row locks are released before network I/O.
2. Phase 2: Dispatch external side effects (`REFUND_REQUIRED` via idempotent Razorpay API,
   `ORDER_CREATED`/`ORDER_STATUS_UPDATED` via Redis Streams `dailydrop:order_events`).
3. Phase 3: Persist `PROCESSED` or `FAILED`/`DEAD_LETTER` state in a short transaction.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.razorpay import razorpay_client
from app.integrations.redis import redis_manager
from app.repositories.outbox_repo import MAX_OUTBOX_RETRIES, OutboxRepository

logger = logging.getLogger(__name__)

ORDER_EVENTS_STREAM = "dailydrop:order_events"


class OutboxService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = OutboxRepository(session)

    async def process_pending_events(
        self,
        *,
        batch_size: int = 20,
        max_retries: int = MAX_OUTBOX_RETRIES,
        lease_seconds: int = 300,
    ) -> Dict[str, int]:
        """Claim and dispatch a batch of outbox events using a two-phase lease."""
        events = await self.repo.claim_batch(batch_size=batch_size, lease_seconds=lease_seconds)
        stats = {"claimed": len(events), "processed": 0, "failed": 0, "dead_lettered": 0}
        if not events:
            await self.session.commit()
            return stats

        # Capture attributes before Phase 1 commit expires ORM objects and releases DB locks
        claimed_items: list[Dict[str, Any]] = [
            {
                "event_id": str(event.event_id),
                "event_type": str(event.event_type),
                "aggregate_type": str(event.aggregate_type),
                "aggregate_id": str(event.aggregate_id),
                "payload": event.payload,
                "retry_count": int(event.retry_count),
            }
            for event in events
        ]
        await self.session.commit()

        for item in claimed_items:
            event_id = str(item["event_id"])
            try:
                await self._dispatch(item)
                await self.repo.mark_processed(event_id)
                await self.session.commit()
                stats["processed"] += 1
            except Exception as exc:
                await self.session.rollback()
                logger.error(
                    "Outbox dispatch failed for event_id=%s type=%s: %s",
                    event_id,
                    item["event_type"],
                    exc,
                )
                new_status = await self.repo.mark_retry_or_dead_letter(
                    event_id,
                    current_retry_count=int(item["retry_count"]),
                    error_message=str(exc),
                    max_retries=max_retries,
                )
                await self.session.commit()
                if new_status == "DEAD_LETTER":
                    stats["dead_lettered"] += 1
                else:
                    stats["failed"] += 1

        return stats

    async def _dispatch(self, event: Dict[str, Any]) -> None:
        raw_payload = event.get("payload")
        if isinstance(raw_payload, str):
            try:
                payload: Dict[str, Any] = json.loads(raw_payload)
            except Exception:
                payload = {}
        elif isinstance(raw_payload, dict):
            payload = raw_payload
        else:
            payload = {}

        event_type = str(event["event_type"])
        aggregate_type = str(event["aggregate_type"])
        aggregate_id = str(event["aggregate_id"])
        event_id = str(event["event_id"])

        if event_type == "REFUND_REQUIRED":
            payment_id = str(payload.get("payment_id") or aggregate_id)
            amount_paise = payload.get("amount_paise")
            await razorpay_client.initiate_refund(
                payment_id=payment_id,
                amount_paise=int(amount_paise) if amount_paise is not None else None,
                notes={"reason": str(payload.get("reason", "Automated DailyDrop refund"))},
                idempotency_key=f"dd_rfnd_{payment_id}",
            )
            logger.info("Dispatched REFUND_REQUIRED for payment_id=%s", payment_id)
            return

        if event_type in {"ORDER_CREATED", "ORDER_STATUS_UPDATED"}:
            stream_id = await redis_manager.publish_stream_event(
                ORDER_EVENTS_STREAM,
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "aggregate_type": aggregate_type,
                    "aggregate_id": aggregate_id,
                    "payload": payload,
                },
            )
            logger.info(
                "Dispatched outbox event type=%s aggregate=%s:%s stream_id=%s",
                event_type,
                aggregate_type,
                aggregate_id,
                stream_id,
            )
            return

        logger.warning(
            "Unknown outbox event_type=%s (event_id=%s); marking processed.",
            event_type,
            event_id,
        )
