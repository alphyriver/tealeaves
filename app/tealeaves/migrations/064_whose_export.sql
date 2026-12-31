-- Which accounts and names are yours, and how tealeaves knows it (#550). An export of someone new no longer makes them you:
-- the import's page asks (own_accounts.py).
--   yours, on a handle of yours: 'guess' (a chat's other sender, or a name in an HTML export), 'export' (the account
--     information of an export) or 'sure' (you signed in, typed it in the settings, or said so). NULL: from before, not known.
--   yours, on someone else's: 'ask' (an export may be yours, and the question is open) or 'no' (you said it isn't you).
--   came_with, on a handle of yours that was someone else's: the handle (handles.id) they became you by, its own included. A
--     merged person has several, and they are taken back together (#547).
ALTER TABLE handles ADD COLUMN yours text CHECK (yours IN ('guess', 'export', 'sure', 'ask', 'no')),
                    ADD COLUMN came_with bigint;

-- The handle (handles.id) that a message counts as yours by, for taking that back later (#547): its sender's, or the one that
-- made its sender you. NULL for everyone else's, and for yours from before. No foreign key: a handle that goes would have
-- to look through every message. The dashboards' role reads messages column by column, and doesn't get this one.
ALTER TABLE messages ADD COLUMN sent_as bigint;

UPDATE handles h SET yours = CASE
    WHEN h.platform_user_id LIKE 'name:%' THEN 'guess'
    WHEN EXISTS (SELECT 1 FROM telegram_account t WHERE h.platform_user_id = 'user' || t.user_id) THEN 'sure'
    WHEN EXISTS (SELECT 1 FROM own_names o WHERE h.platform_user_id = 'user' || o.user_id) THEN 'export'
    WHEN EXISTS (SELECT 1 FROM imports i WHERE i.report->'owner_guess'->>'id' = h.platform_user_id) THEN 'guess' END
WHERE h.platform = 'telegram'
  AND h.person_id = (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id');
