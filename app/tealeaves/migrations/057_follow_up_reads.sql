-- Which messages were read for whether they settled a saved follow-up (#484). follow_ups.checked_to said how far in time they
-- were read, so a message that came in later but was sent earlier, or at that very time, was never read. checked_to stays
-- as it was saved: it is only where reading starts for a follow-up whose own message is gone.

-- How far a chat was read for a follow-up: every message up to read_id, in the order they came in. With a time in until,
-- only those sent up to then.
CREATE TABLE follow_up_read_to (
    follow_up_id bigint NOT NULL REFERENCES follow_ups(id) ON DELETE CASCADE,
    chat_id      bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    read_id      bigint NOT NULL,   -- a message's id; that message can be gone
    until        timestamptz,
    PRIMARY KEY (follow_up_id, chat_id)
);
CREATE INDEX follow_up_read_to_chat ON follow_up_read_to (chat_id);

-- The messages read beyond that, one by one, until the ones between them are read too.
CREATE TABLE follow_up_reads (
    follow_up_id bigint NOT NULL REFERENCES follow_ups(id) ON DELETE CASCADE,
    message_id   bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    PRIMARY KEY (follow_up_id, message_id)
);
CREATE INDEX follow_up_reads_message ON follow_up_reads (message_id);

-- The messages the owner said didn't settle a follow-up ("Still open"), by what they are and not by their id, so that it
-- holds for a copy in another chat and after a new import. No text is kept. With another pseudonym.key none of them match
-- any more.
CREATE TABLE follow_up_rejections (
    follow_up_id bigint NOT NULL REFERENCES follow_ups(id) ON DELETE CASCADE,
    sent_at      timestamptz NOT NULL,  -- to the second, as an export and a pull may differ below it
    is_me        boolean NOT NULL,
    text_hash    text NOT NULL,         -- HMAC-SHA256 of the follow-up's id and the text, with a key from pseudonym.key
    PRIMARY KEY (follow_up_id, sent_at, is_me, text_hash)
);

-- What was read before this update isn't read again. Every message here now that was sent up to checked_to counts as read,
-- also one that was skipped because it came in late, and one in a chat that is left out: nothing says which those are. A
-- follow-up that was never checked has nothing read, and a closed one isn't checked.
INSERT INTO follow_up_read_to (follow_up_id, chat_id, read_id, until)
SELECT u.id, last.chat_id, last.id, u.checked_to FROM follow_ups u
CROSS JOIN LATERAL (SELECT max(s.sent_at) AS at FROM follow_up_messages l JOIN messages s ON s.id = l.message_id
                    WHERE l.follow_up_id = u.id AND l.role = 'source' AND s.chat_id = u.chat_id) source
JOIN (SELECT ch.id AS chat_id, ch.counterpart_person_id, max(m.id) AS id FROM chats ch JOIN messages m ON m.chat_id = ch.id
      WHERE ch.kind = 'direct' AND ch.counterpart_person_id IN (SELECT person_id FROM follow_ups)
      GROUP BY ch.id) last ON last.counterpart_person_id = u.person_id
WHERE u.state IN ('kept', 'snoozed') AND (source.at IS NULL OR u.checked_to > source.at);

REVOKE ALL ON follow_up_read_to, follow_up_reads, follow_up_rejections FROM grafana_ro;
