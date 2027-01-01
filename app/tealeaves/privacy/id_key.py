"""The ids of the people you forgot, kept under a key (#596).

An import recognises someone forgotten by their id, and only a hash of it is kept. A plain hash can be checked by whoever
has the database: Telegram's ids are numbers, and there aren't many. So each is hashed once more, with a key made from
pseudonym.key, which no backup holds:

    forgotten:<mark of the key>:<HMAC, with that key, of "forgotten:<SHA-256 of platform and id>">

The mark says which key a row needs, also after a restore. Forget writes this form. What an earlier version left is put
into it at the start (update), all in one transaction.

Without that key nobody forgotten can be recognised, and an import would bring them back. So while an id here is under
another key, or there is none, nothing is imported and nobody can be forgotten (trouble). Where nobody was forgotten,
nothing asks for the key.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import re
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from .. import config as cfg

log = logging.getLogger(__name__)

PREFIX = "forgotten:"
LABEL = b"forgotten-id|"
PLAIN = re.compile(rf"{PREFIX}[0-9a-f]{{64}}(?![0-9a-f])")
PAUSED = "imports_paused"  # in app state: what the importer said last, as {"why", "people"}

NO_KEY, OTHER_KEY, NOT_YET = "no_key", "other_key", "not_yet"


class CantTell(RuntimeError):
    """tealeaves can't tell who was forgotten, so nothing may be imported and nobody forgotten."""


def key() -> bytes | None:
    """The key that the ids are hashed with, or None when pseudonym.key is missing, can't be read or isn't a whole one."""
    try:
        secret = cfg.read_secret("pseudonym.key", required=False)
        whole = secret and len(base64.urlsafe_b64decode(secret)) == 32  # as the keys service and the anonymiser take it
    except (OSError, UnicodeError, binascii.Error, ValueError):
        return None
    return hashlib.sha256(LABEL + secret.encode()).digest() if whole else None


def mark(k: bytes) -> str:
    return hmac.new(k, b"mark", hashlib.sha256).hexdigest()[:12]


def plain(platform: str, said: str) -> str:
    """The hash without a key, as 0.13.0 kept it."""
    return PREFIX + hashlib.sha256(f"{platform}:{said}".encode()).hexdigest()


def under(k: bytes, hashed: str) -> str:
    return f"{PREFIX}{mark(k)}:{hmac.new(k, hashed.encode(), hashlib.sha256).hexdigest()}"


def hide(platform: str, said: str) -> str:
    """What is kept in place of an id. Without a key it is the plain hash: nothing may store it then (trouble), and what an
    earlier version left is still found by it."""
    k = key()
    return under(k, plain(platform, said)) if k else plain(platform, said)


@dataclass(frozen=True)
class Trouble:
    """Why tealeaves can't tell who was forgotten, and how many people that is about. 0: only chats that were deleted."""
    why: str
    people: int

    def __str__(self) -> str:
        return {NO_KEY: "pseudonym.key is missing, so nobody you forgot can be recognised",
                OTHER_KEY: "the ids of people you forgot were saved with a different pseudonym.key",
                NOT_YET: "the ids of people you forgot aren't under their key yet"}[self.why]


def ready(conn) -> None:
    """Raise CantTell unless someone can be forgotten: with a key, and with every id from before under it."""
    if (t := trouble(conn)) is not None and t.why == NOT_YET:
        update(conn)
        t = trouble(conn)
    if t is not None or key() is None:
        raise CantTell(str(t or Trouble(NO_KEY, 0)))


# Every id of someone forgotten that an import looks for, and whose it is
_KEPT = f"""SELECT platform_user_id AS said, person_id FROM handles WHERE platform_user_id LIKE '{PREFIX}%%'
            UNION ALL SELECT split_part(platform_chat_id, '@', 1), NULL FROM chats WHERE platform_chat_id LIKE '{PREFIX}%%'
            UNION ALL SELECT x, NULL FROM settings, jsonb_array_elements_text(CASE WHEN jsonb_typeof(value->'chats') = 'array'
                        THEN value->'chats' ELSE '[]' END) x WHERE key = 'filters.exclude' AND x LIKE '{PREFIX}%%'"""


def trouble(conn) -> Trouble | None:
    """Why it can't be told who was forgotten, or None when it can: every id is under the key that is here."""
    k = key()
    n, people, is_plain = conn.execute(
        f"""SELECT count(*), count(DISTINCT person_id), bool_and(said ~ '^{PREFIX}[0-9a-f]{{64}}$') FROM ({_KEPT}) kept
            WHERE NOT said LIKE %s""", (f"{PREFIX}{mark(k)}:%" if k else "",)).fetchone()
    return Trouble(NO_KEY if k is None else NOT_YET if is_plain else OTHER_KEY, people) if n else None


