-- Two Telegram accounts each number their messages with the same contact on their own, so each account's chat is a chat of its
-- own here (#668, chat_accounts.py). Nothing that is stored is moved: a chat from before gets its account from the next
-- import that shows it.
--   account: the handle (handles.id) of the account whose chat this is, not the contact's. NULL where nothing says it, for
--     chats from before, and for channels and large groups, whose messages have one number for everyone.
-- A second chat with the same Telegram id has "@" and a number behind it in platform_chat_id. The number says nothing.
ALTER TABLE chats ADD COLUMN account bigint REFERENCES handles(id) ON DELETE SET NULL;
CREATE INDEX chats_telegram_id ON chats (split_part(platform_chat_id, '@', 1));
CREATE INDEX chats_account ON chats (account) WHERE account IS NOT NULL;

-- The stored chat that Telegram's own list, which is of the account you signed in with, means by an id. NULL when none is.
CREATE FUNCTION telegram_listed_chat(listed text) RETURNS bigint LANGUAGE sql STABLE AS $$
    WITH signed_in AS (SELECT h.id FROM telegram_account t JOIN handles h ON h.platform = 'telegram'
                          AND h.platform_user_id = 'user' || t.user_id WHERE t.id = 1)
    SELECT ch.id FROM chats ch LEFT JOIN signed_in s ON true
     WHERE ch.platform = 'telegram' AND split_part(ch.platform_chat_id, '@', 1) = listed
       AND (ch.account = s.id OR (ch.platform_chat_id = listed AND (ch.account IS NULL OR s.id IS NULL)))
     ORDER BY (ch.account = s.id) DESC NULLS LAST LIMIT 1
$$;
