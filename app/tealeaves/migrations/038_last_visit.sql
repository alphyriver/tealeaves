-- "Since your last visit" on the Overview (#222): when each account last opened it, and the visit before that.
-- Written at most once an hour per account, when a new visit starts.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS seen_at timestamptz;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS seen_before timestamptz;
