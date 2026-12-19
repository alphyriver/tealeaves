-- The Status page counts the messages a running import has stored so far, and recovering an interrupted
-- import counts them too; both look messages up by import_id.
CREATE INDEX IF NOT EXISTS messages_import ON messages (import_id);
