#!/usr/bin/env python
"""
DailyDrop Transactional Outbox Relay Process.

Dedicated background process that continuously polls the PostgreSQL outbox_events table
using FOR UPDATE SKIP LOCKED, dispatches downstream tasks and idempotent refunds,
handles exponential retry backoff + dead-lettering, and shuts down gracefully on SIGTERM/SIGINT.

Run via:
    python outbox_relay.py
"""

import logging
import os
import sys

from core.utils import configure_structured_logging
from services.outbox_service import DEFAULT_POLL_INTERVAL_SECONDS, OutboxService

configure_structured_logging()
logger = logging.getLogger("dailydrop.outbox_relay")


def main() -> None:
    poll_interval = float(os.getenv("OUTBOX_POLL_INTERVAL_SECONDS", str(DEFAULT_POLL_INTERVAL_SECONDS)))
    batch_size = int(os.getenv("OUTBOX_BATCH_SIZE", "50"))
    logger.info(
        "Launching DailyDrop Outbox Relay (poll_interval=%.2fs, batch_size=%d)",
        poll_interval,
        batch_size,
    )
    try:
        OutboxService.run_relay_loop(poll_interval=poll_interval, batch_size=batch_size)
    except Exception as exc:
        logger.error("Fatal outbox relay exception: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
