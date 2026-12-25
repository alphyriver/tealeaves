-- Grafana counts the chats the app counts (#312). A chat that is kept out, skipped or deleted, or whose person is kept
-- out or forgotten, takes its messages, open loops and session moods out of the charts at once, as it does on the
-- app's pages. Metrics, topics and trait scores are made from many conversations and follow when their jobs have run.
-- The rule is the one in eligible.py. CREATE OR REPLACE keeps each view's columns and who may read it.
CREATE OR REPLACE VIEW grafana.chats AS
    SELECT ch.id, ch.counterpart_person_id, ch.member_count,
           NOT ((NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL)
                AND (p.id IS NULL OR (NOT p.excluded AND p.forgotten_at IS NULL))) AS skipped, ch.created_at
    FROM public.chats ch LEFT JOIN public.persons p ON p.id = ch.counterpart_person_id;

CREATE OR REPLACE VIEW grafana.messages AS
    SELECT m.id, m.chat_id, m.sender_person_id, m.is_me, m.sent_at, m.word_count
    FROM public.messages m JOIN public.chats ch ON ch.id = m.chat_id
    LEFT JOIN public.persons p ON p.id = ch.counterpart_person_id
    WHERE (NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL)
      AND (p.id IS NULL OR (NOT p.excluded AND p.forgotten_at IS NULL));

CREATE OR REPLACE VIEW grafana.open_loops AS
    SELECT f.person_id, f.window_end,
           CASE f.payload->>'owner' WHEN 'me' THEN 'you' ELSE 'them' END AS owed_by,
           CASE WHEN f.payload->>'status' IN ('done', 'dropped') THEN f.payload->>'status' ELSE 'open' END AS status
    FROM public.findings f
    LEFT JOIN public.sessions s ON s.id = f.session_id LEFT JOIN public.chats ch ON ch.id = s.chat_id
    WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.person_id IN (SELECT id FROM grafana.persons)
      AND (ch.id IS NULL OR (NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL));

CREATE OR REPLACE VIEW grafana.summaries AS
    SELECT f.window_start, f.person_id,
           CASE WHEN f.payload->>'mood' IN ('positive', 'neutral', 'negative', 'mixed') THEN f.payload->>'mood' END
               AS mood
    FROM public.findings f
    LEFT JOIN public.sessions s ON s.id = f.session_id LEFT JOIN public.chats ch ON ch.id = s.chat_id
    WHERE f.kind = 'summary' AND f.superseded_by IS NULL
      AND (f.person_id IS NULL OR f.person_id IN (SELECT id FROM grafana.persons))
      AND (ch.id IS NULL OR (NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL));
