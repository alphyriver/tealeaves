-- Regression check (#86): compare a candidate analysis run with a pinned baseline run.
-- Each model call now names the run it was part of, whether its reply was valid JSON matching the schema, and how
-- long it took, so a report can give tokens and seconds per call and JSON validity for each run.
ALTER TABLE llm_usage ADD COLUMN run_id bigint REFERENCES analysis_runs(id) ON DELETE SET NULL;
ALTER TABLE llm_usage ADD COLUMN valid boolean;      -- NULL for calls that don't ask for JSON (embeddings)
ALTER TABLE llm_usage ADD COLUMN seconds real;
CREATE INDEX llm_usage_run ON llm_usage (run_id) WHERE run_id IS NOT NULL;

-- One report per check, kept with the candidate run (the newest run it compared). Counts and scores only, never
-- message text: the report holds metric names, person and session ids, numbers and shares.
CREATE TABLE regression_reports (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    baseline        text NOT NULL,           -- the runs as given, e.g. 41 or 40-52
    candidate       text NOT NULL,
    baseline_runs   bigint[] NOT NULL,
    candidate_runs  bigint[] NOT NULL,
    candidate_run   bigint REFERENCES analysis_runs(id) ON DELETE CASCADE,
    passed          boolean NOT NULL,
    tolerances      jsonb NOT NULL DEFAULT '{}',
    report          jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX regression_reports_candidate ON regression_reports (candidate_run, id DESC);
GRANT SELECT ON regression_reports TO grafana_ro;
