-- The ids of the people you forgot are kept under a key from now on (#596, privacy/id_key.py). The app puts those from
-- before under it at its next start, as SQL can't read the key.
--
-- An older version looks for the hash without a key. It would find nobody, and its next import would bring them back: one that
-- is still running while the new one starts, or one started again later. So once an id here is under a key, a connection has to
-- say that it knows that (db.connect) before it may add a chat, a person's id, an import or a row of Telegram's chat list.

CREATE FUNCTION forgotten_ids_are_known() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('tealeaves.forgotten_ids', true) IS NOT DISTINCT FROM 'keyed' THEN
        RETURN NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM public.handles WHERE platform_user_id ~ '^forgotten:[0-9a-f]+:')
       OR EXISTS (SELECT 1 FROM public.chats WHERE platform_chat_id ~ '^forgotten:[0-9a-f]+:') THEN
        RAISE EXCEPTION 'this database keeps who was forgotten in a way that this version of tealeaves does not know, so it may import nothing'
            USING HINT = 'Run the newest version again, or restore the backup from before the update.';
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER handles_forgotten_ids BEFORE INSERT ON handles FOR EACH STATEMENT EXECUTE FUNCTION forgotten_ids_are_known();
CREATE TRIGGER chats_forgotten_ids BEFORE INSERT ON chats FOR EACH STATEMENT EXECUTE FUNCTION forgotten_ids_are_known();
CREATE TRIGGER telegram_dialogs_forgotten_ids BEFORE INSERT ON telegram_dialogs FOR EACH STATEMENT EXECUTE FUNCTION forgotten_ids_are_known();
CREATE TRIGGER imports_forgotten_ids BEFORE INSERT ON imports FOR EACH STATEMENT EXECUTE FUNCTION forgotten_ids_are_known();
