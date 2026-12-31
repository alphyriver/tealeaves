-- The index of the words in your messages (#295), for a search by words. search_index.py fills it after each import; what
-- must never stay in it is taken out here, whichever code deletes, edits or keeps out, in the same transaction.
--
-- It is made from the messages and can be made again from them, so the nightly backup leaves the rows of these tables out
-- (postgres/backup.sh). The two large indexes, on passages.words and for spelling on search_words.word, are made once the
-- first fill is done (search_index.indexes): filled row by row they write about eight times as much.
--
-- db.migrate() says it in the app's words where the extension can't be made. It comes with Postgres.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- A few neighbouring messages of one conversation and the words in them, each word once and without its place.
CREATE TABLE passages (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id          bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    session_id       bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    first_message_id bigint NOT NULL,
    last_message_id  bigint NOT NULL,
    started_at       timestamptz NOT NULL,    -- when the first and the last of them were sent
    ended_at         timestamptz NOT NULL,
    message_count    integer NOT NULL,
    words            tsvector NOT NULL
);
CREATE INDEX passages_session ON passages (session_id);
CREATE INDEX passages_chat_time ON passages (chat_id, started_at);

-- What a conversation's passages were made from: sessions.content_hash, and the version of the splitting. A conversation
-- without a row, or with another hash or version, is indexed (again). next_*: where a long one goes on that isn't done.
CREATE TABLE passage_sessions (
    session_id      bigint PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    content_hash    text NOT NULL,
    version         integer NOT NULL,
    next_sent_at    timestamptz,
    next_message_id bigint
);

-- Every different word, and in how many passages it is: for how rare it is, and for its other spellings. No link to anyone.
CREATE TABLE search_words (
    word     text COLLATE "C" PRIMARY KEY,  -- compared by its bytes: a language's own order is slow, and changes with the system
    passages bigint NOT NULL
) WITH (fillfactor = 70);  -- so that a new count finds room beside the old one, and no index is written for it

-- What isn't added to those counts yet: the words of the passages that the job stored lately, which adds them up now and
-- then, as doing it for each of its parts would write the common words again and again. Whatever takes a passage out adds
-- all of it up as its transaction ends, so no word stays here either that is in no passage.
CREATE TABLE search_words_due (
    words  text[] NOT NULL,
    counts bigint[] NOT NULL  -- all above 0, or all below
);

-- No planner statistics on the columns of words: the search doesn't need them.
ALTER TABLE passages ALTER words SET STATISTICS 0;
ALTER TABLE search_words ALTER word SET STATISTICS 0;
ALTER TABLE search_words_due ALTER words SET STATISTICS 0;

-- Nobody but the app reads these: not the dashboards' role, nor a role that you gave every new table to.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT DISTINCT c.oid::regclass AS named, a.grantee FROM pg_class c, aclexplode(c.relacl) a
              WHERE c.oid IN ('passages'::regclass, 'passage_sessions'::regclass, 'search_words'::regclass, 'search_words_due'::regclass)
                AND a.grantee <> c.relowner LOOP
        EXECUTE format('REVOKE ALL ON %s FROM %s', r.named, CASE WHEN r.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
    END LOOP;
END $$;
REVOKE ALL ON passages, passage_sessions, search_words, search_words_due FROM grafana_ro;

-- ---------- the counts of the words

CREATE FUNCTION search_words_note() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO search_words_due (words, counts)
    SELECT array_agg(word), array_agg(n) FROM (
        SELECT word, CASE TG_OP WHEN 'DELETE' THEN -count(*) ELSE count(*) END AS n
          FROM changed, unnest(tsvector_to_array(changed.words) COLLATE "C") AS word GROUP BY word) t
    HAVING count(*) > 0;
    RETURN NULL;
END $$;
CREATE TRIGGER passages_added AFTER INSERT ON passages REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION search_words_note();
CREATE TRIGGER passages_gone AFTER DELETE ON passages REFERENCING OLD TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION search_words_note();

CREATE FUNCTION search_words_count() RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    these text[];
    more bigint[];
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('tealeaves.search_words', 0));  -- one after the other
    WITH due AS (DELETE FROM search_words_due RETURNING words, counts)
    SELECT array_agg(word), array_agg(n) INTO these, more FROM (
        SELECT word, sum(n)::bigint AS n FROM due, unnest(due.words COLLATE "C", due.counts) AS u(word, n) GROUP BY word HAVING sum(n) <> 0) t;
    MERGE INTO search_words s USING unnest(these, more) AS d(word, n) ON s.word = d.word COLLATE "C"
        WHEN MATCHED AND s.passages + d.n <= 0 THEN DELETE
        WHEN MATCHED THEN UPDATE SET passages = s.passages + d.n
        WHEN NOT MATCHED AND d.n > 0 THEN INSERT (word, passages) VALUES (d.word, d.n);
END $$;

-- As the transaction ends, so that one which takes passages out holds no word meanwhile that another waits for, and no two
-- of them can wait for each other. The first row of several has all of them counted.
CREATE FUNCTION search_words_left() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM search_words_due WHERE counts[1] < 0) THEN
        PERFORM search_words_count();
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER search_words_left AFTER INSERT ON search_words_due DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.counts[1] < 0) EXECUTE FUNCTION search_words_left();

