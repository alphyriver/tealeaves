"""Finding out which account of yours sent a message from before 0.14.0 (#550), by reading the exports again.

Since 0.14.0 a message of yours says by which handle it counts as yours (messages.sent_as), so that an account that isn't you can
be taken back (not_me.py). For an older one an export says it. Reading it again writes only that: no message is added, moved or
changed, and nothing starts or stops counting by it. That happens when you take an account back, and its page says so first.

A message is found by its chat, its number and the moment it was sent. One that an export has from somebody else than the
store does is left as it is, and counts with those that no export has (unknown).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import chat_accounts, chats as chat_store, config as cfg, db, logs
from .importers.common import said

log = logging.getLogger(__name__)

STATE = "who_sent"  # in app state: {"asked", "began", "done": when, "pull": still to ask Telegram, "files", "unreadable", "found": how many}
_OLD = "m.sender_person_id = %(me)s AND m.sent_as IS NULL"  # a message m of yours that nothing says the account of


def unknown(conn) -> int:
    """How many messages count as yours without a word of which account sent them."""
    return conn.execute(f"SELECT count(*) FROM messages m WHERE {_OLD}", {"me": db.me_person_id(conn)}).fetchone()[0]


def any_unknown(conn) -> bool:
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM messages m WHERE {_OLD})", {"me": db.me_person_id(conn)}).fetchone()[0]


def ask(conn) -> None:
    """Have the importer read the exports in done/ again, and the next pull ask Telegram. Nothing new while it is at it."""
    if not waits(conn):
        cfg.set_state(conn, STATE, {"asked": now(), "pull": True})


def state(conn) -> dict:
    return cfg.get_state(conn, STATE) or {}


def waits(conn) -> bool:
    """Whether the importer has still to read the exports that you asked for."""
    return bool((s := state(conn)).get("asked") and not s.get("done"))


def note(conn, **said) -> None:
    cfg.set_state(conn, STATE, {**state(conn), **said})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Reading:
    """What exports, or a pull, say about the messages that are here: read() each chat of them."""

    def __init__(self, conn, platform: str = "telegram"):
        self.conn, self.platform, self.found = conn, platform, 0

    def read(self, chat) -> None:
        """One chat of an export (importers.common.ParsedChat). In a transaction of its own. Another account of yours numbers its
        messages on its own, so a chat that is noted as that one's isn't looked at, but for a large group, which has one number for
        everyone."""
        conn = self.conn
        base = chat_accounts.telegram_id(chat.platform_chat_id)
        chat_store.hold_people(conn)
        chat_store.hold(conn, self.platform, base)
        me = db.me_person_id(conn)
        rows = conn.execute(
            f"""SELECT ch.id FROM chats ch WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
                  AND (ch.account IS NULL OR %(a)s::text IS NULL OR ch.shared_numbers
                       OR ch.account IN (SELECT id FROM handles WHERE platform = %(p)s AND platform_user_id = %(a)s))
                  AND EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id AND {_OLD}) ORDER BY ch.id""",
            {"p": self.platform, "c": base, "me": me, "a": chat.account}).fetchall()
        # Those that are you, or that you said aren't you, as their older messages can still be here as yours
        handles = dict(conn.execute(
            """SELECT platform_user_id, id FROM handles WHERE platform = %s AND platform_user_id = ANY(%s) AND (person_id = %s OR yours = 'no')""",
            (self.platform, list({m.sender_platform_id for m in chat.messages if m.sender_platform_id}), me)).fetchall()) if rows else {}
        theirs = [m for m in chat.messages if m.timed and m.sender_platform_id in handles]
        known = dict(conn.execute("SELECT platform_user_id, person_id FROM handles WHERE platform = %s AND platform_user_id = ANY(%s)",
                                  (self.platform, list({m.sender_platform_id for m in chat.messages if m.sender_platform_id}))).fetchall()) if theirs else {}
        for (cid,) in rows if theirs else ():
            shifts = chat_accounts.same_times(conn, cid, said(chat.messages, known.get))
            self.found += conn.execute(
                f"""UPDATE messages m SET sent_as = x.handle FROM unnest(%(n)s::text[], %(at)s::timestamptz[], %(h)s::bigint[], %(b)s::text[]) x(n, at, handle, body)
                    WHERE m.chat_id = %(c)s AND m.platform_message_id = x.n AND {_OLD}
                      AND (m.sent_at = x.at OR m.body = x.body AND extract(epoch FROM m.sent_at - x.at) = ANY(%(s)s::numeric[]))""",
                {"n": [m.platform_message_id for m in theirs], "at": [m.sent_at for m in theirs], "h": [handles[m.sender_platform_id] for m in theirs],
                 "b": [m.body for m in theirs], "c": cid, "me": me, "s": list(shifts)}).rowcount
        conn.commit()


def read(conn, chats) -> int:
    """What these chats of one export say. How many messages it found the sender of. In transactions of its own."""
    reading = Reading(conn)
    for chat in chats:
        reading.read(chat)
    return reading.found


def after_an_import(conn, chats) -> None:
    """The same, for an export that was just imported. What stops it doesn't make the import a failed one."""
    try:
        if any_unknown(conn):
            read(conn, chats)
    except Exception as e:
        conn.rollback()
        log.warning("an export couldn't be read for who sent your older messages: %s", logs.what(e))


def missing(conn, platform_chat_id: str) -> list[int]:
    """The numbers of the messages of yours in this chat, or in what is left of it from before, that nothing says the account of, for a
    pull to ask Telegram about."""
    return [r[0] for r in conn.execute(
        f"""SELECT DISTINCT m.platform_message_id::bigint FROM messages m JOIN chats ch ON ch.id = m.chat_id AND ch.platform = 'telegram'
              AND split_part(ch.platform_chat_id, '@', 1) = %(c)s WHERE {_OLD} AND m.platform_message_id ~ '^[0-9]{{1,18}}$'
            ORDER BY 1""", {"c": platform_chat_id, "me": db.me_person_id(conn)})]
