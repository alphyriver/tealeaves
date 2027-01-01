-- The roles that tealeaves' database grants to (#276). A dump of one database, such as the nightly backup, holds
-- its tables and their grants but not the roles, which belong to the whole server, so a restore on a new server
-- fails at the first grant to a role that isn't there. The image runs this file on its first start with an empty
-- data folder. Run it by hand before restoring into a server made any other way. It is safe to run again.
-- The password is set when the app starts (db.migrate, from secrets/grafana_db_password). docs/guides/restoring.md.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro') THEN
        CREATE ROLE grafana_ro LOGIN;
    END IF;
END $$;