-- ---------- what goes at once

-- One lock for all: the job holds it while it reads some conversations and stores their passages, and whatever takes
-- something out of the index holds it from then until its transaction ends. So nothing is stored that was just taken out,
-- and no two of them wait for each other's rows. When each takes it: chats.hold_words.
CREATE FUNCTION search_index_hold() RETURNS void LANGUAGE sql AS
$$ SELECT pg_advisory_xact_lock(hashtextextended('tealeaves.search_index', 0)) $$;

-- The note goes that the conversations with these messages are indexed, and with passages_too each passage that has one of
-- them. Conversations of one chat never overlap, and a passage lies within its own, so it is looked for in one only.
CREATE FUNCTION search_index_out(chats bigint[], ats timestamptz[], messages bigint[], passages_too boolean) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM search_index_hold();
    WITH hit AS MATERIALIZED (
        SELECT s.id AS session_id, g.at, g.message FROM unnest(chats, ats, messages) AS g(chat, at, message) CROSS JOIN LATERAL (
            SELECT id FROM sessions WHERE chat_id = g.chat AND started_at <= g.at ORDER BY started_at DESC LIMIT 1) s),
    noted AS (DELETE FROM passage_sessions WHERE session_id IN (SELECT session_id FROM hit)),
    -- In the order of time: a passage's start, the messages, a passage's end. The messages counted by its end and not yet
    -- by its start are in it. Looking at each passage for each message would take the square of a long conversation.
    line AS (
        SELECT session_id, at, message, 1 AS kind, NULL::bigint AS passage FROM hit WHERE passages_too
        UNION ALL
        SELECT p.session_id, e.at, e.message, e.kind, p.id FROM passages p CROSS JOIN LATERAL (
            VALUES (p.started_at, p.first_message_id, 0), (p.ended_at, p.last_message_id, 2)) e(at, message, kind)
         WHERE passages_too AND p.session_id IN (SELECT session_id FROM hit)),
    counted AS (
        SELECT passage, count(*) FILTER (WHERE kind = 1) OVER (PARTITION BY session_id ORDER BY at, message, kind) AS n FROM line)
    DELETE FROM passages WHERE id IN (SELECT passage FROM counted WHERE passage IS NOT NULL GROUP BY passage HAVING max(n) > min(n));
END $$;

CREATE FUNCTION search_index_messages_gone() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM gone) THEN
        PERFORM search_index_out(array_agg(chat_id), array_agg(sent_at), array_agg(id), true) FROM gone;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER search_index_messages_gone AFTER DELETE ON messages REFERENCING OLD TABLE AS gone
    FOR EACH STATEMENT EXECUTE FUNCTION search_index_messages_gone();

-- A message that was edited. Done as the transaction ends, so that a long import doesn't hold the lock until then.
CREATE FUNCTION search_index_message_edited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM search_index_out(ARRAY[OLD.chat_id, NEW.chat_id], ARRAY[OLD.sent_at, NEW.sent_at], ARRAY[OLD.id, NEW.id], true);
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER search_index_message_edited AFTER UPDATE OF body, media_type, sent_at, chat_id ON messages
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.body, OLD.media_type, OLD.sent_at, OLD.chat_id) IS DISTINCT FROM (NEW.body, NEW.media_type, NEW.sent_at, NEW.chat_id))
    EXECUTE FUNCTION search_index_message_edited();

