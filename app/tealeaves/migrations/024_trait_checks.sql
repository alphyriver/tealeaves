-- Claude rates the traits too (#37): a Claude batch of trait ratings, one item per tracked person, each made for the
-- local model's label finding it is compared with (finding_id). The item has no conversation: its material is the
-- pseudonymised summaries that finding was made from.
ALTER TABLE check_batches DROP CONSTRAINT check_batches_kind_check;
ALTER TABLE check_batches ADD CONSTRAINT check_batches_kind_check
    CHECK (kind IN ('pairs', 'sentiment', 'session_labels', 'short_sessions', 'traits'));
ALTER TABLE check_items ADD COLUMN finding_id bigint REFERENCES findings(id) ON DELETE SET NULL;
