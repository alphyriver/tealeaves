-- The reminder to look at your follow-ups (#593): one for the whole app, off until you switch it on. The address of the service
-- that it goes to is often a password in itself, so it is encrypted with session.key, as the Telegram login is, and only the
-- service's name is shown.
CREATE TABLE reminder (
    id          int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled     boolean NOT NULL DEFAULT false,
    days        text[] NOT NULL DEFAULT '{SU}' CHECK (days <@ '{MO,TU,WE,TH,FR,SA,SU}'),
    at          time NOT NULL DEFAULT '18:00',
    due_at      time NOT NULL DEFAULT '08:00',     -- on a day on which one is due
    base_url    text,                              -- where you open tealeaves
    service     text,
    address_enc bytea,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    CHECK ((service IS NULL) = (address_enc IS NULL)),
    CHECK (NOT enabled OR (base_url IS NOT NULL AND address_enc IS NOT NULL))
);

-- The messages: at most one for a day, and the tests you asked for, which have none. A message is taken before it is sent
-- (next_at goes), so that two processes or a restart never send it twice. Never what it said.
CREATE TABLE reminder_messages (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    day      date UNIQUE,
    next_at  timestamptz,                          -- when to try it, and NULL once it is taken
    tries    int NOT NULL DEFAULT 0,
    tried_at timestamptz,
    result   text CHECK (result IN ('sent', 'no_answer', 'refused', 'no_key')),
    asked_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON reminder, reminder_messages FROM grafana_ro;
