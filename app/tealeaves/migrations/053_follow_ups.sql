-- Follow-ups the owner decided about (#289): kept, done, handled elsewhere, snoozed or dismissed, or written from a
-- message the model missed. They are the owner's own, so a later run never changes or removes them, and they are never
-- used to score a model. A date the model worked out stays marked as its guess (due_by).
CREATE TABLE follow_ups (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id      bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    chat_id        bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,  -- the chat it comes from, and goes with
    text           text NOT NULL,
    owner          text NOT NULL CHECK (owner IN ('me', 'them')),           -- whose step is next
    kind           text NOT NULL CHECK (kind IN ('promise', 'question', 'plan')),
    state          text NOT NULL CHECK (state IN ('kept', 'done', 'elsewhere', 'snoozed', 'dismissed')),
    snoozed_until  date,
    due            date,
    due_by         text CHECK (due_by IN ('you', 'model')),
    found_by       text NOT NULL CHECK (found_by IN ('you', 'model')),
    model          text,                    -- what found it, when a model did
    prompt_version text,
    run_id         bigint REFERENCES analysis_runs(id) ON DELETE SET NULL,
    named          boolean NOT NULL DEFAULT true,  -- false when the model said no message: then its source is the first
                                                   -- one of the conversation
    checked_to     timestamptz NOT NULL,    -- messages up to here were read for whether it has been settled
    created_at     timestamptz NOT NULL DEFAULT now(),
    changed_at     timestamptz NOT NULL DEFAULT now(),
    CHECK ((state = 'snoozed') = (snoozed_until IS NOT NULL)),
    CHECK ((due IS NULL) = (due_by IS NULL))
);
CREATE INDEX follow_ups_person ON follow_ups (person_id);
CREATE INDEX follow_ups_chat ON follow_ups (chat_id);

-- The messages a follow-up is about: those it comes from (source), and later ones that may have settled it, with what
-- the model thinks they say. A message that goes takes only its link, and with it what was said of it.
CREATE TABLE follow_up_messages (
    follow_up_id   bigint NOT NULL REFERENCES follow_ups(id) ON DELETE CASCADE,
    message_id     bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    role           text NOT NULL CHECK (role IN ('source', 'later')),
    says           text CHECK (says IN ('done', 'moved', 'dropped')),
    model          text,
    prompt_version text,
    run_id         bigint REFERENCES analysis_runs(id) ON DELETE SET NULL,
    PRIMARY KEY (follow_up_id, message_id),
    CHECK ((role = 'later') = (says IS NOT NULL))
);
CREATE INDEX follow_up_messages_message ON follow_up_messages (message_id);

-- A finding that is one the owner has already decided about: it isn't suggested again.
ALTER TABLE findings ADD COLUMN follow_up_id bigint REFERENCES follow_ups(id) ON DELETE SET NULL;
CREATE INDEX findings_follow_up ON findings (follow_up_id) WHERE follow_up_id IS NOT NULL;

-- The dashboards count open loops as the app does: what the owner decided outranks the model, and a dismissed one was
-- never a follow-up. Only the status is seen there, never the follow-up.
CREATE OR REPLACE VIEW grafana.open_loops AS
    SELECT f.person_id, f.window_end,
           CASE f.payload->>'owner' WHEN 'me' THEN 'you' ELSE 'them' END AS owed_by,
           CASE WHEN u.state IN ('done', 'elsewhere') THEN 'done' WHEN u.id IS NOT NULL THEN 'open'
                WHEN f.payload->>'status' IN ('done', 'dropped') THEN f.payload->>'status' ELSE 'open' END AS status
    FROM public.findings f LEFT JOIN public.follow_ups u ON u.id = f.follow_up_id
    LEFT JOIN public.sessions s ON s.id = f.session_id LEFT JOIN public.chats ch ON ch.id = s.chat_id
    WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.person_id IN (SELECT id FROM grafana.persons)
      AND (ch.id IS NULL OR (NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL))
      AND u.state IS DISTINCT FROM 'dismissed';

REVOKE ALL ON follow_ups, follow_up_messages FROM grafana_ro;
