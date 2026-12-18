-- Chat analysis app: initial schema (design doc 2026-12-18, "Data model").
-- Tables marked "later" exist from day one so WhatsApp and Instagram need no migration.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE persons (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    display_name     text NOT NULL,
    tracked          boolean NOT NULL DEFAULT false,
    excluded         boolean NOT NULL DEFAULT false,
    relationship_tag text,                       -- later
    notes            text,
    nicknames        text[] NOT NULL DEFAULT '{}',  -- extra names for the anonymiser's first pass
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE handles (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id        bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    platform         text NOT NULL,
    platform_user_id text NOT NULL,
    username         text,
    phone_hash       text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (platform, platform_user_id)
);

CREATE TABLE chats (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform             text NOT NULL,
    platform_chat_id     text NOT NULL,
    kind                 text NOT NULL CHECK (kind IN ('direct', 'group', 'channel', 'bot', 'saved')),
    title                text,
    member_count         integer,
    member_count_at      timestamptz,
    member_count_source  text,                    -- api or distinct_senders
    size_confirm_needed  boolean NOT NULL DEFAULT false,
    excluded             boolean NOT NULL DEFAULT false,
    skipped_reason       text,
    counterpart_person_id bigint REFERENCES persons(id) ON DELETE SET NULL,  -- direct chats only
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (platform, platform_chat_id)
);

CREATE TABLE chat_members (
    chat_id    bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    person_id  bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    first_seen timestamptz,
    last_seen  timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, person_id)
);

CREATE TABLE imports (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform      text NOT NULL,
    source        text NOT NULL CHECK (source IN ('api', 'desktop_json', 'backup')),
    file_name     text,
    file_hash     text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    messages_new  integer NOT NULL DEFAULT 0,
    messages_seen integer NOT NULL DEFAULT 0,
    messages_updated integer NOT NULL DEFAULT 0,
    chats_skipped integer NOT NULL DEFAULT 0,
    status        text NOT NULL DEFAULT 'running',  -- running, done, failed, duplicate
    error         text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX imports_hash ON imports (file_hash);

CREATE TABLE messages (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id             bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    platform_message_id text NOT NULL,
    sender_person_id    bigint REFERENCES persons(id) ON DELETE SET NULL,
    is_me               boolean NOT NULL DEFAULT false,
    sent_at             timestamptz NOT NULL,
    edited_at           timestamptz,
    body                text,
    word_count          integer NOT NULL DEFAULT 0,
    reply_to_message_id text,
    forwarded           boolean NOT NULL DEFAULT false,
    media_type          text,           -- null for plain text; 'service' for joins/pins/calls
    import_id           bigint REFERENCES imports(id) ON DELETE SET NULL,
    needs_rescore       boolean NOT NULL DEFAULT true,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chat_id, platform_message_id)
);
CREATE INDEX messages_chat_time ON messages (chat_id, sent_at);
CREATE INDEX messages_sender_time ON messages (sender_person_id, sent_at);
CREATE INDEX messages_rescore ON messages (id) WHERE needs_rescore;

CREATE TABLE reactions (  -- later
    message_id bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    person_id  bigint REFERENCES persons(id) ON DELETE CASCADE,
    emoji      text NOT NULL,
    at         timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sessions (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id             bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    started_at          timestamptz NOT NULL,
    ended_at            timestamptz NOT NULL,
    first_message_id    bigint NOT NULL,
    last_message_id     bigint NOT NULL,
    message_count       integer NOT NULL,
    initiator_person_id bigint REFERENCES persons(id) ON DELETE SET NULL,
    initiator_is_me     boolean NOT NULL DEFAULT false,
    gap_hours           numeric NOT NULL,
    content_hash        text NOT NULL,      -- message ids + edit times; a change reruns its summary
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chat_id, first_message_id)
);
CREATE INDEX sessions_chat_time ON sessions (chat_id, started_at);

CREATE TABLE message_scores (
    message_id      bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    model           text NOT NULL,
    model_version   text NOT NULL,
    sentiment       real,
    sentiment_label text,
    emotion         text,
    toxicity        real,
    language        text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (message_id, model, model_version)
);

CREATE TABLE embeddings (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope      text NOT NULL CHECK (scope IN ('message', 'session')),
    ref_id     bigint NOT NULL,
    model      text NOT NULL,
    vector     vector(1024) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (scope, ref_id, model)
);
CREATE INDEX embeddings_hnsw ON embeddings USING hnsw (vector vector_cosine_ops);

