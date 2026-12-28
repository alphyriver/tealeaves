-- Which model stood behind your own model's name when a run began (#411): what the model gateway sent that name to, and
-- what the model server said of its weights. Findings keep the gateway's name (local-reader), which stays the same when
-- another model is put behind it. Empty where the gateway didn't answer.
ALTER TABLE analysis_runs ADD COLUMN reader_model text, ADD COLUMN reader_revision text;

-- Earlier runs kept the gateway's whole list. Their revision stays empty, which counts as the same weights.
UPDATE analysis_runs r SET reader_model = (
    SELECT string_agg(DISTINCT e->>'model' COLLATE "C", ' and ' ORDER BY e->>'model' COLLATE "C")
    FROM jsonb_array_elements(r.models->'litellm') e
    WHERE e->>'alias' = coalesce(r.config #>> '{analysis,models,local}', 'local-reader') AND e->>'model' <> '')
WHERE jsonb_typeof(r.models->'litellm') = 'array';
