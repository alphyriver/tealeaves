-- One Privacy page (#41). The send log gains a short description of each send, in structure and counts only
-- (never names or text), and its size. Approving a whole kind of request now lasts 30 days: the approved kinds
-- become {kind: approved_at} instead of a plain list, and the kinds approved before this start their 30 days now.
ALTER TABLE outbound_log ADD COLUMN what text, ADD COLUMN size_bytes integer;

UPDATE settings SET value = (
    SELECT coalesce(jsonb_object_agg(t, to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"')), '{}'::jsonb)
    FROM jsonb_array_elements_text(settings.value) AS t)
WHERE key = 'state.claude_approved_job_types' AND jsonb_typeof(value) = 'array';
