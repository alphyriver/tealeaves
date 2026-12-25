-- A job for the outside model now also waits while the privacy gate is shut (status waiting_gate, #235). As in the other
-- waiting statuses, the same work isn't queued a second time meanwhile.
DROP INDEX jobs_dedupe_pending;
CREATE UNIQUE INDEX jobs_dedupe_pending ON jobs (dedupe_key)
    WHERE status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate');
