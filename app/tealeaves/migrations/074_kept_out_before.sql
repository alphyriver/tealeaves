-- Whether someone was kept out when they became you, by a yes or by their id: taking them back keeps them out again (#547).
-- NULL: from before this, so the page says to look. Nothing kept you out of your own, so a new handle has false.
ALTER TABLE handles ADD COLUMN kept_out boolean;
ALTER TABLE handles ALTER COLUMN kept_out SET DEFAULT false;
