"""
Standalone Async Transactional Outbox Relay Worker.

Run via:
    python -m app.tasks.outbox_worker
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.config import get_settings
from app.core.database import db_manager
from app.core.logging import configure_logging
from app.integrations.razorpay import razorpay_client
from app.integrations.redis import redis_manager
from app.services.outbox_service import OutboxService

logger = logging.getLogger(__name__)


async def run_worker(poll_interval: float = 2.0, batch_size: int = 20) -> None:
    settings = get_settings()
    configure_logging(json_format=settings.is_production)
    db_manager.init(settings)
    await redis_manager.init(settings)
    razorpay_client.init(settings)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("DailyDrop async outbox worker started (poll_interval=%.1fs).", poll_interval)
    try:
        while not stop_event.is_set():
            try:
                async with db_manager.session_factory() as session:
                    service = OutboxService(session)
                    stats = await service.process_pending_events(batch_size=batch_size)
                    if stats["claimed"] > 0:
                        logger.info("Outbox batch processed: %s", stats)
            except Exception as exc:
                logger.exception("Outbox worker loop error: %s", exc)

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
            except asyncio.TimeoutError:
                pass
    finally:
        await razorpay_client.close()
        await redis_manager.close()
        await db_manager.dispose()
        logger.info("DailyDrop async outbox worker stopped cleanly.")


if __name__ == "__main__":
    asyncio.run(run_worker())
