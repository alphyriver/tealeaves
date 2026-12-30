-- How many rows a long list shows for an account (#600), one choice for every list. Empty until the account chooses, and then
-- one of the numbers in the lists' footer (api/pages/shared.py).
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS list_rows smallint;
