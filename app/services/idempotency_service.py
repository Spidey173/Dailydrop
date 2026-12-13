"""
PostgreSQL-Backed Asynchronous Idempotency Service with Cross-User Isolation.

- Stores idempotency keys in PostgreSQL (`idempotency_keys` table) so multi-worker
  Gunicorn deployments share a single consistent lock and replay store even when
  Redis is unavailable.
- Supports persisting the `COMPLETED` state inside the caller's active database
  transaction alongside `create_order_with_items`, eliminating crash-window duplicates.
- Enforces strict cross-user isolation: a key owned by user A returns 409 Conflict
  if replayed by user B.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import db_manager
from app.core.exceptions import ConflictError
from app.models.idempotency import IdempotencyKey

logger = logging.getLogger(__name__)


class IdempotencyService:
    @staticmethod
    def _normalize_key(key: Optional[str]) -> Optional[str]:
        if not key:
            return None
        cleaned = key.strip()
        return cleaned[:255] if cleaned else None

    @classmethod
    async def check_and_lock(
        cls, *, key: Optional[str], user_id: int
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        """
        Inspect an idempotency key for `user_id` in PostgreSQL.
        Returns (cached_response_or_none, acquired_lock):
        - If already COMPLETED by the same user -> returns (cached_payload, False)
        - If owned by a DIFFERENT user -> raises ConflictError (409)
        - If currently IN_PROGRESS by the same user -> raises ConflictError (409)
        - Otherwise acquires an `IN_PROGRESS` row lock and returns (None, True)
        """
        cleaned = cls._normalize_key(key)
        if not cleaned:
            return None, False

        ttl = get_settings().IDEMPOTENCY_TTL
        lock_seconds = min(ttl, 300)

        for _attempt in range(2):
            async with db_manager.session_factory() as lock_session:
                now = datetime.now(timezone.utc)
                lock_expires = now + timedelta(seconds=lock_seconds)

                # Reclaim expired keys cleanly before attempting atomic lock insertion
                await lock_session.execute(
                    delete(IdempotencyKey).where(
                        IdempotencyKey.key == cleaned,
                        IdempotencyKey.expires_at <= now,
                    )
                )

                insert_stmt = (
                    pg_insert(IdempotencyKey)
                    .values(
                        key=cleaned,
                        user_id=int(user_id),
                        status="IN_PROGRESS",
                        response_json=None,
                        expires_at=lock_expires,
                    )
                    .on_conflict_do_nothing(index_elements=[IdempotencyKey.key])
                    .returning(IdempotencyKey.key)
                )
                inserted = (await lock_session.execute(insert_stmt)).fetchone()
                if inserted is not None:
                    await lock_session.commit()
                    return None, True

                existing = (
                    await lock_session.execute(
                        select(IdempotencyKey).where(IdempotencyKey.key == cleaned)
                    )
                ).scalar_one_or_none()
                await lock_session.commit()

                if existing is None:
                    continue

                if int(existing.user_id) != int(user_id):
                    raise ConflictError(
                        "Idempotency key belongs to another user.",
                        code="IDEMPOTENCY_KEY_CONFLICT",
                    )

                if existing.status == "COMPLETED" and existing.response_json:
                    return json.loads(existing.response_json), False

                raise ConflictError(
                    "A request with this Idempotency-Key is already in progress.",
                    code="IDEMPOTENCY_IN_PROGRESS",
                )

        raise ConflictError(
            "A request with this Idempotency-Key is already in progress.",
            code="IDEMPOTENCY_IN_PROGRESS",
        )

    @classmethod
    async def save_response(
        cls,
        *,
        key: Optional[str],
        user_id: int,
        response_payload: Dict[str, Any],
        session: Optional[AsyncSession] = None,
    ) -> None:
        """
        Persist COMPLETED idempotency response.
        When `session` is passed, executes within the caller's active database transaction
        so order creation and idempotency completion commit atomically.
        """
        cleaned = cls._normalize_key(key)
        if not cleaned:
            return

        ttl = get_settings().IDEMPOTENCY_TTL
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl)
        serialized = json.dumps(response_payload, default=str)

        stmt = (
            pg_insert(IdempotencyKey)
            .values(
                key=cleaned,
                user_id=int(user_id),
                status="COMPLETED",
                response_json=serialized,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[IdempotencyKey.key],
                set_={
                    "status": "COMPLETED",
                    "response_json": serialized,
                    "expires_at": expires_at,
                },
                where=(IdempotencyKey.user_id == int(user_id)),
            )
        )

        if session is not None:
            await session.execute(stmt)
            return

        async with db_manager.session_factory() as own_session:
            await own_session.execute(stmt)
            await own_session.commit()

    @classmethod
    async def release_lock(cls, *, key: Optional[str]) -> None:
        """Release an IN_PROGRESS lock when the operation fails before committing."""
        cleaned = cls._normalize_key(key)
        if not cleaned:
            return
        try:
            async with db_manager.session_factory() as lock_session:
                await lock_session.execute(
                    delete(IdempotencyKey).where(
                        IdempotencyKey.key == cleaned,
                        IdempotencyKey.status == "IN_PROGRESS",
                    )
                )
                await lock_session.commit()
        except Exception as exc:
            logger.warning("Failed to release PostgreSQL idempotency lock %s: %s", cleaned, exc)
