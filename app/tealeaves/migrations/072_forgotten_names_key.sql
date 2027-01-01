-- Which pseudonym.key each hash of a forgotten person's name needs (#598), as their ids say it (#596): a text that leaves waits
-- while a name can't be looked for. Those that are here already get theirs at the first start.
ALTER TABLE forgotten_name_hashes ADD COLUMN key_mark text;
