-- Claude rates politeness too (#38): a Claude batch of English conversations, each side's politeness rated 1 to 5
-- from the pseudonymised conversation, set against the word-list score (Danescu-Niculescu-Mizil et al. 2013) of
-- the same side's English messages in that conversation.
ALTER TABLE check_batches DROP CONSTRAINT check_batches_kind_check;
ALTER TABLE check_batches ADD CONSTRAINT check_batches_kind_check
    CHECK (kind IN ('pairs', 'sentiment', 'session_labels', 'short_sessions', 'traits', 'politeness'));
