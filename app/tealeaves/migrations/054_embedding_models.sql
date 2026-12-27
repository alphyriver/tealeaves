-- Which model made each search vector (#390). Vectors were kept under the gateway's name for the embedding model
-- (local-embed), which stays the same when another model is put behind it, so vectors of two models were compared
-- as if one had made them. name is the model the gateway sends that name to; revision is what the model server
-- says about its weights, where it says anything. current_since is when it was last found in place: the newest is the
-- model in use, and a row without one was only seen in the record of an earlier run. alias is the gateway's name for it
-- then: what is known of the model behind one name says nothing about another name's.
CREATE TABLE embedding_models (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          text NOT NULL,
    revision      text,
    first_seen    timestamptz NOT NULL DEFAULT now(),
    current_since timestamptz,
    alias         text,
    UNIQUE NULLS NOT DISTINCT (name, revision)
);
REVOKE ALL ON embedding_models FROM grafana_ro;

-- Empty for a vector made before this. The worker fills those in the first time it reads which model is in place
-- (tealeaves/embedding.py), as only the gateway knows that. Until then they are used as before.
ALTER TABLE embeddings ADD COLUMN embedding_model_id bigint REFERENCES embedding_models(id);
