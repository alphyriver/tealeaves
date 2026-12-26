-- When the model last couldn't summarise a conversation. The next run asks for the others first, so a few that
-- always fail can't keep the rest of their chat waiting (#341). Empty again once it has a summary or its messages change.
ALTER TABLE sessions ADD COLUMN summary_failed_at timestamptz;
