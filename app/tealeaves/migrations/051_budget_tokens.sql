-- About how many tokens a job waiting for the outside model budget needs (#283), so it is released once they fit and not
-- over and over. Empty when it isn't known.
ALTER TABLE jobs ADD COLUMN budget_tokens bigint;
