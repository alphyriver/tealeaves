"""Your own names, which the anonymiser replaces with Self without a setting (#548).

An export's account information and your Telegram account say what you are called. Those names and usernames are kept in
own_names, also the earlier ones, as older messages still have them. What an install stored before that counts too: the
name of the connected account, the sender that an HTML export's one-to-one chats showed to be you, and the one that a
single-chat export was taken to be you by (which goes when that chat is deleted).

They are no contact's names, so forgetting someone leaves them, and deleting a chat takes only the last kind. An account
that you forgot as a person is the exception: its name goes and isn't kept again, as nothing of a forgotten person is, until
you say that the account is yours by its id.

The account information of an export is kept before it is known whose it is (own_accounts.py). While that account belongs to
someone else here, its names are theirs and get their stand-in (of_others), so that they are replaced in every text either way,
and go when that person is forgotten or deleted with their last chat. A delete leaves them while the page still asks whether
the account is yours: they are replaced as yours from then on, but aren't listed among your names.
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
    """Whether you forgot this account as a person, and it isn't known to be yours since."""
    from .forget import suppression_key

    return conn.execute("""SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s)
                             AND NOT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s AND person_id = %s)""",
                        (suppression_key("telegram", f"user{user_id}"), f"user{user_id}", db.me_person_id(conn))).fetchone()[0]


def full_name(first, last) -> str:
    return " ".join(str(x).strip() for x in (first, last) if x and str(x).strip())


def keep(conn, user_id, name: str | None, usernames=(), sure: bool = False) -> bool:
    """Keep what the Telegram account user_id, which is yours, is called. Whether any of it wasn't kept before. sure: you gave
    its id yourself, so it is yours also when you forgot it as a person."""
    if not str(user_id or "").isdecimal() or not sure and _forgotten(conn, user_id):
        return False
    found = {("name", (name or "").strip())} | {("username", str(u or "").strip().lstrip("@")) for u in usernames}
    rows = [(int(user_id), kind, value) for kind, value in sorted(found) if _is_name(value)]
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO own_names (user_id, kind, value) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", rows)
        return bool(rows) and cur.rowcount > 0


def keep_from_export(conn, info, sure: bool = False) -> bool:
    """keep, for the account information (personal_information) of a Telegram Desktop export."""
    return isinstance(info, dict) and keep(
        conn, info.get("user_id"), full_name(info.get("first_name"), info.get("last_name")), [info.get("username")], sure)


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


_THEIRS = """FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = 'user' || o.user_id
             AND h.person_id IS DISTINCT FROM %(me)s"""


def of_others(conn) -> list[tuple[int, str, str]]:
    """(person, "name" or "username", value) of each kept name whose account is someone else's here."""
    return [r for r in conn.execute(f"SELECT h.person_id, o.kind, o.value FROM own_names o, LATERAL (SELECT h.person_id {_THEIRS}) h "
                                    "ORDER BY o.kept_at, o.kind, o.value", {"me": db.me_person_id(conn)}) if _is_name(r[2])]


def forget_accounts(conn, people: list[int], but_asked: bool = False) -> None:
    """Delete the names of the accounts that are these people's, before they or their handles go. but_asked: leave those that
    tealeaves still asks about, which may be yours."""
    conn.execute("""DELETE FROM own_names o USING handles h WHERE h.person_id = ANY(%s) AND h.platform = 'telegram'
                      AND h.platform_user_id = 'user' || o.user_id AND NOT (%s AND h.yours IS NOT DISTINCT FROM 'ask')""", (people, but_asked))


def asked_about(conn, people: list[int]) -> list[str]:
    """The names of these people's accounts that forget_accounts leaves with but_asked."""
    return [r[0] for r in conn.execute("""SELECT DISTINCT o.value FROM own_names o JOIN handles h ON h.platform = 'telegram'
                                            AND h.platform_user_id = 'user' || o.user_id
                                          WHERE h.person_id = ANY(%s) AND h.yours = 'ask' AND o.kind = 'name' ORDER BY 1""", (people,))]


def of_account(conn, platform_user_id: str) -> str | None:
    """What this account or name of yours is called, or None where only its number is known."""
    if platform_user_id.startswith("name:"):
        return platform_user_id.removeprefix("name:")
    row = conn.execute("""SELECT value FROM own_names WHERE kind = 'name' AND 'user' || user_id = %s
                          ORDER BY kept_at DESC, value LIMIT 1""", (platform_user_id,)).fetchone()
    return row and row[0]


def known(conn, only_yours: bool = False, yours: set[str] = frozenset()) -> tuple[list[str], list[str]]:
    """(your names, your usernames without the @), from everything above. The names of an export's account that nobody has here
    are among them, so that they are replaced too; only_yours leaves them out once tealeaves knows
    you, for a list of what you are called. yours: ids of your accounts that may have no message here (own_accounts.sure_ids)."""
    found = conn.execute(f"""SELECT o.kind, o.value FROM own_names o WHERE NOT EXISTS (SELECT 1 {_THEIRS}) AND (NOT %(only)s OR EXISTS (
                               SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = 'user' || o.user_id)
                               OR 'user' || o.user_id = ANY(%(yours)s)
                               OR NOT EXISTS (SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.person_id = %(me)s))
                             ORDER BY o.kept_at, o.kind, o.value""", {"me": db.me_person_id(conn), "only": only_yours, "yours": list(yours)}).fetchall()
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