CREATE TABLE findings (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind           text NOT NULL,  -- summary, open_loop, topic, label, personality, self_profile
    job_key        text NOT NULL,  -- type|scope|window|model|prompt_version: rerunning replaces its own rows
    person_id      bigint REFERENCES persons(id) ON DELETE CASCADE,
    chat_id        bigint REFERENCES chats(id) ON DELETE CASCADE,
    session_id     bigint REFERENCES sessions(id) ON DELETE CASCADE,
    window_start   timestamptz,
    window_end     timestamptz,
    route          text NOT NULL CHECK (route IN ('local', 'claude')),
    model          text NOT NULL,
    prompt_version text NOT NULL,
    input_ref      jsonb,          -- message or session ids it read
    payload        jsonb NOT NULL,
    confidence     real,
    superseded_by  bigint REFERENCES findings(id) ON DELETE SET NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX findings_kind_person ON findings (kind, person_id) WHERE superseded_by IS NULL;
CREATE INDEX findings_session ON findings (session_id);
CREATE INDEX findings_job_key ON findings (job_key);

CREATE TABLE metric_rollups (
    person_id    bigint REFERENCES persons(id) ON DELETE CASCADE,
    chat_id      bigint REFERENCES chats(id) ON DELETE CASCADE,
    scope        text NOT NULL CHECK (scope IN ('person', 'all', 'self', 'self_by_person')),
    period       text NOT NULL CHECK (period IN ('day', 'week', 'month', 'quarter', 'all')),
    period_start date NOT NULL,
    metric       text NOT NULL,
    value        double precision,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX metric_rollups_key ON metric_rollups
    (scope, coalesce(person_id, 0), coalesce(chat_id, 0), period, period_start, metric);
CREATE INDEX metric_rollups_metric ON metric_rollups (metric, period, period_start);

CREATE TABLE jobs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    queue       text NOT NULL CHECK (queue IN ('cpu', 'gpu')),
    type        text NOT NULL,
    scope       jsonb NOT NULL DEFAULT '{}',
    dedupe_key  text NOT NULL,
    priority    integer NOT NULL DEFAULT 100,   -- lower runs first
    status      text NOT NULL DEFAULT 'pending', -- pending, running, done, failed, awaiting_approval, waiting_budget
    attempts    integer NOT NULL DEFAULT 0,
    run_after   timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    finished_at timestamptz,
    last_error  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX jobs_dedupe_pending ON jobs (dedupe_key) WHERE status IN ('pending', 'awaiting_approval', 'waiting_budget');
CREATE INDEX jobs_claim ON jobs (queue, priority, run_after) WHERE status = 'pending';

CREATE TABLE pseudonyms (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind            text NOT NULL CHECK (kind IN ('person', 'place', 'org', 'handle', 'other')),
    real_value_enc  bytea NOT NULL,
    real_value_hash text NOT NULL,
    token           text NOT NULL UNIQUE,
    person_id       bigint REFERENCES persons(id) ON DELETE CASCADE,
    source          text NOT NULL DEFAULT 'known',  -- known, presidio, regex, llm_sweep
    first_seen      timestamptz NOT NULL DEFAULT now(),
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (kind, real_value_hash)
);

CREATE TABLE outbound_pending (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id       bigint REFERENCES jobs(id) ON DELETE CASCADE,
    job_type     text NOT NULL,
    destination  text NOT NULL,
    payload      jsonb NOT NULL,       -- already pseudonymised
    replacements jsonb NOT NULL,       -- what was replaced (tokens and kinds only, never real values)
    status       text NOT NULL DEFAULT 'pending',  -- pending, approved, approved_by_type, rejected
    decided_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE outbound_log (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    destination   text NOT NULL CHECK (destination IN ('claude', 'mcp')),
    purpose       text,
    job_id        bigint,
    payload_hash  text NOT NULL,
    token_count   integer,
    replacements  integer NOT NULL DEFAULT 0,
    approved_by   text,
    preview_shown boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE llm_usage (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    route      text NOT NULL,
    model      text NOT NULL,
    job_type   text,
    prompt_tokens integer,
    completion_tokens integer,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE settings (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    source     text NOT NULL DEFAULT 'yaml',  -- yaml or ui; a ui value wins over config.yaml
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE annotations (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL,
    person_id  bigint REFERENCES persons(id) ON DELETE CASCADE,
    kind       text NOT NULL,  -- life_event, import, silence, topic
    text       text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE edges (  -- later: ego social graph
    person_a   bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    person_b   bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    weight     double precision NOT NULL,
    kind       text NOT NULL,
    window_start timestamptz,
    window_end   timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
