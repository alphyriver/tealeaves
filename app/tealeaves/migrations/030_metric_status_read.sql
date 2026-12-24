-- The report notebooks (#9) read through the dashboards' role. How far each metric has been checked is numbers
-- only (a status, rank agreement or kappa, how many people or conversations, the models compared), so that role
-- may read it too. Claude's answers themselves (check_items) stay out of its reach.
GRANT SELECT ON metric_status TO grafana_ro;
