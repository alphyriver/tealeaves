-- tealeaves holds only what the models make (#232). #39 and #150 took human input off the pages: the mood
-- check-in, your closeness and trait ratings of people, and the checks you labelled yourself. What was saved before
-- then stayed, unshown and unused; it goes now. Export it first with pg_dump if you want to keep it.
DROP TABLE IF EXISTS mood_entries;
DROP TABLE IF EXISTS ratings;
-- every check is the reviewing model's now: batches you labelled go (their items with them), and so does the column
-- that told the two apart
DELETE FROM check_batches WHERE labeller <> 'reviewer';
ALTER TABLE check_batches DROP COLUMN labeller;
ALTER TABLE check_items DROP COLUMN labelled_by;
