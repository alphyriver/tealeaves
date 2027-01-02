-- Search by words and by meaning together (#295). search.py, search_asks.py and passage_vectors.py use these.

-- A search that waits for the search model: the web app writes what was typed, the worker takes it out again as it writes the
-- vector beside it, and the row goes when that is read, or after a minute. Unlogged, as it is worth nothing after a crash: what was typed
-- gets into no log of the database. The nightly backup leaves the rows out (postgres/backup.sh).
CREATE UNLOGGED TABLE search_asks (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),  -- all that the notification holds, which every role can read
    account_id         bigint,       -- who may read the answer. None in the demo
    typed              text,         -- until it is answered
    asked_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    answered_at        timestamptz,
    embedding_model_id bigint REFERENCES embedding_models(id),
    vector             halfvec(1024),  -- neither where no model could answer
    CHECK (answered_at IS NULL OR typed IS NULL)
);
ALTER TABLE search_asks ALTER id SET STATISTICS 0, ALTER account_id SET STATISTICS 0, ALTER typed SET STATISTICS 0, ALTER vector SET STATISTICS 0;

-- What a search model makes of a few ordinary questions (passage_vectors.ORDINARY), to see which passages are close to anything.
CREATE TABLE ordinary_questions (
    embedding_model_id bigint NOT NULL REFERENCES embedding_models(id) ON DELETE CASCADE,
    place              integer NOT NULL,
    vector             halfvec(1024) NOT NULL,
    PRIMARY KEY (embedding_model_id, place)
);
ALTER TABLE ordinary_questions ALTER vector SET STATISTICS 0;

-- The vectors so far were made from every message of a passage. Now lines that are said again and again are left out of it, so all of
-- them go and the worker makes them again by itself. They are made from the messages, which stay, and no release has had them.
TRUNCATE passage_vectors;
ALTER TABLE passage_vectors ADD COLUMN closeness real,  -- how close it is to ordinary questions: a search takes half of it off
    ADD CHECK ((closeness IS NULL) = (vector IS NULL));

-- Finds the same short message again, whoever wrote it. It goes with the message, as any index does.
CREATE INDEX messages_same_words ON messages (hashtextextended(lower(body), 0)) WHERE length(body) BETWEEN 1 AND 80;
ALTER INDEX messages_same_words ALTER 1 SET STATISTICS 0;

-- Nobody but the app reads these: not the dashboards' role, nor a role that you gave every new table to.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT DISTINCT c.oid::regclass AS named, a.grantee FROM pg_class c, aclexplode(c.relacl) a
              WHERE c.oid IN ('search_asks'::regclass, 'ordinary_questions'::regclass) AND a.grantee <> c.relowner LOOP
        EXECUTE format('REVOKE ALL ON %s FROM %s', r.named, CASE WHEN r.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
    END LOOP;
END $$;
REVOKE ALL ON search_asks, ordinary_questions FROM grafana_ro;