-- A message that is someone else's now, after a merge. Only where one of the two is kept out: else its words stay as they are.
CREATE FUNCTION search_index_sender_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM persons WHERE id IN (OLD.sender_person_id, NEW.sender_person_id)
                  AND (excluded OR forgotten_at IS NOT NULL)) THEN
        PERFORM search_index_out(ARRAY[OLD.chat_id], ARRAY[OLD.sent_at], ARRAY[OLD.id], true);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER search_index_sender_changed AFTER UPDATE OF sender_person_id ON messages
    FOR EACH ROW WHEN (OLD.sender_person_id IS DISTINCT FROM NEW.sender_person_id)
    EXECUTE FUNCTION search_index_sender_changed();

-- A conversation that was grouped anew. What it still has keeps its passages, and the job looks at each of them again: what
-- changed in a message took them out already. One that is gone takes its passages with it by the foreign key.
CREATE FUNCTION search_index_session_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM search_index_hold();
    DELETE FROM passages WHERE session_id = NEW.id
       AND (chat_id <> NEW.chat_id OR started_at < NEW.started_at OR ended_at > NEW.ended_at);
    DELETE FROM passage_sessions WHERE session_id = NEW.id;
    RETURN NULL;
END $$;
CREATE TRIGGER search_index_session_changed AFTER UPDATE OF content_hash, started_at, ended_at, chat_id ON sessions
    FOR EACH ROW WHEN ((OLD.content_hash, OLD.started_at, OLD.ended_at, OLD.chat_id) IS DISTINCT FROM
                       (NEW.content_hash, NEW.started_at, NEW.ended_at, NEW.chat_id))
    EXECUTE FUNCTION search_index_session_changed();

-- A chat that may not be searched any more: the rule of eligible.CONVERSATION. As the transaction ends, as an import can
-- change its chat first and then store messages in it for minutes.
CREATE FUNCTION search_index_chat_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                WHERE ch.id = NEW.id AND (ch.excluded OR ch.skipped_reason IS NOT NULL OR ch.deleted_at IS NOT NULL
                                          OR p.excluded OR p.forgotten_at IS NOT NULL)) THEN
        PERFORM search_index_hold();
        DELETE FROM passages WHERE chat_id = NEW.id;
        DELETE FROM passage_sessions WHERE session_id IN (SELECT id FROM sessions WHERE chat_id = NEW.id);
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER search_index_chat_changed AFTER UPDATE OF excluded, skipped_reason, deleted_at, counterpart_person_id ON chats
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.excluded, OLD.skipped_reason, OLD.deleted_at, OLD.counterpart_person_id) IS DISTINCT FROM
          (NEW.excluded, NEW.skipped_reason, NEW.deleted_at, NEW.counterpart_person_id))
    EXECUTE FUNCTION search_index_chat_changed();

-- Someone who is kept out now: their one-to-one chats go, and in groups each passage with a message of theirs. Someone
-- who is let back in: the notes of the conversations they wrote in go, so that those are indexed again with them.
CREATE FUNCTION search_index_person_changed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE away boolean := NEW.excluded OR NEW.forgotten_at IS NOT NULL;
BEGIN
    PERFORM search_index_hold();
    IF away THEN
        DELETE FROM passages WHERE chat_id IN (SELECT id FROM chats WHERE counterpart_person_id = NEW.id);
        DELETE FROM passage_sessions WHERE session_id IN (
            SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.counterpart_person_id = NEW.id);
    END IF;
    PERFORM search_index_out(array_agg(m.chat_id), array_agg(m.sent_at), array_agg(m.id), away)
       FROM messages m JOIN chats ch ON ch.id = m.chat_id
      WHERE m.sender_person_id = NEW.id AND ch.counterpart_person_id IS DISTINCT FROM NEW.id;
    RETURN NULL;
END $$;
CREATE TRIGGER search_index_person_changed AFTER UPDATE OF excluded, forgotten_at ON persons
    FOR EACH ROW WHEN ((OLD.excluded OR OLD.forgotten_at IS NOT NULL) IS DISTINCT FROM (NEW.excluded OR NEW.forgotten_at IS NOT NULL))
    EXECUTE FUNCTION search_index_person_changed();
