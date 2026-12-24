-- Sign-in (#6): who may open the web pages, their sessions, and recent failed tries. tealeaves starts with a
-- built-in admin whose password is the admin_password secret file; accounts from Authentik (OIDC) wait until an
-- admin lets them in. None of it is for the dashboards' role.
CREATE TABLE accounts (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider        text NOT NULL CHECK (provider IN ('builtin', 'oidc')),
    subject         text NOT NULL,             -- 'admin' for the built-in admin, the ID token's sub for OIDC
    username        text NOT NULL,             -- what the pages show
    access          text NOT NULL DEFAULT 'waiting' CHECK (access IN ('waiting', 'admin', 'turned_away')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    decided_at      timestamptz,               -- when an admin let it in or turned it away
    last_sign_in_at timestamptz,
    UNIQUE (provider, subject)
);

-- A session is a random token in an HttpOnly cookie; only its SHA-256 is stored, so this table can't sign anyone in.
CREATE TABLE auth_sessions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    token_hash   bytea NOT NULL UNIQUE,
    account_id   bigint NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    device       text                          -- a short description of the browser, for "Signed in now"
);
CREATE INDEX auth_sessions_account ON auth_sessions (account_id);

-- Failed password tries, per address and per username, for the rate limit. Rows older than a day are deleted.
CREATE TABLE auth_failures (
    key text        NOT NULL,                  -- 'ip:<address>' or 'user:<lowercased username>'
    at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX auth_failures_key ON auth_failures (key, at);

-- The Authentik (OIDC) setup, one row. The client secret is encrypted with secrets/session.key.
CREATE TABLE auth_config (
    id                smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    oidc_enabled      boolean NOT NULL DEFAULT false,
    issuer            text NOT NULL DEFAULT '',
    client_id         text NOT NULL DEFAULT '',
    client_secret_enc text,
    allow_kind        text NOT NULL DEFAULT 'group' CHECK (allow_kind IN ('group', 'user')),
    allow_value       text NOT NULL DEFAULT '',
    builtin_enabled   boolean NOT NULL DEFAULT true,
    last_test         jsonb,                   -- {"ok": bool, "at": iso time, "username": ..., "reason": ...}
    updated_at        timestamptz NOT NULL DEFAULT now()
);
INSERT INTO auth_config DEFAULT VALUES;

REVOKE ALL ON accounts, auth_sessions, auth_failures, auth_config FROM grafana_ro;
