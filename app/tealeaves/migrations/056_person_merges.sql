-- Merges of people (#406): when, and what each entry held before, so a merge can be looked up later. One row per merge, on
-- the person who was kept; it goes with them, and Forget deletes it.
CREATE TABLE person_merges (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id  bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    merged_at  timestamptz NOT NULL DEFAULT now(),
    entries    jsonb NOT NULL   -- [{"name", "kept", "by_id", "messages", "chats"}], the one kept first
);
CREATE INDEX person_merges_person ON person_merges (person_id);

REVOKE ALL ON person_merges FROM grafana_ro;
