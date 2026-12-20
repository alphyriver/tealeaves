-- Integrations (#44): tokens for apps that call the MCP server, made on the Integrations page, and a record of
-- every call. A token is stored only as a SHA-256 hash with its last 4 characters for display; the value itself
-- is shown once when it is made. Rotating keeps the old hash working for 10 minutes (prev_hash). Each token may
-- call only the tools in its scope. Every call, refused or failed ones too, is recorded with its arguments
-- (person tokens, never names), and a call that returned something points at its outbound_log row.
CREATE TABLE mcp_tokens (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name            text NOT NULL,
    token_hash      text NOT NULL UNIQUE,
    last4           text NOT NULL,
    scope           text[] NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    rotated_at      timestamptz,
    prev_hash       text,
    prev_valid_until timestamptz,
    expires_at      timestamptz,
    last_used_at    timestamptz,
    revoked_at      timestamptz
);
CREATE UNIQUE INDEX mcp_tokens_live_name ON mcp_tokens (lower(name)) WHERE revoked_at IS NULL;
CREATE INDEX mcp_tokens_prev_hash ON mcp_tokens (prev_hash) WHERE prev_hash IS NOT NULL;

ALTER TABLE outbound_log ADD COLUMN token_id bigint REFERENCES mcp_tokens (id) ON DELETE SET NULL;

CREATE TABLE mcp_calls (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    token_id    bigint REFERENCES mcp_tokens (id) ON DELETE SET NULL,   -- NULL: the server token in secrets
    tool        text NOT NULL,
    args        jsonb NOT NULL DEFAULT '{}',
    status      text NOT NULL CHECK (status IN ('ok', 'refused', 'failed')),
    detail      text,
    size_bytes  integer,
    outbound_id bigint REFERENCES outbound_log (id) ON DELETE SET NULL
);
CREATE INDEX mcp_calls_at ON mcp_calls (at DESC);
