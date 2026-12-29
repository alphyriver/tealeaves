-- Your own names and usernames, from an export's account information and the connected Telegram account (#548). The anonymiser
-- replaces them with Self. Nobody else's are here, and the dashboards' role can't read them.
CREATE TABLE own_names (
    user_id  bigint NOT NULL,       -- the Telegram account that has it
    kind     text NOT NULL CHECK (kind IN ('name', 'username')),
    value    text NOT NULL,
    kept_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, kind, value)
);
REVOKE ALL ON own_names FROM grafana_ro;

-- The numbers of new stand-ins (#487). A sequence never gives a number twice, also not to two transactions at once or after
-- the row that had it was deleted. Each goes on after the highest number in use, and starts again when its table is emptied.
DO $$
DECLARE
    prefix text;
    highest bigint;
BEGIN
    FOREACH prefix IN ARRAY ARRAY['Person', 'Place', 'Org', 'Handle', 'Name'] LOOP
        SELECT coalesce(max(substring(token FROM '_([0-9]+)$')::bigint), 0) INTO highest
            FROM pseudonyms WHERE token ~ ('^' || prefix || '_[0-9]{1,18}$');
        EXECUTE format('CREATE SEQUENCE %I OWNED BY pseudonyms.token', 'pseudonym_numbers_' || lower(prefix));
        PERFORM setval('pseudonym_numbers_' || lower(prefix), highest + 1, false);
    END LOOP;
END $$;
