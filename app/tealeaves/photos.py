"""Profile pictures (#156): the small Telegram picture of each tracked or analysed person, and your own.

They are kept in person_photos and shown only on the web pages. Nothing here is imported by the MCP server, the work
tasks or anything that sends data out. The Telegram pull fetches them (importers/telegram_api.py); without one, a
page shows the initials from initials().

A picture is stored only for the people wanted() returns. Forget and excluding someone delete theirs at once, and
so does switching import.platforms.telegram.profile_pictures off for all of them; the next pull deletes the picture of
anyone else no longer wanted, such as someone you stopped tracking.

Where (#270): in the database (storage.photos database, the default), or in S3 (storage.photos s3). A picture in S3 is
encrypted with a key of its own that stays in its person_photos row, under a random object name, so S3 holds nothing
readable and nothing that links a picture to a person. Deleting the row leaves the object unreadable at once, and a
trigger queues its deletion in photo_deletes, which run_deletes() tries until S3 confirms it. A picture kept anywhere
but where storage.photos says is deleted by housekeep(), and the next pull fetches it into the right place. While S3
is asked for but not fully set (endpoint, bucket and both secret files), or storage.photos has a value it doesn't
take, nothing is fetched, shown or deleted for its place: pages show initials and Status says why, so a secret file
missing for a moment doesn't empty the store.

A picture S3 has lost (#281), or one that doesn't open with its key, is noticed when a page asks for it: its row goes
(delete_lost), so pages show initials and the next pull fetches it again. Only S3's own word that the object is gone
counts. While S3 can't be reached or answers with an error, the row stays.
"""
from __future__ import annotations

import logging
import secrets
from typing import NamedTuple

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg
from . import db, s3
from .s3 import S3Error

log = logging.getLogger(__name__)

SETTING = "import.platforms.telegram.profile_pictures"
STORAGE = "storage.photos"
PLACES = ("database", "s3")
S3_SECRETS = ("s3_access_key", "s3_secret_key")
DELETE_BATCH = 50  # S3 deletes tried per housekeeping round
transport = None  # an httpx transport for S3, set by tests only
MAX_BYTES = 64 * 1024
BROWSER_SECONDS = 24 * 3600  # how long a browser may keep a picture, also after Forget (docs/reference/what-is-kept.md)
# The types served, by their first bytes. Never SVG, which can carry a script.
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))


def on(c: cfg.Config) -> bool:
    return bool(c.get(SETTING))


def sniff(data: bytes) -> str | None:
    """The picture's type from its first bytes, or None for anything but a JPEG or a PNG."""
    return next((mime for magic, mime in _MAGIC if data.startswith(magic)), None)


def initials(name: str | None) -> str:
    """Shown in place of a picture: the first letters of the first and last words, or ? for a name without letters."""
    letters = [next(ch for ch in word if ch.isalpha()) for word in (name or "").split()
               if any(ch.isalpha() for ch in word)]
    picked = letters[:1] + letters[1:][-1:]
    return "".join(ch.upper()[:1] for ch in picked) or "?"


def wanted(conn, c: cfg.Config) -> dict[str, int]:
    """{Telegram user id: person} for everyone whose picture is fetched: you, the people you track, and, when
    summaries are written for everyone (analysis.tracked_only_llm off), whoever you have a one-to-one chat with that
    is analysed. Never excluded or forgotten people, and nobody while pictures are off."""
    if not on(c):
        return {}
    return dict(conn.execute(
        """SELECT h.platform_user_id, p.id FROM handles h JOIN persons p ON p.id = h.person_id
           WHERE h.platform = 'telegram' AND p.forgotten_at IS NULL
             AND (p.id = %s OR (NOT p.excluded AND (p.tracked OR (%s AND EXISTS (
                   SELECT 1 FROM chats ch WHERE ch.counterpart_person_id = p.id AND ch.kind = 'direct'
                     AND ch.skipped_reason IS NULL AND NOT ch.excluded)))))
           ORDER BY h.id""",
        (db.me_person_id(conn), not c.get("analysis.tracked_only_llm", True))).fetchall())


_warned: set[str] = set()


