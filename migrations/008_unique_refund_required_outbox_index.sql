-- Migration 008: Enforce idempotent REFUND_REQUIRED outbox events per payment_id (aggregate_id)
-- 1. Deduplicate any existing REFUND_REQUIRED rows, keeping the earliest row per aggregate_id.
-- 2. Add a partial unique index so concurrent retries or webhook replays never enqueue duplicate refunds.

DELETE FROM outbox_events
WHERE id IN (
    SELECT id
    FROM (
        SELECT id,
               ROW_NUMBER() OVER (
                   PARTITION BY aggregate_id
                   ORDER BY created_at ASC, id ASC
               ) AS rn
        FROM outbox_events
        WHERE event_type = 'REFUND_REQUIRED'
    ) ranked
    WHERE rn > 1
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_outbox_refund_required_aggregate_id
ON outbox_events (aggregate_id)
WHERE event_type = 'REFUND_REQUIRED';
