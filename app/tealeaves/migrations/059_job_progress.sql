-- What a job that goes on later keeps until it ends: how far it got, and the answers that were paid for.

-- A summary job that gave way to a question or to indexing (#429): counts, and the conversations that the model couldn't
-- summarise, so that the job doesn't ask for them again when it carries on.
ALTER TABLE jobs ADD COLUMN progress jsonb;

-- The outside model's answers to the calls a job has made (#477). When the job stops before its last call, it goes on from
-- there and none is paid for twice. An answer is kept as it came, with stand-ins in place of names. No page or tool reads
-- this table. They go when the job ends (jobs.finish).
CREATE TABLE outside_answers (
    job_id      bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    key         text NOT NULL,                 -- SHA-256 of the request, its schema and the model
    answer      jsonb NOT NULL,
    person_ids  bigint[] NOT NULL DEFAULT '{}',  -- who and which conversations the request was made from, so that Forget
    session_ids bigint[] NOT NULL DEFAULT '{}',  -- and deleting a chat delete the answer
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, key)
);
REVOKE ALL ON outside_answers FROM grafana_ro;
