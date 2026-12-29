-- The ids, and the names left over, of people who were forgotten before this release (#584). Forget kept a hash of a
-- person's own id, but a one-to-one chat has that same id, and it stayed in the places below. Since this release Forget
-- hashes it there too; this does the same for those forgotten earlier. The owner allowed both, ids and names (29 December
-- 2026). It can't be undone.
--
-- Whose an id is, only the hash that Forget kept can say: X is theirs if the hash of 'telegram:userX' is a handle of a
-- person with forgotten_at set. So nobody else's rows change. Those forgotten with 0.3.0 have neither, and stay as they are.
--   * No message is deleted, and a chat with messages is left whole: a bot's that was forgotten, which its page can delete.
--   * Telegram numbers groups on their own, so a chat's kind counts, and a number that is a group's here as well stays.
--   * An HTML export's chat has a hash of its title for an id; Forget's own mark on the stub says that it was theirs.
--   * Running this again changes nothing. An error says its code only, as the database's own words can quote a row.

CREATE FUNCTION pg_temp.forgotten_hash(said text) RETURNS text LANGUAGE sql IMMUTABLE AS
$$ SELECT 'forgotten:' || encode(sha256(convert_to('telegram:' || said, 'UTF8')), 'hex') $$;

-- Someone forgotten has this id
CREATE FUNCTION pg_temp.theirs(x text) RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT x ~ '^[0-9]+$' AND EXISTS (
       SELECT 1 FROM handles h JOIN persons p ON p.id = h.person_id
        WHERE h.platform = 'telegram' AND h.platform_user_id = pg_temp.forgotten_hash('user' || x)
          AND p.forgotten_at IS NOT NULL) $$;

-- The same for a place that doesn't say of what kind the chat is
CREATE FUNCTION pg_temp.only_theirs(x text) RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT pg_temp.theirs(x)
      AND NOT EXISTS (SELECT 1 FROM chats WHERE platform = 'telegram' AND platform_chat_id = x AND kind NOT IN ('direct', 'bot'))
      AND NOT EXISTS (SELECT 1 FROM telegram_dialogs WHERE platform_chat_id = x AND kind NOT IN ('direct', 'bot')) $$;

-- A text without their ids
CREATE FUNCTION pg_temp.without_ids(said text) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE x text;
BEGIN
    FOR x IN SELECT DISTINCT m[1] FROM regexp_matches(said, '[0-9]+', 'g') m LOOP
        IF pg_temp.only_theirs(x) THEN
            said := regexp_replace(said, '(?<![0-9])' || x || '(?![0-9])', '(an id)', 'g');
        END IF;
    END LOOP;
    RETURN said;
END $$;

-- An error, or a list of them, without their ids
CREATE FUNCTION pg_temp.error_without_ids(e jsonb) RETURNS jsonb LANGUAGE sql STABLE AS
$$ SELECT CASE jsonb_typeof(e)
       WHEN 'string' THEN to_jsonb(pg_temp.without_ids(e #>> '{}'))
       WHEN 'array' THEN coalesce((SELECT jsonb_agg(CASE jsonb_typeof(x) WHEN 'string' THEN to_jsonb(pg_temp.without_ids(x #>> '{}'))
                                                                         ELSE x END ORDER BY n)
                                     FROM jsonb_array_elements(e) WITH ORDINALITY l(x, n)), e)
       ELSE e END $$;

-- filters.exclude.chats with their ids hashed, the rest and the order as they were
CREATE FUNCTION pg_temp.list_without_ids(ids jsonb) RETURNS jsonb LANGUAGE sql STABLE AS
$$ SELECT coalesce((SELECT jsonb_agg(CASE WHEN pg_temp.only_theirs(x #>> '{}')
                                          THEN to_jsonb(pg_temp.forgotten_hash('chat:' || (x #>> '{}'))) ELSE x END ORDER BY n)
                      FROM jsonb_array_elements(ids) WITH ORDINALITY l(x, n)), ids) $$;

-- Nothing but the row itself is left of a chat
CREATE FUNCTION pg_temp.is_empty(c bigint) RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = c) AND NOT EXISTS (SELECT 1 FROM sessions WHERE chat_id = c)
      AND NOT EXISTS (SELECT 1 FROM findings WHERE chat_id = c) AND NOT EXISTS (SELECT 1 FROM chat_members WHERE chat_id = c)
      AND NOT EXISTS (SELECT 1 FROM metric_rollups WHERE chat_id = c)
      AND NOT EXISTS (SELECT 1 FROM metric_rollups_history WHERE chat_id = c)
      AND NOT EXISTS (SELECT 1 FROM follow_ups WHERE chat_id = c) AND NOT EXISTS (SELECT 1 FROM follow_up_read_to WHERE chat_id = c)
      AND NOT EXISTS (SELECT 1 FROM import_chats WHERE chat_id = c) $$;

DO $$
DECLARE
    chat record;
    named record;
    field text;
BEGIN
    -- Their chats without messages, and what each is to be called
    CREATE TEMP TABLE forgotten_chats AS
    SELECT ch.id, ch.title, pg_temp.forgotten_hash('chat:' || ch.platform_chat_id) AS new_id
      FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
     WHERE ch.platform = 'telegram' AND (p.id IS NULL OR p.forgotten_at IS NOT NULL)
       AND CASE WHEN ch.platform_chat_id LIKE 'html-%' THEN ch.skipped_reason = 'forgotten' AND ch.deleted_at IS NOT NULL
                ELSE ch.kind IN ('direct', 'bot') AND pg_temp.theirs(ch.platform_chat_id) END
       AND (pg_temp.is_empty(ch.id)
            OR ch.deleted_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id));

    -- A file is often called after its chat. A name that is in anyone else's here is left, and one of a single word goes only
    -- where it is the file's whole name. Only a title that is still here says what to look for: Forget took the names away.
    FOR named IN
        SELECT DISTINCT words AS pattern,
               CASE WHEN title ~ '^[[:alnum:]]+$' THEN '^' || words || '(?=([[:space:]]*\([0-9]+\))?(\.[[:alnum:]]+)?$)'
                    ELSE '(?<![[:alnum:]])' || words || '(?![[:alnum:]])' END AS whole
          FROM (SELECT title, regexp_replace(regexp_replace(title, '([^[:alnum:][:space:]])', '\\\1', 'g'),
                                             '[[:space:]]+', '[[:space:]_.-]+', 'g') AS words FROM (SELECT btrim(title) AS title FROM forgotten_chats
                UNION SELECT btrim(title) FROM telegram_dialogs WHERE kind IN ('direct', 'bot') AND pg_temp.theirs(platform_chat_id)) t
                 WHERE title ~ '[[:alnum:]].*[[:alnum:]]') w
    LOOP
        CONTINUE WHEN EXISTS (SELECT 1 FROM persons, unnest(display_name || nicknames) n
                               WHERE forgotten_at IS NULL AND n ~* named.pattern)
                   OR EXISTS (SELECT 1 FROM handles WHERE username ~* named.pattern
                                OR platform_user_id LIKE 'name:%' AND substr(platform_user_id, 6) ~* named.pattern)
                   OR EXISTS (SELECT 1 FROM chats WHERE title ~* named.pattern AND id NOT IN (SELECT id FROM forgotten_chats))
                   OR EXISTS (SELECT 1 FROM telegram_dialogs WHERE title ~* named.pattern
                                AND NOT (kind IN ('direct', 'bot') AND pg_temp.theirs(platform_chat_id)));
        UPDATE imports SET file_name = regexp_replace(file_name, named.whole, '(forgotten)', 'gi') WHERE file_name ~* named.whole;
    END LOOP;
    UPDATE imports SET file_name = pg_temp.without_ids(file_name)
     WHERE file_name ~ '[0-9]' AND pg_temp.without_ids(file_name) <> file_name;

    FOR chat IN SELECT * FROM forgotten_chats ORDER BY id LOOP
        IF EXISTS (SELECT 1 FROM chats WHERE platform = 'telegram' AND platform_chat_id = chat.new_id) THEN
            DELETE FROM chats WHERE id = chat.id AND pg_temp.is_empty(id);  -- the stub with the hash is there already
        ELSE
            UPDATE chats SET platform_chat_id = chat.new_id, excluded = true, skipped_reason = 'forgotten',
                   deleted_at = coalesce(deleted_at, now()), title = NULL, member_count = NULL, member_count_source = NULL,
                   size_confirm_needed = false, counterpart_person_id = NULL
             WHERE id = chat.id;
        END IF;
    END LOOP;

    DELETE FROM telegram_dialogs WHERE kind IN ('direct', 'bot') AND pg_temp.theirs(platform_chat_id);

    UPDATE imports SET current_chat = NULL WHERE pg_temp.only_theirs(current_chat);
    UPDATE imports SET report = jsonb_set(report #- '{owner_guess,name}', '{owner_guess,chat}',
                                          to_jsonb(pg_temp.forgotten_hash('chat:' || (report->'owner_guess'->>'chat'))))
     WHERE coalesce(report->'owner_guess'->>'kind', 'direct') IN ('direct', 'bot')
       AND pg_temp.theirs(report->'owner_guess'->>'chat');
    -- or they were the sender whom it took as you
    UPDATE imports SET report = jsonb_set(report #- '{owner_guess,name}', '{owner_guess,id}',
                                          to_jsonb(pg_temp.forgotten_hash(report->'owner_guess'->>'id')))
     WHERE report->'owner_guess'->>'id' LIKE 'user%' AND pg_temp.theirs(substr(report->'owner_guess'->>'id', 5));
    UPDATE imports SET error = pg_temp.without_ids(error) WHERE error ~ '[0-9]' AND pg_temp.without_ids(error) <> error;
    UPDATE jobs SET last_error = pg_temp.without_ids(last_error)
     WHERE last_error ~ '[0-9]' AND pg_temp.without_ids(last_error) <> last_error;

    UPDATE analysis_runs SET config = jsonb_set(config, '{filters,exclude,chats}',
                                                pg_temp.list_without_ids(config #> '{filters,exclude,chats}'))
     WHERE jsonb_typeof(config #> '{filters,exclude,chats}') = 'array'
       AND pg_temp.list_without_ids(config #> '{filters,exclude,chats}') <> config #> '{filters,exclude,chats}';
    FOREACH field IN ARRAY ARRAY['error', 'errors', 'check_error'] LOOP
        UPDATE analysis_runs SET result = jsonb_set(result, ARRAY[field], pg_temp.error_without_ids(result->field))
         WHERE jsonb_typeof(result) = 'object' AND result ? field
           AND pg_temp.error_without_ids(result->field) <> result->field;
    END LOOP;
    UPDATE settings SET value = jsonb_set(value, '{chats}', pg_temp.list_without_ids(value->'chats'))
     WHERE key = 'filters.exclude' AND jsonb_typeof(value->'chats') = 'array'
       AND pg_temp.list_without_ids(value->'chats') <> value->'chats';
    DROP TABLE forgotten_chats;
EXCEPTION WHEN OTHERS THEN
    RAISE EXCEPTION 'migration 061 stopped on a database error (%)', SQLSTATE;
END $$;

DROP FUNCTION pg_temp.is_empty(bigint), pg_temp.list_without_ids(jsonb), pg_temp.error_without_ids(jsonb),
    pg_temp.without_ids(text), pg_temp.only_theirs(text), pg_temp.theirs(text), pg_temp.forgotten_hash(text);
