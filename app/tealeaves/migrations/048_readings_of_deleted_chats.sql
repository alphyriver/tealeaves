-- Labels, topics and your own profile made from a one-to-one chat deleted before this release (#307). Deleting a chat
-- now deletes them; until now they stayed, with quotes and topic names from it, until their jobs ran again. Deleted
-- when both hold: the reading was made before a one-to-one chat was deleted, and it read a conversation that no
-- longer exists. Which chat a missing conversation was in is no longer known. Their jobs make them again from what
-- is left.
CREATE TEMP TABLE readings_of_deleted ON COMMIT DROP AS
SELECT f.id, f.kind, f.person_id FROM findings f
 WHERE f.kind IN ('label', 'topic', 'self_profile')
   AND f.created_at < (SELECT max(deleted_at) FROM chats WHERE kind = 'direct')
   AND EXISTS (
       SELECT 1 FROM (VALUES (f.input_ref->'session_ids'), (f.payload->'session_ids')) r(ids)
         CROSS JOIN LATERAL jsonb_array_elements_text(
             CASE WHEN jsonb_typeof(r.ids) = 'array' THEN r.ids ELSE '[]'::jsonb END) u(id)
        WHERE NOT EXISTS (SELECT 1 FROM sessions s
                            WHERE s.id = CASE WHEN u.id ~ '^[0-9]{1,18}$' THEN u.id::bigint END));

-- An older reading that one of these replaced would count as current again (ON DELETE SET NULL).
UPDATE findings SET superseded_by = id WHERE superseded_by IN (SELECT id FROM readings_of_deleted);
DELETE FROM findings WHERE id IN (SELECT id FROM readings_of_deleted);

INSERT INTO jobs (queue, type, scope, dedupe_key, priority)
SELECT 'gpu', w.type, w.scope, w.key, 80
  FROM (SELECT DISTINCT CASE kind WHEN 'label' THEN 'person_labels' WHEN 'topic' THEN 'topics' ELSE kind END AS type,
               CASE WHEN kind = 'self_profile' THEN '{}'::jsonb ELSE jsonb_build_object('person_id', person_id) END AS scope,
               CASE kind WHEN 'label' THEN 'person_labels|{"person_id": ' || person_id || '}'
                         WHEN 'topic' THEN 'topics|{"person_id": ' || person_id || '}'
                         ELSE 'self_profile|{}' END AS key
          FROM readings_of_deleted) w
 WHERE NOT EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key = w.key AND j.status NOT IN ('done', 'failed', 'running'));
