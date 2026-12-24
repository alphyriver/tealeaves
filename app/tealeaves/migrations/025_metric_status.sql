-- How far each metric has been checked (#36): a row each time a metric's status or figure changes, kept with the
-- run (and the check batch) it was worked out after. Worked out from stored results, never typed in.
CREATE TABLE metric_status (
    id        bigserial PRIMARY KEY,
    metric    text NOT NULL,
    status    text NOT NULL CHECK (status IN ('descriptive', 'unchecked', 'agree', 'disagree')),
    figure    jsonb,
    run_id    bigint REFERENCES analysis_runs(id) ON DELETE SET NULL,
    batch_id  bigint REFERENCES check_batches(id) ON DELETE SET NULL,
    at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX metric_status_metric ON metric_status (metric, id DESC);
CREATE INDEX metric_status_run ON metric_status (run_id);
