-- The dashboards and the report notebooks count days in the app's time zone (#618). The app keeps the zone that it
-- uses, wherever that is set, in its own state at every start (db.note_timezone). This view shows the dashboards' role
-- that name and no other setting. Always one row: UTC, the app's own default, until a start has kept one.
CREATE VIEW grafana.app_timezone AS
    SELECT coalesce((SELECT value #>> '{}' FROM public.settings WHERE key = 'state.timezone'), 'UTC') AS name;

GRANT SELECT ON grafana.app_timezone TO grafana_ro;
