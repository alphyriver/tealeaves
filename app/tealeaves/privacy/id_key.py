"""The ids of the people you forgot, kept under a key (#596).

An import recognises someone forgotten by their id, and only a hash of it is kept. A plain hash can be checked by whoever
has the database: Telegram's ids are numbers, and there aren't many. So each is hashed once more, with a key made from
pseudonym.key, which no backup holds:

    forgotten:<mark of the key>:<HMAC, with that key, of "forgotten:<SHA-256 of platform and id>">

The mark says which key a row needs, also after a restore. Forget writes this form. What an earlier version left is put
into it at the start (update), all in one transaction.

Without that key nobody forgotten can be recognised, and an import would bring them back. So while an id here is under
another key, or there is none, nothing is imported and nobody can be forgotten (trouble). Where nobody was forgotten,
nothing asks for the key. When a key is gone for good, you can say so on the server (give_up): nothing waits for its ids then.

The hashes of their names say the same way which key they need (forgotten_names.py, #598). An import doesn't ask for those, but
a text that leaves does.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from psycopg import DatabaseError
from psycopg.types.json import Jsonb

from .. import config as cfg

log = logging.getLogger(__name__)

PREFIX = "forgotten:"
LABEL = b"forgotten-id|"
PLAIN = re.compile(rf"{PREFIX}[0-9a-f]{{64}}(?![0-9a-f])")
GIVEN_UP = "forgotten_keys_given_up"  # in app state: the marks of the keys that you said are gone for good
PAUSED = "imports_paused"  # in app state: what the importer said last, as {"why", "people", "mark" of its key, "until"}

NO_KEY, OTHER_KEY, NOT_YET, NAMES = "no_key", "other_key", "not_yet", "names"
_NOBODY = object()
_one: ContextVar = ContextVar("one_key", default=_NOBODY)  # what is in pseudonym.key, for the work under way (one_key)


class CantTell(RuntimeError):
    """tealeaves can't tell who was forgotten, so nothing may be imported and nobody forgotten."""

    def __init__(self, trouble: Trouble):
        super().__init__(str(trouble))
        self.trouble = trouble


def _secret_now() -> bytes | None:
    """What is in pseudonym.key, or None when it is missing, can't be read or isn't a whole key."""
    try:
        return secret_in(cfg.read_secret("pseudonym.key", required=False) or "")
    except (OSError, UnicodeError):
        return None


def secret_in(text: str) -> bytes | None:
    """The key in what pseudonym.key has, as the keys service and the anonymiser take it, or None when it isn't a whole one."""
    try:
        secret = base64.urlsafe_b64decode(text)
    except (binascii.Error, ValueError):
        return None
    return secret if len(secret) == 32 else None


def _secret() -> bytes | None:
    return _secret_now() if (secret := _one.get()) is _NOBODY else secret


def key() -> bytes | None:
    """The key that the ids are hashed with, or None without a pseudonym.key that works."""
    return hashlib.sha256(LABEL + secret).digest() if (secret := _secret()) else None


@contextmanager
def one_key():
    """Go by one key in here, whatever happens to the file meanwhile: what check() found and what is looked for by it then
    agree. check() and ready() take the one that is there when they are called."""
    before = _one.set(_secret_now())
    try:
        yield
    finally:
        _one.reset(before)


def _look_again() -> None:
    if _one.get() is not _NOBODY:
        _one.set(_secret_now())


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
    """Why tealeaves can't tell who was forgotten, and how many people that is about. 0: only chats that were deleted, or,
    unless kept, nobody was forgotten yet."""
    why: str
    people: int
    kept: bool = True

    def __str__(self) -> str:
        return {NO_KEY: "pseudonym.key is missing, so nobody you forgot can be recognised",
                OTHER_KEY: "the ids of people you forgot were saved with a different pseudonym.key",
                NOT_YET: "the ids of people you forgot aren't under their key yet",
                NAMES: "the names tealeaves found were saved with a different pseudonym.key"}[self.why]


def ready(conn) -> None:
    """Raise CantTell unless someone can be forgotten: with a key, this database's own, and with every id from before under
    it. With another one they would be lost again once its own is back."""
    _look_again()
    _back_again(conn)
    if (t := trouble(conn)) is not None and t.why == NOT_YET:
        try:
            with conn.transaction():
                update(conn)
        except DatabaseError as e:
            _say_why_not(e)
            raise CantTell(t) from e
        t = trouble(conn)
    if t is None and key() is None:
        t = Trouble(NO_KEY, 0, kept=False)
    if t is None and not _reads_the_names(conn):
        t = Trouble(NAMES, 0, kept=False)
    if t is not None:
        raise CantTell(t)


