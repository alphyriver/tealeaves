-- Telegram login from the web UI (telegram_account.py) and the chat picker for the API pull.
-- Secrets are Fernet tokens made with secrets/session.key; nothing here is readable without it.
CREATE TABLE telegram_account (
    id                  smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    session_enc         bytea,          -- the logged-in Telethon StringSession
    user_id             bigint,
    display_name        text,
    username            text,
    phone_hint          text,           -- country code and last digits only
    logged_in_at        timestamptz,
    pending_step        text CHECK (pending_step IN ('code', 'password')),
    pending_session_enc bytea,          -- the half-made session between the login steps
    pending_phone_enc   bytea,
    pending_hash_enc    bytea,          -- Telegram's phone_code_hash for the code step
    pending_at          timestamptz
);

CREATE TABLE telegram_dialogs (
    platform_chat_id text PRIMARY KEY,  -- the bare Telegram id, as in chats.platform_chat_id
    kind             text NOT NULL,
    title            text,
    member_count     integer,
    last_message_at  timestamptz,
    include          boolean NOT NULL DEFAULT false,  -- pulled in "only these chats" mode
    exclude          boolean NOT NULL DEFAULT false,  -- skipped in "all except these" mode
    first_seen_at    timestamptz NOT NULL DEFAULT now(),
    seen_at          timestamptz NOT NULL DEFAULT now()
);
