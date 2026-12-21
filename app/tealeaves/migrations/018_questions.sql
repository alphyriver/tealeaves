-- Questions about your chats (#68), answered by your own model from the conversation summaries. The question and
-- its filters are kept here; the answer is a finding (kind 'answer') with its model, prompt version, run and the
-- conversations it read, so it is kept and traced as other findings are. Never sent out and not in MCP; the Grafana
-- role can't read the questions. Deleting a question deletes its answer; forgetting a person or deleting a chat deletes the
-- questions whose answers read their conversations.
CREATE TABLE questions (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    question         text NOT NULL,
    person_id        bigint REFERENCES persons(id) ON DELETE CASCADE,   -- only conversations with this person
    date_from        date,
    date_to          date,
    job_id           bigint REFERENCES jobs(id) ON DELETE SET NULL,
    finding_id       bigint REFERENCES findings(id) ON DELETE SET NULL,
    read_session_ids bigint[] NOT NULL DEFAULT '{}',                    -- every conversation the answer read
    asked_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX questions_asked ON questions (asked_at DESC);
REVOKE ALL ON questions FROM grafana_ro;