def _reads_the_names(conn) -> bool:
    """Whether the key that is here is the one that this database's names were saved with, as far as it has any: those you
    retired on Names found, as their key is gone, don't count."""
    if (secret := _secret()) is None:
        return False
    f = Fernet(base64.urlsafe_b64encode(secret))
    try:
        for (enc,) in conn.execute("SELECT real_value_enc FROM pseudonyms WHERE source IN ('presidio', 'llm_sweep', 'name_model') AND retired_at IS NULL"):
            f.decrypt(bytes(enc))
    except InvalidToken:
        return False
    return True


# Every id of someone forgotten that an import looks for, and whose it is
_KEPT = f"""SELECT platform_user_id AS said, person_id FROM handles WHERE platform_user_id LIKE '{PREFIX}%%'
            UNION ALL SELECT split_part(platform_chat_id, '@', 1), NULL FROM chats WHERE platform_chat_id LIKE '{PREFIX}%%'
            UNION ALL SELECT x, NULL FROM settings, jsonb_array_elements_text(CASE WHEN jsonb_typeof(value->'chats') = 'array'
                        THEN value->'chats' ELSE '[]' END) x WHERE key = 'filters.exclude' AND x LIKE '{PREFIX}%%'"""


def trouble(conn) -> Trouble | None:
    """Why it can't be told who was forgotten, or None when it can: every id is under the key that is here, or under one that you
    said is gone for good."""
    k = key()
    n, people, is_plain = conn.execute(
        f"""SELECT count(*), count(DISTINCT person_id), bool_and(said ~ '^{PREFIX}[0-9a-f]{{64}}$') FROM ({_KEPT}) kept
            WHERE NOT split_part(said, ':', 2) = ANY(%s)""", ([*cfg.get_state(conn, GIVEN_UP, []), *([mark(k)] if k else [])],)).fetchone()
    if not n:
        return None
    why = NO_KEY if k is None else OTHER_KEY if not is_plain else NOT_YET if _reads_the_names(conn) else NAMES
    return Trouble(why, people)


def some_unknown(conn) -> bool:
    """Whether any id here is under a key that isn't, also under one that is gone for good. Then nobody can say that someone was
    never forgotten, so an id from a file isn't written into the database."""
    k = key()
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM ({_KEPT}) kept WHERE split_part(said, ':', 2) <> %s)", (mark(k) if k else "",)).fetchone()[0]


def names_wait_for(conn) -> list[str]:
    """The marks of the keys that the names of people you forgot wait for. "" for those without one, as long as the ids, or the
    names found, say that the key was replaced: it may be theirs too."""
    k = key()
    waits = [r[0] for r in conn.execute("SELECT DISTINCT key_mark FROM forgotten_name_hashes WHERE NOT key_mark = ANY(%s) ORDER BY 1",
                                        ([*cfg.get_state(conn, GIVEN_UP, []), *([mark(k)] if k else [])],))]
    if conn.execute("SELECT EXISTS (SELECT 1 FROM forgotten_name_hashes WHERE key_mark IS NULL)").fetchone()[0] \
            and (t := trouble(conn)) is not None and t.why in (OTHER_KEY, NAMES):
        waits.append("")
    return waits


def waits_for(conn) -> tuple[list[str], int]:
    """The marks of the keys that ids and names here wait for, and how many people the ids are about. What an earlier version left
    without a key isn't among them: the key that is here does for it."""
    marks, people = conn.execute(
        f"""SELECT coalesce(array_agg(DISTINCT split_part(said, ':', 2)), '{{}}'), count(DISTINCT person_id) FROM ({_KEPT}) kept
            WHERE NOT said ~ '^{PREFIX}[0-9a-f]{{64}}$' AND NOT split_part(said, ':', 2) = ANY(%s)""",
        ([*cfg.get_state(conn, GIVEN_UP, []), *([mark(k)] if (k := key()) else [])],)).fetchone()
    return sorted({*marks, *names_wait_for(conn)} - {""}), people


