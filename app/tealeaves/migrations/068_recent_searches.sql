-- The last searches of each account (#295), for the list under the search box. search_history.py keeps the newest ten of an
-- account, and Forget and deleting a chat empty the table. The nightly backup leaves its rows out (postgres/backup.sh).
CREATE TABLE recent_searches (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id  bigint NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    typed       text NOT NULL,
    searched_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX recent_searches_account ON recent_searches (account_id);

-- No planner statistics on what was typed: they would hold it after its row is gone.
ALTER TABLE recent_searches ALTER typed SET STATISTICS 0;

-- Each account's own choice. This one is in the backup.
ALTER TABLE accounts ADD COLUMN keep_searches boolean NOT NULL DEFAULT true;

-- Nobody but the app reads it: not the dashboards' role, nor a role that you gave every new table to.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT DISTINCT a.grantee FROM pg_class c, aclexplode(c.relacl) a
              WHERE c.oid = 'recent_searches'::regclass AND a.grantee <> c.relowner LOOP
        EXECUTE format('REVOKE ALL ON recent_searches FROM %s', CASE WHEN r.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
    END LOOP;
END $$;
REVOKE ALL ON recent_searches FROM grafana_ro;
