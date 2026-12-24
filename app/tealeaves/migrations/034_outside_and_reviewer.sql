-- #203: stored values name roles, not a product. The outside model's route is 'outside' (was 'claude'), and the
-- reviewing model's labels are 'reviewer' (was 'claude'). Setting overrides saved in the web UI move to the new keys.

ALTER TABLE findings DROP CONSTRAINT IF EXISTS findings_route_check;
UPDATE findings SET route = 'outside' WHERE route = 'claude';
ALTER TABLE findings ADD CONSTRAINT findings_route_check CHECK (route IN ('local', 'outside'));

ALTER TABLE outbound_log DROP CONSTRAINT IF EXISTS outbound_log_destination_check;
UPDATE outbound_log SET destination = 'outside' WHERE destination = 'claude';
ALTER TABLE outbound_log ADD CONSTRAINT outbound_log_destination_check CHECK (destination IN ('outside', 'mcp'));

UPDATE outbound_pending SET destination = 'outside' WHERE destination = 'claude';
UPDATE llm_usage SET route = 'outside' WHERE route = 'claude';

ALTER TABLE check_batches DROP CONSTRAINT IF EXISTS check_batches_labeller_check;
ALTER TABLE check_batches ALTER COLUMN labeller SET DEFAULT 'you';
UPDATE check_batches SET labeller = 'reviewer' WHERE labeller = 'claude';
ALTER TABLE check_batches ADD CONSTRAINT check_batches_labeller_check CHECK (labeller IN ('you', 'reviewer'));

ALTER TABLE check_items DROP CONSTRAINT IF EXISTS check_items_labelled_by_check;
UPDATE check_items SET labelled_by = 'reviewer' WHERE labelled_by = 'claude';
ALTER TABLE check_items ADD CONSTRAINT check_items_labelled_by_check CHECK (labelled_by IN ('you', 'reviewer'));

UPDATE settings SET key = 'analysis.outside.' || substr(key, length('analysis.claude.') + 1)
 WHERE key LIKE 'analysis.claude.%';
UPDATE settings SET key = 'analysis.models.outside' WHERE key = 'analysis.models.claude';
UPDATE settings SET value = '"outside"'::jsonb WHERE key LIKE 'analysis.routes.%' AND value = '"claude"'::jsonb;
UPDATE settings SET key = 'state.outside_approved_job_types' WHERE key = 'state.claude_approved_job_types';