def bucket(c: cfg.Config):
    """The S3 bucket from storage.s3 and the secret files, or None while any of them is missing. Used for uploads and
    reads while storage.photos is s3, and for queued deletes whatever it says."""
    keys = [cfg.read_secret(n, required=False) for n in S3_SECRETS]
    endpoint, name = c.get("storage.s3.endpoint"), c.get("storage.s3.bucket")
    if not (endpoint and name and all(keys)):
        return None
    return s3.Bucket(endpoint, name, access_key=keys[0], secret_key=keys[1], region=c.get("storage.s3.region"),
                     transport=transport)


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def place(c: cfg.Config) -> tuple[str | None, str | None]:
    """(where pictures are kept and read: database or s3, and None) or, while storage.photos asks for something that
    can't be used, (None, the reason). Then no picture is kept, shown or deleted for being in the wrong place: a
    secret file missing for a moment, or a misspelt value, mustn't empty the store."""
    asked = c.get(STORAGE) or "database"
    if asked not in PLACES:
        problem = f"The setting storage.photos is {asked!r}, and it takes database or s3"
    elif asked == "database":
        return "database", None
    else:
        missing = [f"storage.s3.{k}" for k in ("endpoint", "bucket") if not c.get(f"storage.s3.{k}")]
        missing += [f"the key {n if cfg.older_install() else n.upper()}" for n in S3_SECRETS if not cfg.read_secret(n, required=False)]
        if not missing:
            return "s3", None
        problem = "S3 is asked for (storage.photos: s3), but " + _and(missing) + \
            (" is" if len(missing) == 1 else " are") + " not set"
    if problem not in _warned:
        _warned.add(problem)
        log.warning("%s; until it is, no profile picture is fetched or shown, and none is deleted "
                    "(docs/guides/pictures-in-s3.md)", problem)
    return None, problem


def save(conn, pid: int, photo_id: int, data: bytes, c: cfg.Config | None = None) -> bool:
    """Keep a person's picture in place of any earlier one, where place() says. False, and nothing kept, for one that
    is too large or neither a JPEG nor a PNG, or while place() says nowhere. Someone forgotten or excluded since the pull began gets none: the lock
    waits for a Forget or an exclusion under way. An S3 upload that fails raises s3.S3Error."""
    mime = sniff(data)
    if mime is None or len(data) > MAX_BYTES:
        return False
    c = c or cfg.Config.load(conn)
    where = place(c)[0]
    if where is None:
        return False
    if where == "s3":
        return _save_s3(conn, c, pid, photo_id, mime, data)
    conn.execute(
        """INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes)
           SELECT id, %s, %s, %s FROM persons
           WHERE id = %s AND forgotten_at IS NULL AND NOT excluded FOR SHARE
           ON CONFLICT (person_id) DO UPDATE SET telegram_photo_id = EXCLUDED.telegram_photo_id,
               mime = EXCLUDED.mime, bytes = EXCLUDED.bytes, object_name = NULL, data_key = NULL,
               fetched_at = now()""", (photo_id, mime, data, pid))
    return True


def _save_s3(conn, c: cfg.Config, pid: int, photo_id: int, mime: str, data: bytes) -> bool:
    """Encrypt the picture with a new key, upload it under a random name, and keep the key and the name in the row."""
    name = (c.get("storage.s3.prefix") or "") + secrets.token_hex(16)
    key = Fernet.generate_key()
    # Queued for deletion before it exists, due in an hour, on a connection of its own so it stays queued whatever
    # happens to this transaction: a stop or a rollback between the upload and the row can't leave it behind.
    with db.tx() as side:
        side.execute("INSERT INTO photo_deletes (object_name, next_try) VALUES (%s, now() + interval '1 hour')",
                     (name,))
    bucket(c).put(name, Fernet(key).encrypt(data))
    kept = conn.execute(
        """INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes, object_name, data_key)
           SELECT id, %s, %s, NULL, %s, %s FROM persons
           WHERE id = %s AND forgotten_at IS NULL AND NOT excluded FOR SHARE
           ON CONFLICT (person_id) DO UPDATE SET telegram_photo_id = EXCLUDED.telegram_photo_id,
               mime = EXCLUDED.mime, bytes = NULL, object_name = EXCLUDED.object_name,
               data_key = EXCLUDED.data_key, fetched_at = now()
           RETURNING person_id""", (photo_id, mime, name, key, pid)).fetchone()
    if kept:
        conn.execute("DELETE FROM photo_deletes WHERE object_name = %s", (name,))
    else:  # forgotten or excluded meanwhile: the object goes now, not in an hour
        conn.execute("UPDATE photo_deletes SET next_try = now() WHERE object_name = %s", (name,))
    return True


def delete(conn, pid: int) -> None:
    """Delete one person's picture. One kept in S3 can't be read from then on (its key went with the row), and a
    trigger queues the object's deletion (run_deletes)."""
    conn.execute("DELETE FROM person_photos WHERE person_id = %s", (pid,))


def keep_only(conn, pids) -> int:
    """Delete every picture but those of pids, and say how many went."""
    return conn.execute("DELETE FROM person_photos WHERE NOT person_id = ANY(%s)", (list(pids),)).rowcount


def move(conn, gone: int, keep: int) -> None:
    """When two people are merged: the kept person takes the other's picture if they have none."""
    conn.execute("""UPDATE person_photos SET person_id = %(k)s WHERE person_id = %(g)s
                      AND NOT EXISTS (SELECT 1 FROM person_photos WHERE person_id = %(k)s)""", {"k": keep, "g": gone})


def stored(conn, pids=None, where: str | None = None) -> dict[int, int]:
    """{person: Telegram photo id} for the people who have a picture, or for those of pids who do; with where
    (database or s3), only the pictures kept there."""
    return dict(conn.execute(
        """SELECT person_id, telegram_photo_id FROM person_photos
           WHERE (%(p)s::bigint[] IS NULL OR person_id = ANY(%(p)s))
             AND (%(w)s::text IS NULL OR (object_name IS NULL) = (%(w)s = 'database'))""",
        {"p": pids, "w": where}).fetchall())