def check(conn) -> None:
    if (t := trouble(conn)) is not None:
        raise CantTell(str(t))


def _again(value, k: bytes):
    """A value, or what is in a list or a map, with each plain hash under the key."""
    if isinstance(value, dict):
        return {name: _again(v, k) for name, v in value.items()}
    if isinstance(value, list):
        return [_again(v, k) for v in value]
    return PLAIN.sub(lambda m: under(k, m[0]), value) if isinstance(value, str) else value


def update(conn) -> int:
    """Put the plain hashes that an earlier version left under the key, in every place that has them, and say how many rows
    that was. In the caller's transaction, so all of them or none. With none left it only looks. Not while any is under
    another key: no single key could then read them all."""
    from .. import chats, runs

    if (t := trouble(conn)) is None and not _in_reports(conn) or t is not None and t.why != NOT_YET:
        return 0
    k = key()
    if k is None:
        return 0
    chats.hold_people(conn, alone=True)  # as Forget does
    done = 0
    for table, column in (("handles", "platform_user_id"), ("chats", "platform_chat_id")):
        for rid, said in conn.execute(f"SELECT id, {column} FROM {table} WHERE {column} ~ '^{PREFIX}[0-9a-f]{{64}}(@|$)' ORDER BY id").fetchall():
            conn.execute(f"UPDATE {table} SET {column} = %s WHERE id = %s", (_again(said, k), rid))
            done += 1
    if (row := conn.execute("SELECT value FROM settings WHERE key = 'filters.exclude'").fetchone()) and (new := _again(row[0], k)) != row[0]:
        conn.execute("UPDATE settings SET value = %s WHERE key = 'filters.exclude'", (Jsonb(new),))
        done += 1
    for rid, conf in conn.execute(f"SELECT id, config FROM analysis_runs WHERE config::text ~ '{PLAIN.pattern}' ORDER BY id").fetchall():
        conf = _again(conf, k)  # and the run's fingerprint is that of what is kept with it
        conn.execute("UPDATE analysis_runs SET config = %s, config_hash = %s WHERE id = %s", (Jsonb(conf), runs.config_hash(conf), rid))
        done += 1
    for rid, report in conn.execute(f"SELECT id, report FROM imports WHERE report->>'owner_guess' ~ '{PLAIN.pattern}' ORDER BY id").fetchall():
        conn.execute("UPDATE imports SET report = %s WHERE id = %s", (Jsonb({**report, "owner_guess": _again(report["owner_guess"], k)}), rid))
        done += 1
    return done


def _in_reports(conn) -> bool:
    """Whether a run's settings or an import's report still has a plain hash, which no import looks for."""
    return conn.execute(
        f"""SELECT EXISTS (SELECT 1 FROM analysis_runs WHERE config::text ~ '{PLAIN.pattern}')
                OR EXISTS (SELECT 1 FROM imports WHERE report->>'owner_guess' ~ '{PLAIN.pattern}')""").fetchone()[0]


def update_at_start(conn) -> None:
    """update(), for a start: what stops it changes nothing and doesn't keep the app from starting. Imports wait until a later
    start, or the importer, has done it."""
    conn.commit()
    try:
        if done := update(conn):
            log.info("the ids of the people you forgot are under a key now: %d rows", done)
        conn.commit()
    except Exception as e:
        from .. import logs
        conn.rollback()
        log.error("the ids of the people you forgot couldn't be put under their key, so nothing is imported: %s", logs.what(e))


def note_paused(conn) -> Trouble | None:
    """For the importer, each round: why it may not import, kept for the pages. It can have another key than the web app, or
    none where the compose file is an older one."""
    t = trouble(conn)
    if t is not None and t.why == NOT_YET:
        update_at_start(conn)
        t = trouble(conn)
    now = {"why": t.why, "people": t.people} if t else None
    if cfg.get_state(conn, PAUSED) != now:
        cfg.set_state(conn, PAUSED, now)
        log.warning("nothing is imported: %s. Import says what to do", t) if t else log.info("imports go on")
    return t


def for_pages(conn) -> dict | None:
    """What the pages say about it, or None: "why" as in Trouble, how many "people", and whether only the "importer" has the
    problem, as with a compose file from before 0.14.0, which doesn't give it the key."""
    t, said = trouble(conn), cfg.get_state(conn, PAUSED)
    if t is not None and t.why != NOT_YET:
        return {"kind": "forgotten", "why": t.why, "people": t.people, "importer": False}
    if said:
        return {"kind": "forgotten", "why": said["why"], "people": said["people"], "importer": True}
    return None
