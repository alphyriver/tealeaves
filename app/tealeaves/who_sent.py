"""Finding out which account of yours sent a message from before 0.14.0 (#550), by reading the exports again.

Since 0.14.0 a message of yours says by which handle it counts as yours (messages.sent_as), and a chat whose it is
(chats.account), so that an account that isn't you can be taken back (not_me.py). For older ones an export says both. Reading it
again writes only those two: no message is added, moved or changed, and nothing starts or stops counting by it. That happens
when you take an account back, and its page says so first.

A message is found by its chat, its number and the moment it was sent. One that an export has from somebody else than the
store does is left as it is, and counts with those that no export has (unknown).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import chat_accounts, chats as chat_store, config as cfg, db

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
    """What one or more exports, or a pull, say about the messages that are here. read() each chat of them, then end()."""

    def __init__(self, conn, platform: str = "telegram"):
        self.conn, self.platform, self.found = conn, platform, 0
        self._seen: dict[tuple[int, str], set[int]] = {}  # {(a chat whose account isn't known, the export's): its messages in it}

    def _handles(self, ids) -> dict[str, int]:
        """{platform id: handle} of those that are you, or that you said aren't you, as their older messages can still be here as
        yours."""
        return dict(self.conn.execute(
            """SELECT platform_user_id, id FROM handles WHERE platform = %s AND platform_user_id = ANY(%s) AND (person_id = %s OR yours = 'no')""",
            (self.platform, list(ids), db.me_person_id(self.conn))).fetchall())

    def read(self, chat) -> None:
        """One chat of an export (importers.common.ParsedChat). In a transaction of its own."""
        conn, sent = self.conn, {m.platform_message_id: m.sent_at if m.timed else None for m in chat.messages}
        base = chat_accounts.telegram_id(chat.platform_chat_id)
        chat_store.hold_people(conn)
        chat_store.hold(conn, self.platform, base)
        me = db.me_person_id(conn)
        rows = conn.execute(
            f"""SELECT ch.id, ch.account IS NULL AND NOT ch.mixed AND (ch.kind = 'saved') = %(saved)s FROM chats ch
                WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
                  AND (ch.account IS NULL OR EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id AND {_OLD})) ORDER BY ch.id""",
            {"saved": chat.kind == "saved", "p": self.platform, "c": base, "me": me}).fetchall()
        handles = self._handles({m.sender_platform_id for m in chat.messages if m.sender_platform_id}) if rows else {}
        theirs = [m for m in chat.messages if m.timed and m.sender_platform_id in handles]
        for cid, no_account in rows:
            agree, _, shifts = chat_accounts.compare(conn, cid, sent)
            if theirs:
                self.found += conn.execute(
                    f"""UPDATE messages m SET sent_as = x.handle FROM unnest(%(n)s::text[], %(at)s::timestamptz[], %(h)s::bigint[], %(b)s::text[]) x(n, at, handle, body)
                        WHERE m.chat_id = %(c)s AND m.platform_message_id = x.n AND {_OLD}
                          AND (m.sent_at = x.at OR m.body = x.body AND extract(epoch FROM m.sent_at - x.at) = ANY(%(s)s::numeric[]))""",
                    {"n": [m.platform_message_id for m in theirs], "at": [m.sent_at for m in theirs], "h": [handles[m.sender_platform_id] for m in theirs],
                     "b": [m.body for m in theirs], "c": cid, "me": me, "s": list(shifts)}).rowcount
            if no_account and agree and chat.account:
                self._seen.setdefault((cid, chat.account), set()).update(r[0] for r in conn.execute(
                    "SELECT id FROM messages WHERE chat_id = %s AND platform_message_id = ANY(%s)", (cid, list(sent))))
        conn.commit()

    def end(self) -> None:
        """Note whose a chat from before is, where one account's exports have all of it and no other's do. It goes on counting
        or not as it did."""
        conn, whole = self.conn, {}
        for (cid, account), seen in self._seen.items():
            chat_store.hold_people(conn)
            if conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (cid,)).fetchone()[0] == len(seen):
                whole.setdefault(cid, []).append(account)
            conn.commit()
        for cid, accounts in sorted(whole.items()):
            chat_store.hold_people(conn)
            if len(accounts) == 1 and (handle := self._handles(accounts).get(accounts[0])):
                conn.execute(
                    """UPDATE chats ch SET account = %(h)s WHERE id = %(c)s AND account IS NULL AND deleted_at IS NULL AND NOT EXISTS (
                         SELECT 1 FROM chats o WHERE o.platform = ch.platform AND o.account = %(h)s AND (o.kind = 'saved') = (ch.kind = 'saved')
                           AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1))""", {"h": handle, "c": cid})
            conn.commit()
        self._seen.clear()


def read(conn, chats) -> int:
    """What these chats of one export say. How many messages it found the sender of. In transactions of its own."""
    reading = Reading(conn)
    for chat in chats:
        reading.read(chat)
    reading.end()
    return reading.found


def missing(conn, chat_id: int) -> list[int]:
    """The numbers of the messages of yours in this chat that nothing says the account of, for a pull to ask Telegram about."""
    return [r[0] for r in conn.execute(
        f"""SELECT m.platform_message_id::bigint FROM messages m WHERE m.chat_id = %(c)s AND {_OLD} AND m.platform_message_id ~ '^[0-9]{{1,18}}$'
            ORDER BY 1""", {"c": chat_id, "me": db.me_person_id(conn)})]
