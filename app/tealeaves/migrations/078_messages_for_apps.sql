-- What a connected app searches when you let it search your messages (#295). app_messages.py fills these tables while a token may, and
-- empties them when none may any more. An app's search reads nothing else: not the index of your own search (065).
--
-- They are made from the messages and can be made again from them, so the nightly backup leaves their rows out (postgres/backup.sh).

-- Whether an app with this token may search messages: off, own (its model runs on your network, as you said) or outside. Anything
-- else counts as off.
ALTER TABLE mcp_tokens ADD COLUMN message_search text NOT NULL DEFAULT 'off';

-- The messages of one conversation as an app may read them. A row goes with the note that the conversation is in the index of your own
-- search: the triggers of 065 delete that, in the same transaction, when a message in it is edited or deleted, when the chat or someone
-- in it is kept out, and when it is grouped anew.
CREATE TABLE app_texts (
    session_id bigint PRIMARY KEY REFERENCES passage_sessions(session_id) ON DELETE CASCADE,
    chat_id    bigint NOT NULL,
    messages   bigint[] NOT NULL DEFAULT '{}',  -- their ids, and the text of each, in the order of the conversation
    texts      text[] NOT NULL DEFAULT '{}',
    checks     text[] NOT NULL DEFAULT '{}',    -- which checks that can be switched off have read them
    whole      boolean NOT NULL DEFAULT false,  -- false while a long conversation isn't read to its end: then nothing of it is found
    failed_at  timestamptz                      -- when it couldn't be read: it is tried again later
);

-- A few neighbouring messages of one of them, by their places in it, and the words in them. A stand-in is one word.
CREATE TABLE app_passages (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id bigint NOT NULL REFERENCES app_texts(session_id) ON DELETE CASCADE,
    chat_id    bigint NOT NULL,
    first      integer NOT NULL,  -- from 1
    last       integer NOT NULL,
    words      tsvector NOT NULL
);
CREATE INDEX app_passages_session ON app_passages (session_id);
CREATE INDEX app_passages_words ON app_passages USING gin (words);

-- Every different word of those, with the number of passages it is in, and what isn't added to that yet, as in 065.
CREATE TABLE app_words (
    word     text COLLATE "C" PRIMARY KEY,
    passages bigint NOT NULL
) WITH (fillfactor = 70);
CREATE INDEX app_words_spelling ON app_words USING gin (word gin_trgm_ops);
CREATE TABLE app_words_due (
    words  text[] NOT NULL,
    counts bigint[] NOT NULL
);

-- The names that the texts were made with: a keyed hash of each form, never the name, with its stand-in, and a hash of how it is found.
CREATE TABLE app_names (
    form     bytea PRIMARY KEY,
    how      bytea NOT NULL,
    stand_in text NOT NULL
);

-- No planner statistics on what was made from messages and names: the search doesn't need them.
ALTER TABLE app_texts ALTER messages SET STATISTICS 0, ALTER texts SET STATISTICS 0;
ALTER TABLE app_passages ALTER words SET STATISTICS 0;
ALTER TABLE app_words ALTER word SET STATISTICS 0;
ALTER TABLE app_words_due ALTER words SET STATISTICS 0;
ALTER TABLE app_names ALTER form SET STATISTICS 0, ALTER how SET STATISTICS 0, ALTER stand_in SET STATISTICS 0;

-- Nobody but the app reads these: not the dashboards' role, nor a role that you gave every new table to.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT DISTINCT c.oid::regclass AS named, a.grantee FROM pg_class c, aclexplode(c.relacl) a
              WHERE c.oid IN ('app_texts'::regclass, 'app_passages'::regclass, 'app_words'::regclass, 'app_words_due'::regclass, 'app_names'::regclass)
                AND a.grantee <> c.relowner LOOP
        EXECUTE format('REVOKE ALL ON %s FROM %s', r.named, CASE WHEN r.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
    END LOOP;
END $$;
REVOKE ALL ON app_texts, app_passages, app_words, app_words_due, app_names FROM grafana_ro;

-- ---------- the counts of the words, as in 065

CREATE FUNCTION app_words_note() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO app_words_due (words, counts)
    SELECT array_agg(word), array_agg(n) FROM (
        SELECT word, CASE TG_OP WHEN 'DELETE' THEN -count(*) ELSE count(*) END AS n
          FROM changed, unnest(tsvector_to_array(changed.words) COLLATE "C") AS word GROUP BY word) t
    HAVING count(*) > 0;
    RETURN NULL;
END $$;
CREATE TRIGGER app_passages_added AFTER INSERT ON app_passages REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION app_words_note();
CREATE TRIGGER app_passages_gone AFTER DELETE ON app_passages REFERENCING OLD TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION app_words_note();

-- Under the lock of search_words_count(): a transaction that takes passages out of both needs both counts, in whichever order its
-- triggers come, and with a lock for each, two of them could wait for each other.
CREATE FUNCTION app_words_count() RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    these text[];
    more bigint[];
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('tealeaves.search_words', 0));
    WITH due AS (DELETE FROM app_words_due RETURNING words, counts)
    SELECT array_agg(word), array_agg(n) INTO these, more FROM (
        SELECT word, sum(n)::bigint AS n FROM due, unnest(due.words COLLATE "C", due.counts) AS u(word, n) GROUP BY word HAVING sum(n) <> 0) t;
    MERGE INTO app_words s USING unnest(these, more) AS d(word, n) ON s.word = d.word COLLATE "C"
        WHEN MATCHED AND s.passages + d.n <= 0 THEN DELETE
        WHEN MATCHED THEN UPDATE SET passages = s.passages + d.n
        WHEN NOT MATCHED AND d.n > 0 THEN INSERT (word, passages) VALUES (d.word, d.n);
END $$;

CREATE FUNCTION app_words_left() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM app_words_due WHERE counts[1] < 0) THEN
        PERFORM app_words_count();
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER app_words_left AFTER INSERT ON app_words_due DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.counts[1] < 0) EXECUTE FUNCTION app_words_left();
