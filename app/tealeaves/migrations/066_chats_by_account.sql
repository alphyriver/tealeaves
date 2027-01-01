-- Two Telegram accounts each number their messages with the same contact on their own, so each account's chat is a chat of its
-- own here (#668, chat_accounts.py). Nothing that is stored is moved: a chat from before gets its account from the next
-- import that shows it, or what an account's own chat has too leaves it.
--   account: the handle (handles.id) of the account whose chat this is, not the contact's. NULL where nothing says it, as for
--     chats from before.
--   shared_numbers: a channel or a large group, whose messages have one number for everyone, so it is one chat. account is
--     then one that has it, yours where one of yours does.
--   mixed: it can have messages of more than one account: every chat from before, and one that an export which doesn't say whose it
--     is went into. With an account, one of another account moves out where a number is taken twice. Without one it counts for as
--     long as anything is left in it.
--   pulled_to: of an account's own chat, or a large group, the number of the last message that a pull has read, as the last one stored can be another
--     account's, with a higher number. NULL: the next pull looks up what of it Telegram has.
--   zones: by how many seconds the times in it can be off, as an old export has the local times of where it was made.
-- A second chat with the same Telegram id has "@" and a number behind it in platform_chat_id. The number says nothing.
ALTER TABLE chats ADD COLUMN account bigint REFERENCES handles(id) ON DELETE SET NULL,
                  ADD COLUMN shared_numbers boolean NOT NULL DEFAULT false,
                  ADD COLUMN mixed boolean NOT NULL DEFAULT true,
                  ADD COLUMN pulled_to bigint,
                  ADD COLUMN zones integer[] NOT NULL DEFAULT '{}';
ALTER TABLE chats ALTER COLUMN mixed SET DEFAULT false;
CREATE INDEX chats_telegram_id ON chats (split_part(platform_chat_id, '@', 1));
CREATE INDEX chats_account ON chats (account) WHERE account IS NOT NULL;

-- Whose the last pull was (chat_accounts.pulls_as): of the account you are signed in with.
INSERT INTO settings (key, value, source)
SELECT 'state.telegram_pulled_as', to_jsonb(h.id), 'state' FROM telegram_account t JOIN handles h ON h.platform = 'telegram'
   AND h.platform_user_id = 'user' || t.user_id WHERE t.id = 1 ON CONFLICT (key) DO NOTHING;

-- The stored chat that Telegram's own list, which is of the account you signed in with, means by an id. NULL when none is.
CREATE FUNCTION telegram_listed_chat(listed text) RETURNS bigint LANGUAGE sql STABLE AS $$
    WITH signed_in AS (SELECT h.id FROM telegram_account t JOIN handles h ON h.platform = 'telegram'
                          AND h.platform_user_id = 'user' || t.user_id WHERE t.id = 1)
    SELECT ch.id FROM chats ch LEFT JOIN signed_in s ON true
     WHERE ch.platform = 'telegram' AND split_part(ch.platform_chat_id, '@', 1) = listed
       AND (ch.account = s.id OR (ch.platform_chat_id = listed AND (ch.account IS NULL OR ch.shared_numbers OR s.id IS NULL)))
     ORDER BY (ch.account = s.id) DESC NULLS LAST LIMIT 1
$$;
