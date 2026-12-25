-- Profile pictures in S3 (#270), optional: storage.photos s3. A picture kept there is encrypted with a key of its own
-- (data_key), which is kept only in its row here; the object's name is random. Deleting the row leaves the object
-- unreadable at once, and a trigger queues the object's deletion in photo_deletes, tried until S3 confirms it. A
-- picture kept in the database has its bytes and neither an object nor a key.
ALTER TABLE person_photos
    ALTER COLUMN bytes DROP NOT NULL,
    ADD COLUMN object_name text UNIQUE,
    ADD COLUMN data_key bytea,
    ADD CONSTRAINT person_photos_one_place CHECK (
        (bytes IS NOT NULL AND object_name IS NULL AND data_key IS NULL)
        OR (bytes IS NULL AND object_name IS NOT NULL AND data_key IS NOT NULL));

-- S3 objects to delete. An upload queues its own object first, due in an hour, so a stop between the upload and the
-- row can't leave it behind; writing the row takes it off the queue.
CREATE TABLE photo_deletes (
    object_name text PRIMARY KEY,
    queued_at   timestamptz NOT NULL DEFAULT now(),
    next_try    timestamptz NOT NULL DEFAULT now(),
    tries       integer NOT NULL DEFAULT 0,
    last_error  text
);
REVOKE ALL ON photo_deletes FROM grafana_ro;

CREATE FUNCTION person_photos_queue_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.object_name IS NOT NULL AND (TG_OP = 'DELETE' OR NEW.object_name IS DISTINCT FROM OLD.object_name) THEN
        INSERT INTO photo_deletes (object_name) VALUES (OLD.object_name)
        ON CONFLICT (object_name) DO UPDATE SET next_try = now();
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER person_photos_queue_delete AFTER DELETE OR UPDATE OF object_name ON person_photos
    FOR EACH ROW EXECUTE FUNCTION person_photos_queue_delete();
