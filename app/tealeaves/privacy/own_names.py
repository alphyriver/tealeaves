"""Your own names, which the anonymiser replaces with Self without a setting (#548).

An export's account information and your Telegram account say what you are called. Those names and usernames are kept in
own_names, also the earlier ones, as older messages still have them. What an install stored before that counts too: the
name of the connected account, the sender that an HTML export's one-to-one chats showed to be you, and the one that a
single-chat export was taken to be you by (which goes when that chat is deleted).

They are no contact's names, so forgetting someone leaves them, and deleting a chat takes only the last kind. An account
that you forgot as a person is the exception: its name goes and isn't kept again, as nothing of a forgotten person is.
"""
from __future__ import annotations

import re

from .. import db

_UNKNOWN = re.compile(r"unknown(?:\s+\S+)?", re.IGNORECASE)
_CJK = re.compile(r"[\u3400-\u9fff]")


def _is_name(value: str) -> bool:
    """Whether value says who you are: not a placeholder, and no sign or single letter, which would be found everywhere."""
    return not (db.unnamed(value) or _UNKNOWN.fullmatch(value)) and any(map(str.isalnum, value)) \
        and (len(value) > 1 or _CJK.match(value) is not None)


def _forgotten(conn, user_id) -> bool:
    from .forget import suppression_key

    return conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s)",
                        (suppression_key("telegram", f"user{user_id}"),)).fetchone()[0]


def full_name(first, last) -> str:
    return " ".join(str(x).strip() for x in (first, last) if x and str(x).strip())


def keep(conn, user_id, name: str | None, usernames=()) -> bool:
    """Keep what the Telegram account user_id, which is yours, is called. Whether any of it wasn't kept before."""
    if not str(user_id or "").isdecimal() or _forgotten(conn, user_id):
        return False
    found = {("name", (name or "").strip())} | {("username", str(u or "").strip().lstrip("@")) for u in usernames}
    rows = [(int(user_id), kind, value) for kind, value in sorted(found) if _is_name(value)]
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO own_names (user_id, kind, value) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", rows)
        return bool(rows) and cur.rowcount > 0


def keep_from_export(conn, info) -> bool:
    """keep, for the account information (personal_information) of a Telegram Desktop export."""
    return isinstance(info, dict) and keep(
        conn, info.get("user_id"), full_name(info.get("first_name"), info.get("last_name")), [info.get("username")])


def keep_from_known_export(conn, info) -> bool:
    """keep_from_export, for an export that was imported before (#588): only when its account is stored as yours, so that
    nobody becomes you by it."""
    return isinstance(info, dict) and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s AND person_id = %s)",
        (f"user{info.get('user_id')}", db.me_person_id(conn))).fetchone()[0] and keep_from_export(conn, info)


def _connected(conn) -> tuple | None:
    """(user id, name, username) of the connected Telegram account."""
    return conn.execute("SELECT user_id, display_name, username FROM telegram_account WHERE id = 1 AND user_id IS NOT NULL"
                        ).fetchone()


def keep_connected(conn) -> None:
    """keep, for the connected Telegram account, before it is disconnected or another one takes its place."""
    if account := _connected(conn):
        keep(conn, account[0], account[1], [account[2]])


def known(conn) -> tuple[list[str], list[str]]:
    """(your names, your usernames without the @), from everything above."""
    found = conn.execute("SELECT kind, value FROM own_names ORDER BY kept_at, kind, value").fetchall()
    if (account := _connected(conn)) and not _forgotten(conn, account[0]):
        found += [("name", account[1]), ("username", account[2])]
    ids = [r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND person_id = %s "
                                      "ORDER BY id", (db.me_person_id(conn),))]
    found += [("name", i.removeprefix("name:")) for i in ids if i.startswith("name:")]
    found += [("name", r[0]) for r in conn.execute(
        "SELECT report->'owner_guess'->>'name' FROM imports WHERE report->'owner_guess'->>'id' = ANY(%s) ORDER BY id", (ids,))]
    out: dict[str, dict[str, None]] = {"name": {}, "username": {}}
    for kind, value in found:
        if value and _is_name(value := value.strip().lstrip("@" if kind == "username" else "")):
            out[kind][value] = None
    return list(out["name"]), list(out["username"])
