-- What each import found, read and left out, and why (#404), counted when it ended, so a setting changed later doesn't
-- rewrite it. Counts, dates, reasons and the ids of people with the same name; no names, titles or text. Null for an
-- import from before this, or one that ended before it could count.
ALTER TABLE imports ADD COLUMN report jsonb;
