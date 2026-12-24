-- The analysis log (#9): a question and what you expect, written before you look, with the run it is about and,
-- later, what you found. The question and expectation can't be changed once saved, so the log shows what was
-- expected before the data was opened. Your own words, so the dashboards' role can't read them.
CREATE TABLE analysis_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    question    text NOT NULL,
    expectation text NOT NULL,
    run_id      bigint REFERENCES analysis_runs(id) ON DELETE SET NULL,
    finding     text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    found_at    timestamptz
);
CREATE INDEX analysis_log_run ON analysis_log (run_id) WHERE run_id IS NOT NULL;
REVOKE ALL ON analysis_log FROM grafana_ro;
