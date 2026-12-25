-- Salted hashes of forgotten people's name forms (#255). Forget writes them before it blanks the names, and the
-- name model's training reads them only to leave a forgotten person's surviving mentions (in other people's
-- messages) out of what it learns, instead of teaching their names as ordinary words. A hash is keyed with a key
-- derived from pseudonym.key and has no link to any person, so on its own it names nobody. The dashboards' role
-- gets no grant.
CREATE TABLE IF NOT EXISTS forgotten_name_hashes (
    hash bytea PRIMARY KEY
);
