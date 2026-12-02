-- Migration 009: Add next_retry_at backoff scheduling to outbox_events
-- Supports exponential retry backoff and DEAD_LETTER state in the continuous outbox relay

ALTER TABLE outbox_events ADD COLUMN IF NOT EXISTS next_retry_at TIMESTAMP;
CREATE INDEX IF NOT EXISTS idx_outbox_pending_next_retry
    ON outbox_events (status, next_retry_at, created_at);
