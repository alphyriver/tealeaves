-- The dashboards' role reads views, not tables (#210). Migration 002 kept messages.body from grafana_ro, but the
-- role could still read text made from the chats: findings payloads (summaries, topics, open loops, quotes),
-- persons.notes, annotations.text, jobs.last_error, imports.file_name and settings. It now reads nothing in
-- public; the views in schema grafana give numbers, counts, dates and labels from fixed lists. The one free text
-- is persons.display_name, which every per-person chart needs. A new table stays out of Grafana until a view
-- for it is added here or in a later migration.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM grafana_ro;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM grafana_ro;

CREATE SCHEMA IF NOT EXISTS grafana;
REVOKE ALL ON SCHEMA grafana FROM PUBLIC;
GRANT USAGE ON SCHEMA grafana TO grafana_ro;
-- Explore and ad hoc queries in this database find the views without the schema name.
DO $$
BEGIN
    EXECUTE format('ALTER ROLE grafana_ro IN DATABASE %I SET search_path = grafana', current_database());
END $$;

-- People the owner hasn't excluded or forgotten. Every view that names a person joins through this one.
CREATE VIEW grafana.persons AS
    SELECT id, display_name, tracked, created_at
    FROM public.persons WHERE NOT excluded AND forgotten_at IS NULL;

CREATE VIEW grafana.chats AS
    SELECT id, counterpart_person_id, member_count, skipped_reason IS NOT NULL AS skipped, created_at
    FROM public.chats;

CREATE VIEW grafana.messages AS
    SELECT id, chat_id, sender_person_id, is_me, sent_at, word_count
    FROM public.messages;

-- Import markers keep their text (a status and two counts the importer writes). A life event's text is the
-- owner's own note and can name people, so Grafana shows only that one happened.
CREATE VIEW grafana.annotations AS
    SELECT at, kind, CASE WHEN kind = 'import' THEN text ELSE 'Life event' END AS text
    FROM public.annotations WHERE kind IN ('import', 'life_event');

CREATE VIEW grafana.imports AS
    SELECT id, started_at, finished_at, status, messages_new, messages_updated, chats_skipped
    FROM public.imports;

-- No error text: a stored error can quote data. The app's Status page shows it to a signed-in user.
CREATE VIEW grafana.jobs AS
    SELECT id, type, status, attempts, created_at, finished_at
    FROM public.jobs;

CREATE VIEW grafana.metric_rollups AS
    SELECT person_id, chat_id, scope, period, period_start, metric, value
    FROM public.metric_rollups;

-- Trait ratings as numbers: the current person labels and self profile, without the quotes a model gives as
-- evidence. Only keys shaped like a field name pass, so a model can't put text in the trait column.
CREATE VIEW grafana.traits AS
    SELECT f.person_id, f.kind, f.created_at, t.family, t.key AS trait,
           CASE WHEN jsonb_typeof(t.value->'score') = 'number' THEN (t.value->>'score')::float END AS score,
           CASE WHEN jsonb_typeof(t.value->'confidence') = 'number' THEN (t.value->>'confidence')::float END
               AS confidence
    FROM public.findings f
    CROSS JOIN LATERAL (
        SELECT 'big_five' AS family, key, value FROM jsonb_each(
            CASE WHEN jsonb_typeof(f.payload->'big_five') = 'object' THEN f.payload->'big_five' ELSE '{}' END)
        UNION ALL
        SELECT 'communication_style', key, value FROM jsonb_each(
            CASE WHEN jsonb_typeof(f.payload->'communication_style') = 'object'
                 THEN f.payload->'communication_style' ELSE '{}' END)
        UNION ALL
        SELECT 'other', k, f.payload->k FROM unnest(ARRAY['responsiveness', 'politeness', 'self_disclosure']) k
    ) t
    WHERE f.kind IN ('label', 'self_profile') AND f.superseded_by IS NULL
      AND jsonb_typeof(t.value) = 'object' AND t.key ~ '^[a-z_]{1,40}$'
      AND (f.person_id IS NULL OR f.person_id IN (SELECT id FROM grafana.persons));

-- Open loops without their text: who owes it and where it stands.
CREATE VIEW grafana.open_loops AS
    SELECT f.person_id, f.window_end,
           CASE f.payload->>'owner' WHEN 'me' THEN 'you' ELSE 'them' END AS owed_by,
           CASE WHEN f.payload->>'status' IN ('done', 'dropped') THEN f.payload->>'status' ELSE 'open' END AS status
    FROM public.findings f
    WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.person_id IN (SELECT id FROM grafana.persons);

-- Topics without their names: one row a topic, with the number of sessions it came up in.
CREATE VIEW grafana.topics AS
    SELECT f.person_id, f.window_end,
           CASE WHEN jsonb_typeof(f.payload->'count') = 'number' THEN (f.payload->>'count')::int END AS sessions
    FROM public.findings f
    WHERE f.kind = 'topic' AND f.superseded_by IS NULL AND f.person_id IN (SELECT id FROM grafana.persons);

-- Session summaries without the summary: the day and the mood label.
CREATE VIEW grafana.summaries AS
    SELECT f.window_start, f.person_id,
           CASE WHEN f.payload->>'mood' IN ('positive', 'neutral', 'negative', 'mixed') THEN f.payload->>'mood' END
               AS mood
    FROM public.findings f
    WHERE f.kind = 'summary' AND f.superseded_by IS NULL
      AND (f.person_id IS NULL OR f.person_id IN (SELECT id FROM grafana.persons));

-- The report notebooks (#9): check status and regression checks, which hold field names and numbers.
CREATE VIEW grafana.metric_status AS
    SELECT id, metric, status, figure, run_id, at
    FROM public.metric_status;

CREATE VIEW grafana.regression_reports AS
    SELECT id, baseline, candidate, passed, report->'findings'->'traits' AS traits,
           report->'findings'->'topics' AS topics, created_at
    FROM public.regression_reports;

GRANT SELECT ON ALL TABLES IN SCHEMA grafana TO grafana_ro;