def give_up(conn, told: tuple[list[str], int]) -> None:
    """The keys that ids and names here wait for are gone for good: nobody waits for them any more, so an import can bring those
    people back, and their names are treated like a stranger's. The ids and the hashes stay, and with the earlier key they are recognised again. told: what you were told (waits_for); raises
    CantTell when that changed, or when there is no key now."""
    from .. import chats

    chats.hold_people(conn, alone=True)
    _look_again()
    t, now = trouble(conn), waits_for(conn)
    if t is None and not now[0]:
        return
    if t is not None and t.why != OTHER_KEY or key() is None or now != told:
        raise CantTell(t or Trouble(OTHER_KEY if key() else NO_KEY, 0))
    cfg.set_state(conn, GIVEN_UP, sorted({*cfg.get_state(conn, GIVEN_UP, []), *told[0]}))


def _back_again(conn) -> None:
    """A key that you gave up and that is here again isn't given up any more: should it go again, imports wait again."""
    given = cfg.get_state(conn, GIVEN_UP, [])
    if given and (k := key()) and mark(k) in given:
        cfg.set_state(conn, GIVEN_UP, [m for m in given if m != mark(k)])


def check(conn) -> None:
    """Raise CantTell while it can't be told who was forgotten. Under hold_people it stays true until the caller commits."""
    _look_again()
    if (t := trouble(conn)) is not None:
        raise CantTell(t)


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
    another key, or the names here are: no single key could then read them all."""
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


_said: str | None = None  # why the last update didn't work, as the log has it


def _say_why_not(e: Exception) -> None:
    from .. import logs
    global _said

    if (why := logs.what(e)) != _said:
        log.error("the ids of the people you forgot couldn't be put under their key, so nothing is imported: %s", why)
    _said = why


def update_at_start(conn) -> None:
    """update(), for a start: what stops it changes nothing and doesn't keep the app from starting. Imports wait until a later
    start, or the importer, has done it. Said once in the log."""
    global _said

    conn.commit()
    try:
        _back_again(conn)
        if done := update(conn):
            log.info("the ids of the people you forgot are under a key now: %d rows", done)
        _mark_names(conn)
        conn.commit()
        _said = None
    except Exception as e:
        conn.rollback()
        _say_why_not(e)


def _mark_names(conn) -> None:
    """Say of the names kept before 0.14.0 that they need the key that is here. Had it been replaced by then, nobody can tell: they
    are looked for with it all the same, and not found, as before."""
    if (k := key()) and trouble(conn) is None and not some_unknown(conn) and _reads_the_names(conn):
        conn.execute("UPDATE forgotten_name_hashes SET key_mark = %s WHERE key_mark IS NULL", (mark(k),))
        from . import forgotten_names
        forgotten_names.remove_finds_once(conn)


def note_paused(conn, every_s: int = 60) -> Trouble | None:
    """For the importer, each round: why it may not import, kept for the pages until a few rounds later. It can have another
    key than the web app, or none where the compose file is an older one."""
    _back_again(conn)
    t = trouble(conn)
    if t is not None and t.why == NOT_YET:
        update_at_start(conn)
        t = trouble(conn)
    k = key()
    now = {"why": t.why, "people": t.people, "mark": k and mark(k)} if t else None
    before = cfg.get_state(conn, PAUSED)
    if before or now:
        until = datetime.now().astimezone() + timedelta(seconds=3 * every_s + 60)
        cfg.set_state(conn, PAUSED, now and {**now, "until": until.isoformat()})
    if (before and {name: v for name, v in before.items() if name != "until"}) != now:
        log.warning("nothing is imported: %s. Import says what to do", t) if t else log.info("imports go on")
    return t


def for_pages(conn) -> dict | None:
    """What the pages say about it, or None: "why" as in Trouble, how many "people", and whether only the "importer" has the
    problem, as with a compose file from before 0.14.0, which doesn't give it the key. What it said with the key that is here
    now is over, and so is what it said long ago."""
    t, said = trouble(conn), cfg.get_state(conn, PAUSED)
    if t is not None:
        return {"kind": "forgotten", "why": t.why, "people": t.people, "importer": False}
    k = key()
    if said and said.get("until") and said["mark"] != (k and mark(k)) and datetime.fromisoformat(said["until"]) > datetime.now().astimezone():
        return {"kind": "forgotten", "why": said["why"], "people": said["people"], "importer": True}
    return None
