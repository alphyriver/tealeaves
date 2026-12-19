-- Forget and Delete leave nothing identifying behind, and keep what they removed out of later imports.
--
-- persons.forgotten_at marks a forgotten person's tombstone. Their handles stay, hashed
-- ('forgotten:<sha256>'), so an import recognises them without the original id or name and leaves
-- their messages out (see tealeaves.privacy.forget).
ALTER TABLE persons ADD COLUMN forgotten_at timestamptz;

-- chats.deleted_at marks a deleted chat's stub: no title, no members, no messages. Importers skip a
-- chat whose stub exists, until "Include again" clears it.
ALTER TABLE chats ADD COLUMN deleted_at timestamptz;

-- Chats deleted with 0.3.0 kept their title; clear it.
UPDATE chats SET deleted_at = now(), title = NULL, member_count = NULL, counterpart_person_id = NULL
WHERE skipped_reason = 'deleted';
