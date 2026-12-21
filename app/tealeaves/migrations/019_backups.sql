-- Nightly encrypted backups (#4): one row per backup, written by the backup service (postgres/backup.sh), so the
-- Status page can say when the last one finished, how large it was, or why it failed.
CREATE TABLE backups (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    status      text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed')),
    file        text,          -- the file's name in the backups folder
    bytes       bigint,
    error       text
);
CREATE INDEX backups_started ON backups (started_at DESC);
