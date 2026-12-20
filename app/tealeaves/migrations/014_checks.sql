-- Checks page (#50): blind pair judgements (a model comparison, later #45's life events) and hand labels
-- (200 of your messages for sentiment, 50 conversations for follow-up questions, disclosure and disagreement).
-- Pairs hold model output with real names, so neither table is readable by the Grafana role, sent anywhere or
-- served over MCP, and Forget deletes every item that shows the forgotten person (person_ids, or the message
-- or conversation, which cascade).
CREATE TABLE check_batches (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('pairs', 'sentiment', 'session_labels')),
    purpose      text NOT NULL,             -- model, life_events, labels: what the batch decides
    title        text NOT NULL,
    question     text,                      -- for pairs: the question asked of every pair
    rule         jsonb NOT NULL DEFAULT '{}',  -- for pairs: side, share, min_decided, max_ties
    sides        jsonb NOT NULL DEFAULT '{}',  -- for pairs: {"a": {"label", "run_id", ...}, "b": {...}}, hidden until done
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);

CREATE TABLE check_items (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id     bigint NOT NULL REFERENCES check_batches(id) ON DELETE CASCADE,
    position     integer NOT NULL,
    person_ids   bigint[] NOT NULL DEFAULT '{}',
    session_id   bigint REFERENCES sessions(id) ON DELETE CASCADE,
    message_id   bigint REFERENCES messages(id) ON DELETE CASCADE,
    language     text,                      -- english, singlish, chinese: for sentiment items
    subject      text,                      -- "a conversation with Daniel Ong, 3 Aug 2026"
    text_a       text,                      -- pairs: side a's output
    text_b       text,
    a_first      boolean,                   -- pairs: side a is shown as Version A
    answer       jsonb,                     -- pairs {"pick": "a"|"b"|"same"}; labels {"label": ...} or counts
    note         text,
    answered_at  timestamptz,
    UNIQUE (batch_id, position)
);
CREATE INDEX check_items_open ON check_items (batch_id, position) WHERE answered_at IS NULL;
CREATE INDEX check_items_people ON check_items USING gin (person_ids);
REVOKE ALL ON check_batches, check_items FROM grafana_ro;
