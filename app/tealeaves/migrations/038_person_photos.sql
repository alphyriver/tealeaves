-- Profile pictures (#156): each tracked or analysed person's current Telegram picture and your own, in its small
-- size. A table rather than files, so a picture is in the encrypted nightly backups and goes when the person's row
-- goes; Forget keeps the row, so it deletes the picture itself. None of it is for the dashboards' role.
CREATE TABLE person_photos (
    person_id           bigint PRIMARY KEY REFERENCES persons(id) ON DELETE CASCADE,
    telegram_photo_id   bigint NOT NULL,       -- Telegram's id for the picture: fetched again only when it changes
    mime                text NOT NULL CHECK (mime IN ('image/jpeg', 'image/png')),
    bytes               bytea NOT NULL CHECK (octet_length(bytes) <= 65536),
    fetched_at          timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON person_photos FROM grafana_ro;
