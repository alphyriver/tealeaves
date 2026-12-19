-- Status shows each Telegram pull's history (#37): what started it, and while it runs, how many of its chats
-- are done and which chat it is on. current_chat is the bare Telegram id (telegram_dialogs.platform_chat_id),
-- so no chat name is copied into imports.
ALTER TABLE imports
    ADD COLUMN started_by  text CHECK (started_by IN ('schedule', 'pull_now', 'resume')),
    ADD COLUMN chats_total integer,
    ADD COLUMN chats_done  integer NOT NULL DEFAULT 0,
    ADD COLUMN current_chat text;
