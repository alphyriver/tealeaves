-- What an approval preview was made from (#275). A payload held on the Privacy page is pseudonymised text from
-- someone's conversations, so Forget and deleting a chat must find it, waiting or decided. A check task's preview
-- goes with its check item; person_ids and session_ids name the people and conversations it shows
-- (privacy/outbound.py purge_previews).
ALTER TABLE outbound_pending
    ADD COLUMN check_item_id bigint REFERENCES check_items(id) ON DELETE CASCADE,
    ADD COLUMN person_ids    bigint[] NOT NULL DEFAULT '{}',
    ADD COLUMN session_ids   bigint[] NOT NULL DEFAULT '{}';
CREATE INDEX outbound_pending_check_item ON outbound_pending (check_item_id);

-- Rows from before this migration
-- A check task's preview names its item in the task id (C<item> or C<item>.<look>): link it to the item, its people
-- and its conversation.
UPDATE outbound_pending o
   SET check_item_id = ci.id, person_ids = ci.person_ids,
       session_ids = CASE WHEN ci.session_id IS NULL THEN '{}'::bigint[] ELSE ARRAY[ci.session_id] END
  FROM check_items ci
 WHERE o.job_id IS NULL AND o.check_item_id IS NULL
   AND o.payload->'body'->>'task' ~ '^C[0-9]+(\.[0-9]+)?$'
   AND ci.id = substring(o.payload->'body'->>'task' from '^C([0-9]+)')::bigint;
-- A check task's preview whose item is gone (deleted, perhaps by an earlier Forget) is deleted: nothing needs it,
-- and it may show someone who was forgotten.
DELETE FROM outbound_pending
 WHERE job_id IS NULL AND check_item_id IS NULL AND payload->'body'->>'task' ~ '^C[0-9]+(\.[0-9]+)?$';
-- An outside model request about one person names them in its job.
UPDATE outbound_pending o
   SET person_ids = ARRAY[(j.scope->>'person_id')::bigint]
  FROM jobs j
 WHERE o.job_id = j.id AND o.person_ids = '{}' AND j.scope->>'person_id' ~ '^[0-9]+$';
-- An outside model request whose job was about someone forgotten since, or a chat deleted since, is deleted: Forget
-- and Delete removed only the waiting jobs, so one already decided stayed. Its job, if it still waits, is about
-- nothing that is left.
DELETE FROM outbound_pending o USING jobs j
 WHERE o.job_id = j.id AND (
       EXISTS (SELECT 1 FROM persons p WHERE p.id::text = j.scope->>'person_id' AND p.forgotten_at IS NOT NULL)
    OR (j.scope->>'chat_id' ~ '^[1-9][0-9]*$' AND NOT EXISTS (
            SELECT 1 FROM chats ch WHERE ch.id::text = j.scope->>'chat_id' AND ch.deleted_at IS NULL)));
