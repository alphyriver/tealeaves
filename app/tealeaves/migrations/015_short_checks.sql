-- Short conversations (#89): a labels batch of conversations too short for a summary, to check before raising
-- analysis.summary_min_messages that none of them holds a plan, something personal or a disagreement.
ALTER TABLE check_batches DROP CONSTRAINT check_batches_kind_check;
ALTER TABLE check_batches ADD CONSTRAINT check_batches_kind_check
    CHECK (kind IN ('pairs', 'sentiment', 'session_labels', 'short_sessions'));
