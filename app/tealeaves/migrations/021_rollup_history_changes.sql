-- The rollups history keeps only what changed (#103). A rebuild used to copy every rollup into this table, so it
-- held a full copy of each of the last 20 runs. Now it copies only the rows a rebuild changes or removes, and
-- replaced_by is the run that did: such a row was the figure from run_id up to, not including, replaced_by.
-- Rows written before this have no replaced_by and stay what they were, a full copy of their run, until they age
-- out. Nothing is rewritten here.
ALTER TABLE metric_rollups_history ADD COLUMN replaced_by bigint;
