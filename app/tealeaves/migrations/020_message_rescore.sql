-- Which messages need a mood score is kept in a small table of its own (#106), not as a flag on messages. The
-- flag made one rescore rewrite every message twice (set, then cleared), and as it had a partial index each update
-- also wrote all of messages' indexes. Now a rescore adds a row per message here and scoring deletes it, so
-- messages, the widest table, isn't written at all.
CREATE TABLE message_rescore (
    message_id bigint PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE
);

INSERT INTO message_rescore (message_id)
SELECT id FROM messages
WHERE needs_rescore AND body IS NOT NULL AND coalesce(media_type, '') <> 'service';

DROP INDEX messages_rescore;
ALTER TABLE messages DROP COLUMN needs_rescore;  -- no table rewrite; grafana_ro's grant on the column goes with it

-- A new message with text, or a message whose text changed (an edit), waits for a score, whichever code wrote it.
CREATE FUNCTION queue_message_rescore() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.body IS NOT NULL AND coalesce(NEW.media_type, '') <> 'service' THEN
        INSERT INTO message_rescore (message_id) VALUES (NEW.id) ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER messages_rescore_new AFTER INSERT ON messages
    FOR EACH ROW EXECUTE FUNCTION queue_message_rescore();
CREATE TRIGGER messages_rescore_edited AFTER UPDATE OF body ON messages
    FOR EACH ROW WHEN (OLD.body IS DISTINCT FROM NEW.body) EXECUTE FUNCTION queue_message_rescore();