def shown(conn, c: cfg.Config, pids) -> dict[int, int]:
    """stored() for a page: only the pictures kept where storage.photos says, and none while pictures are off or
    storage.photos can't be used, so everyone else gets initials."""
    where = place(c)[0]
    return stored(conn, list(pids), where) if on(c) and where else {}


class Lost(Exception):
    """S3 no longer has the picture, or has something that doesn't open with its key. The message says which."""


class Stored(NamedTuple):
    photo_id: int
    mime: str
    data: bytes | None
    object_name: str | None
    data_key: bytes | None


def load(conn, pid: int) -> Stored | None:
    """One person's stored picture, or None. The image itself comes from image(), outside the transaction."""
    row = conn.execute("""SELECT f.telegram_photo_id, f.mime, f.bytes, f.object_name, f.data_key FROM person_photos f
                          JOIN persons p ON p.id = f.person_id
                          WHERE f.person_id = %s AND p.forgotten_at IS NULL""", (pid,)).fetchone()
    return Stored(row[0], row[1], bytes(row[2]) if row[2] is not None else None, row[3],
                  bytes(row[4]) if row[4] is not None else None) if row else None


def image(c: cfg.Config, found: Stored) -> bytes | None:
    """The picture's bytes: from the row, or fetched from S3 and decrypted with the row's key. None when it is kept
    somewhere storage.photos doesn't say; Lost when it is gone from S3 for good (delete_lost); s3.S3Error when S3
    can't be reached or answers with an error."""
    where = place(c)[0]
    if found.object_name is None:
        return found.data if where == "database" else None
    if where != "s3":
        return None
    token = bucket(c).get(found.object_name)
    if token is None:
        raise Lost("S3 no longer has a profile picture")
    try:
        return Fernet(found.data_key).decrypt(token)
    except InvalidToken:
        raise Lost("a profile picture in S3 doesn't open with its key") from None


def delete_lost(conn, pid: int, found: Stored) -> bool:
    """After image() raised Lost: delete the picture's row, so the next pull fetches it again and uploads it with a
    new key under a new name. False, and nothing deleted, when a pull replaced it while it was being read."""
    return conn.execute("DELETE FROM person_photos WHERE person_id = %s AND object_name = %s",
                        (pid, found.object_name)).rowcount > 0


def housekeep(conn, c: cfg.Config) -> int:
    """Delete the pictures kept anywhere but where storage.photos says (the next pull fetches them into the right
    place), then try the S3 deletes that are due. Says how many pictures it deleted. Commits as it goes. While
    storage.photos can't be used (place() says nowhere), no picture is deleted for its place."""
    here = place(c)[0]
    if here is None:
        run_deletes(conn, c)
        return 0
    gone = conn.execute("DELETE FROM person_photos WHERE (object_name IS NULL) <> %s",
                        (here == "database",)).rowcount
    conn.commit()
    if gone:
        log.info("deleted %s profile picture(s) kept outside %s, where storage.photos keeps them now", gone, here)
    run_deletes(conn, c)
    return gone


def run_deletes(conn, c: cfg.Config, limit: int = DELETE_BATCH) -> int:
    """Delete the due objects in photo_deletes from S3, each tried again later on failure (a minute, then doubling,
    at most a day). Without S3 set, they wait. Says how many went."""
    due = [r[0] for r in conn.execute(
        "SELECT object_name FROM photo_deletes WHERE next_try <= statement_timestamp() ORDER BY next_try LIMIT %s",
        (limit,))]
    conn.commit()
    if not due:
        return 0
    b = bucket(c)
    if b is None:
        return 0
    done = 0
    for name in due:
        try:
            b.delete(name)
        except S3Error as e:
            conn.execute("""UPDATE photo_deletes SET tries = tries + 1, last_error = %s,
                                next_try = now() + least(interval '1 minute' * power(2, tries), interval '1 day')
                            WHERE object_name = %s""", (str(e)[:200], name))
        else:
            conn.execute("DELETE FROM photo_deletes WHERE object_name = %s", (name,))
            done += 1
        conn.commit()
    return done


def status(conn, c: cfg.Config) -> dict:
    """For Status: where pictures go, why S3 isn't used if asked for, and the S3 deletes still waiting: those that
    failed, and those due for more than a few minutes (S3 not set any more, or housekeeping not running)."""
    where, problem = place(c)
    waiting, last_error = conn.execute(
        """SELECT count(*), (array_agg(last_error ORDER BY next_try DESC) FILTER (WHERE last_error IS NOT NULL))[1]
           FROM photo_deletes WHERE tries > 0 OR next_try < now() - interval '5 minutes'""").fetchone()
    return {"where": where, "problem": problem if on(c) else None, "waiting": waiting, "last_error": last_error,
            "s3_set": bucket(c) is not None}
