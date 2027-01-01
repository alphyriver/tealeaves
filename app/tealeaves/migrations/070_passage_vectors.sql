-- The index by meaning (#295): for each passage of messages (065) what the search model made of its text.
-- passage_vectors.py fills it. A vector goes with its passage, whatever takes that out: a delete, a Forget, someone kept out,
-- an edit or a new splitting. No index for nearest neighbours: a search compares the bits of every passage that it may
-- find, and the best of those again by the whole vector, so that no filter can hide a match.
--
-- It is made from the messages and can be made again from them, so the nightly backup leaves its rows out (postgres/backup.sh).
CREATE TABLE passage_vectors (
    passage_id         bigint PRIMARY KEY REFERENCES passages(id) ON DELETE CASCADE,
    embedding_model_id bigint NOT NULL REFERENCES embedding_models(id),  -- vectors of two models can't be compared
    bits               bit(1024),       -- the sign of each number, next to the row: all that most of a search reads
    vector             halfvec(1024),   -- apart from the row. Neither where the model took no vector of this text
    CHECK ((bits IS NULL) = (vector IS NULL))
);
ALTER TABLE passage_vectors ALTER vector SET STORAGE EXTERNAL;
-- No planner statistics on what was made from messages: the search doesn't need them.
ALTER TABLE passage_vectors ALTER vector SET STATISTICS 0, ALTER bits SET STATISTICS 0;

-- Nobody but the app reads this: not the dashboards' role, nor a role that you gave every new table to.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT DISTINCT a.grantee FROM pg_class c, aclexplode(c.relacl) a
              WHERE c.oid = 'passage_vectors'::regclass AND a.grantee <> c.relowner LOOP
        EXECUTE format('REVOKE ALL ON passage_vectors FROM %s', CASE WHEN r.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
    END LOOP;
END $$;
REVOKE ALL ON passage_vectors FROM grafana_ro;
