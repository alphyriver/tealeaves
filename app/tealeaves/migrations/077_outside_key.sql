-- The key for an outside model that an admin adds in Settings (#8): one row. key_enc is encrypted with sealing.key, which is a file
-- outside the database. grant_no goes up with each provider that is added or changed to, and stays when the key is removed, so that an OK
-- or a request from before never counts for a later one.
CREATE TABLE outside_key (
    id        smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    provider  text CHECK (provider IN ('anthropic', 'openai')),
    model     text,
    key_enc   text,
    added_at  timestamptz,
    grant_no  integer NOT NULL DEFAULT 0,
    CHECK (key_enc IS NULL OR (provider IS NOT NULL AND model IS NOT NULL AND added_at IS NOT NULL))
);
INSERT INTO outside_key DEFAULT VALUES;
ALTER TABLE outside_key ALTER key_enc SET STATISTICS 0;
REVOKE ALL ON outside_key FROM grafana_ro;
-- Which outside model a request was made for (outside_key.mark), and the provider it was sent to. None is one from before.
ALTER TABLE outbound_pending ADD COLUMN target text;
ALTER TABLE outbound_log ADD COLUMN provider text;
