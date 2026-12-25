-- The chats each running import has changed (#277): a row per chat that gained or edited a message, written in the
-- same transaction as those messages. An edited message keeps the import_id of the import that first stored it, so
-- messages.import_id can't tell which chats an interrupted import changed; recover_interrupted reads this instead.
-- An import that finishes, or is closed by recovery, deletes its rows, so the table only holds running imports.
CREATE TABLE import_chats (
    import_id   bigint NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    chat_id     bigint NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    PRIMARY KEY (import_id, chat_id)
);
