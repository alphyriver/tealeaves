-- Labels, topics and your own profile made from a one-to-one chat deleted before this release (#307). Deleting a chat
-- now deletes them; until now they stayed, with quotes and topic names from it, until their jobs ran again. Labels
-- and topics read one person's one-to-one chats only, so these are deleted:
--   * a label or topic of someone with no one-to-one chat left;
--   * a label or topic of someone with another one left, made before their deleted chat went and citing a conversation
--     that no longer exists;
--   * your own profile, which reads everyone's, if it was made before a one-to-one chat was deleted or someone was
--     forgotten and cites a conversation that no longer exists.
-- A conversation also goes missing when a chat is grouped again, and nothing kept says which it was. So this can also
-- delete a reading made only from a chat that is still here; the owner allowed that (26 December 2026).
-- A chat you deleted keeps its platform's id, which is how its person is known (an HTML export has none, so the reading
-- of a deleted HTML copy stays while the person has another chat). A chat deleted without a trace deletes nothing of
-- your own profile: it is only made again if it cites a conversation that no longer exists.

-- Deleting a reading looks for older ones that point at it; without this each one read the whole table.
CREATE INDEX findings_superseded_by ON findings (superseded_by) WHERE superseded_by IS NOT NULL;

CREATE TEMP TABLE readings_of_deleted ON COMMIT DROP AS
SELECT f.id, f.kind, f.person_id,
       EXISTS (SELECT 1 FROM chats ch WHERE ch.kind = 'direct' AND ch.deleted_at IS NULL
                                        AND ch.counterpart_person_id = f.person_id) AS chat_left
  FROM findings f
  CROSS JOIN LATERAL (SELECT EXISTS (
       SELECT 1 FROM (VALUES (f.input_ref->'session_ids'), (f.payload->'session_ids')) r(ids)
         CROSS JOIN LATERAL jsonb_array_elements_text(
             CASE WHEN jsonb_typeof(r.ids) = 'array' THEN r.ids ELSE '[]'::jsonb END) u(id)
        WHERE NOT EXISTS (SELECT 1 FROM sessions s
                            WHERE s.id = CASE WHEN u.id ~ '^[0-9]{1,18}$' THEN u.id::bigint END)) AS cites_missing) m
 WHERE CASE WHEN f.kind IN ('label', 'topic') AND f.person_id IS NOT NULL THEN
           NOT EXISTS (SELECT 1 FROM chats ch WHERE ch.kind = 'direct' AND ch.deleted_at IS NULL
                                                AND ch.counterpart_person_id = f.person_id)
           OR (m.cites_missing AND EXISTS (
               SELECT 1 FROM chats ch JOIN handles h ON h.platform = ch.platform
                                                    AND h.platform_user_id = 'user' || ch.platform_chat_id
                WHERE ch.kind = 'direct' AND ch.skipped_reason = 'deleted' AND h.person_id = f.person_id
                  AND f.created_at < ch.deleted_at))
       WHEN f.kind = 'self_profile' THEN
           m.cites_missing AND (
               EXISTS (SELECT 1 FROM chats ch WHERE ch.kind = 'direct' AND ch.skipped_reason = 'deleted'
                                                AND f.created_at < ch.deleted_at)
               OR EXISTS (SELECT 1 FROM persons p WHERE f.created_at < p.forgotten_at))
       ELSE false END;

-- An older reading that one of these replaced would count as current again (ON DELETE SET NULL).
UPDATE findings SET superseded_by = id WHERE superseded_by IN (SELECT id FROM readings_of_deleted);
DELETE FROM findings WHERE id IN (SELECT id FROM readings_of_deleted);

-- What is left is read again: the labels and topics of anyone with a one-to-one chat left, and your own profile, also
-- when a current one stayed but cites a conversation that no longer exists.
INSERT INTO jobs (queue, type, scope, dedupe_key, priority)
SELECT 'gpu', w.type, w.scope, w.key, 80
  FROM (SELECT DISTINCT CASE kind WHEN 'label' THEN 'person_labels' WHEN 'topic' THEN 'topics' ELSE kind END AS type,
               CASE WHEN kind = 'self_profile' THEN '{}'::jsonb ELSE jsonb_build_object('person_id', person_id) END AS scope,
               CASE kind WHEN 'label' THEN 'person_labels|{"person_id": ' || person_id || '}'
                         WHEN 'topic' THEN 'topics|{"person_id": ' || person_id || '}'
                         ELSE 'self_profile|{}' END AS key
          FROM (SELECT kind, person_id FROM readings_of_deleted WHERE chat_left OR kind = 'self_profile'
                UNION ALL
                SELECT f.kind, f.person_id FROM findings f
                 WHERE f.superseded_by IS NULL AND (f.kind = 'self_profile' OR f.kind IN ('label', 'topic') AND EXISTS (
                     SELECT 1 FROM chats ch WHERE ch.kind = 'direct' AND ch.deleted_at IS NULL
                                              AND ch.counterpart_person_id = f.person_id))
                   AND EXISTS (
                     SELECT 1 FROM (VALUES (f.input_ref->'session_ids'), (f.payload->'session_ids')) r(ids)
                       CROSS JOIN LATERAL jsonb_array_elements_text(
                           CASE WHEN jsonb_typeof(r.ids) = 'array' THEN r.ids ELSE '[]'::jsonb END) u(id)
                      WHERE NOT EXISTS (SELECT 1 FROM sessions s
                                         WHERE s.id = CASE WHEN u.id ~ '^[0-9]{1,18}$' THEN u.id::bigint END))) again) w
 WHERE NOT EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key = w.key AND j.status NOT IN ('done', 'failed', 'running'));
