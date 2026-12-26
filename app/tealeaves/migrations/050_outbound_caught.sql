-- How many names, places and the like a send held that only the checks before sending found (#226): the name finder,
-- the name model or the extra check, beyond the names tealeaves already knew. A count, never the names. NULL for what
-- was sent before this was counted.
ALTER TABLE outbound_log ADD COLUMN caught integer;
