-- Which messages were read for whether they settled a saved follow-up (#484), one by one. follow_ups.checked_to said how far
-- in time they were read, so a message that came in later but was sent earlier, or at that very time, was never read.
-- checked_to stays as it was saved: it is only where reading starts for a follow-up whose own message is gone.
CREATE TABLE follow_up_reads (
    follow_up_id bigint NOT NULL REFERENCES follow_ups(id) ON DELETE CASCADE,
    message_id   bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    PRIMARY KEY (follow_up_id, message_id)
);
CREATE INDEX follow_up_reads_message ON follow_up_reads (message_id);

-- What was read before this update isn't read again. Every message here now that was sent up to checked_to counts as read,
-- also one that was skipped because it came in late, and one in a chat that is left out: nothing says which those are, and
-- one answered with "Still open" must not come back. A follow-up that was never checked has nothing read.
INSERT INTO follow_up_reads (follow_up_id, message_id)
SELECT u.id, m.id FROM follow_ups u
CROSS JOIN LATERAL (SELECT max(s.sent_at) AS at FROM follow_up_messages l JOIN messages s ON s.id = l.message_id
                    WHERE l.follow_up_id = u.id AND l.role = 'source' AND s.chat_id = u.chat_id) source
JOIN chats ch ON ch.counterpart_person_id = u.person_id AND ch.kind = 'direct'
JOIN messages m ON m.chat_id = ch.id AND m.sent_at BETWEEN coalesce(source.at, u.checked_to) AND u.checked_to
WHERE coalesce(m.media_type, '') <> 'service' AND (source.at IS NULL OR u.checked_to > source.at);

REVOKE ALL ON follow_up_reads FROM grafana_ro;
