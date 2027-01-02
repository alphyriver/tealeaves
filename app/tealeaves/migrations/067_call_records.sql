-- The records of what connected apps asked for keep no words that an app sent: since this release a new record has none, and this
-- does the same to those made before. In their place comes how long they were. It also takes the quotes out of why an answer to a
-- check was refused, which could repeat words of that answer. It can't be undone.
--
--   * What stays: stand-ins that are in use, numbers of up to 5 digits, yes or no, the names of metrics that there are, a task of
--     a check, and the words that a tool offers to choose from. The same rule as tokens.kept_args().
--   * A text was cut to 64 characters when it was recorded, so a length of 64 can stand for a longer one.
--   * Why a call was refused (detail) changes only where it starts with "the answer doesn't match answer_schema:": that much stays.
--   * No row goes, and no column but args and detail changes. Running the two updates again changes nothing.
--
-- It also adds the table app_summaries, empty: what the search of a connected app compares with (app_index.py).

-- The names of metrics, once: metric_rollups has a row for each of them, each person and each period
CREATE TEMP TABLE metric_names ON COMMIT DROP AS
SELECT DISTINCT n FROM (SELECT DISTINCT metric FROM metric_rollups) m, unnest(ARRAY[metric, regexp_replace(metric, '\.(sent|received)$', '')]) n;
CREATE UNIQUE INDEX ON metric_names (n);
ANALYZE metric_names;

ANALYZE mcp_calls (id);  -- Postgres may have looked last when there was none, and would then compare every record with every other

CREATE TEMP TABLE kept_args ON COMMIT DROP AS
WITH given AS (  -- every argument; one that no tool has counts as "other"
    SELECT c.id, e.value, CASE WHEN e.key IN ('person', 'compare_with', 'owner', 'status', 'period', 'window_days', 'limit', 'batch',
                                              'tracked_only', 'cursor', 'metrics', 'kind', 'task', 'query', 'answer', 'model')
                               THEN e.key ELSE 'other' END AS k
      FROM mcp_calls c, jsonb_each(CASE jsonb_typeof(c.args) WHEN 'object' THEN c.args ELSE '{}' END) e
), one AS (  -- and every part of a list of people or metrics
    SELECT id, k, value AS v, NULL::bigint AS n FROM given WHERE NOT (jsonb_typeof(value) = 'array' AND k IN ('compare_with', 'metrics'))
    UNION ALL
    SELECT id, k, x, n FROM given, jsonb_array_elements(CASE jsonb_typeof(value) WHEN 'array' THEN value ELSE '[]' END)
                                   WITH ORDINALITY l(x, n) WHERE k IN ('compare_with', 'metrics')
), kept AS (
    SELECT o.id, o.k, o.n, CASE
        WHEN jsonb_typeof(v) IN ('null', 'boolean') OR v = '""' THEN v
        WHEN jsonb_typeof(v) = 'object' AND v - 'characters' = '{}' AND v->>'characters' ~ '^[0-9]{1,5}$'
             AND jsonb_typeof(v->'characters') = 'number' THEN v
        WHEN jsonb_typeof(v) = 'number' AND k IN ('window_days', 'limit', 'batch') AND v #>> '{}' ~ '^[0-9]{1,5}$' THEN v
        WHEN jsonb_typeof(v) = 'string' AND CASE k
            WHEN 'person' THEN p.token IS NOT NULL OR v #>> '{}' IN ('all', 'Self', 'someone forgotten')
            WHEN 'compare_with' THEN p.token IS NOT NULL OR v #>> '{}' IN ('Self', 'someone forgotten')
            WHEN 'metrics' THEN m.n IS NOT NULL
            WHEN 'owner' THEN v #>> '{}' IN ('me', 'them', 'any')
            WHEN 'status' THEN v #>> '{}' IN ('open', 'done', 'dropped', 'any')
            WHEN 'period' THEN v #>> '{}' IN ('day', 'week', 'month', 'quarter')
            WHEN 'cursor' THEN v #>> '{}' ~ '^[0-9]{1,5}$'
            WHEN 'task' THEN v #>> '{}' ~ '^C[0-9]{1,6}(\.[12])?$'
            WHEN 'kind' THEN lower(v #>> '{}') ~ ('^(check_(labels|short|pairs|traits|politeness)|conversation labels'
                                                   || '|(short conversation|summary pair|trait rating|politeness rating)s?)$')
            ELSE false END THEN v
        ELSE jsonb_build_object('characters', least(char_length(v #>> '{}'), 99999)) END AS v
      FROM one o
      LEFT JOIN metric_names m ON o.k = 'metrics' AND m.n = o.v #>> '{}'
      LEFT JOIN pseudonyms p ON o.k IN ('person', 'compare_with') AND p.kind = 'person' AND p.token = o.v #>> '{}'
                                AND p.token ~ '^Person_[0-9]{3,}$'
), whole AS (
    SELECT id, k, v FROM kept WHERE n IS NULL
    UNION ALL
    SELECT id, k, jsonb_agg(v ORDER BY n) FROM kept WHERE n IS NOT NULL GROUP BY id, k
    UNION ALL
    SELECT id, k, '[]' FROM given WHERE value = '[]' AND k IN ('compare_with', 'metrics')
)
SELECT id, jsonb_object_agg(k, v) AS args FROM whole GROUP BY id;
ANALYZE kept_args;

UPDATE mcp_calls c SET args = coalesce(k.args, '{}')
  FROM mcp_calls same LEFT JOIN kept_args k USING (id)
 WHERE c.id = same.id AND c.args IS DISTINCT FROM coalesce(k.args, '{}');

UPDATE mcp_calls SET detail = 'the answer doesn''t match answer_schema'
 WHERE status = 'refused' AND starts_with(detail, 'the answer doesn''t match answer_schema:');

ANALYZE mcp_calls;  -- so that what Postgres notes about these columns is about what they hold now

-- One row for each summary that an app may read: its text with stand-ins, and the vector of that text, which the search of connected
-- apps uses. Without a text it is one that couldn't be checked when it was tried. It goes with its conversation and its summary.
CREATE TABLE IF NOT EXISTS app_summaries (
    session_id         bigint PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    finding_id         bigint NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    words              text,
    mark               text,          -- a keyed hash: another one once the names in the summary are read in another way
    vector             vector(1024),
    model              text,          -- the gateway's name for the embedding model, as in embeddings
    embedding_model_id bigint REFERENCES embedding_models(id),
    tried_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS app_summaries_finding ON app_summaries (finding_id);
REVOKE ALL ON app_summaries FROM grafana_ro;
