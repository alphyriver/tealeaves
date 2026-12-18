-- Run records: which code, settings, models and prompt or metric versions produced each result.
CREATE TABLE analysis_runs (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind          text NOT NULL,             -- rollups, or an LLM job type (session_summary, person_labels, ...)
    job_id        bigint REFERENCES jobs(id) ON DELETE SET NULL,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'held')),
    code_version  text NOT NULL,             -- git commit, '-dirty' if the checkout had local changes
    config_hash   text NOT NULL,             -- sha256 of config, first 16 hex characters
    config        jsonb NOT NULL,            -- timezone, filters, analysis and anonymiser settings used
    models        jsonb NOT NULL DEFAULT '{}',
    versions      jsonb NOT NULL DEFAULT '{}', -- metric definition (stats) and prompt versions
    result        jsonb,
    pinned        boolean NOT NULL DEFAULT false, -- pinned runs keep their rollup history forever
    notes         text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz
);
CREATE INDEX analysis_runs_kind ON analysis_runs (kind, started_at DESC);

ALTER TABLE metric_rollups ADD COLUMN run_id bigint REFERENCES analysis_runs(id) ON DELETE SET NULL;
ALTER TABLE findings ADD COLUMN run_id bigint REFERENCES analysis_runs(id) ON DELETE SET NULL;
CREATE INDEX findings_run ON findings (run_id);

-- Earlier rollups, copied here before each rebuild replaces them.
CREATE TABLE metric_rollups_history (
    run_id       bigint REFERENCES analysis_runs(id) ON DELETE CASCADE,
    person_id    bigint REFERENCES persons(id) ON DELETE CASCADE,
    chat_id      bigint REFERENCES chats(id) ON DELETE CASCADE,
    scope        text NOT NULL,
    period       text NOT NULL,
    period_start date NOT NULL,
    metric       text NOT NULL,
    value        double precision,
    created_at   timestamptz NOT NULL,
    archived_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX metric_rollups_history_run ON metric_rollups_history (run_id);
CREATE INDEX metric_rollups_history_metric ON metric_rollups_history (metric, period, period_start);

-- Grafana may chart run history, but not read the stored settings (they can name excluded people).
GRANT SELECT (id, kind, job_id, status, code_version, config_hash, models, versions, result, pinned, notes,
              started_at, finished_at)
    ON analysis_runs TO grafana_ro;
GRANT SELECT ON metric_rollups_history TO grafana_ro;
