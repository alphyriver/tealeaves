"""Your own names, which the anonymiser replaces with Self without a setting (#548).

An export's account information and your Telegram account say what you are called. Those names and usernames are kept in
own_names, also the earlier ones, as older messages still have them. What an install stored before that counts too: the
name of the connected account, the sender that an HTML export's one-to-one chats showed to be you, and the one that a
single-chat export was taken to be you by (which goes when that chat is deleted).

They are no contact's names, so forgetting someone leaves them, also someone of the same name, and deleting a chat takes only
the last kind. An account that you forgot as a person is the exception: its name goes and isn't kept again, as nothing of a
forgotten person is, until you say that the account is yours by its id.

The account information of an export is kept before it is known whose it is (own_accounts.py). While that account belongs to
someone else here, its names are theirs and get their stand-in (of_others), so that they are replaced in every text either way,
and go when that person is forgotten or deleted with their last chat. A delete leaves them while the page still asks whether
the account is yours: they are replaced as yours from then on, but aren't listed among your names. The name that an HTML export
or an export of one chat asks about is kept then in the same way. When you forget someone, every account of that name that
nobody has here loses its names (forget_names).
"""
from __future__ import annotations

import re
import unicodedata

from .. import db

_UNKNOWN = re.compile(r"unknown(?:\s+\S+)?", re.IGNORECASE)
_CJK = re.compile(r"[\u3400-\u9fff]")
NO_ID = 0
# The handle that a row of own_names belongs to, while somebody has it here. user_id is an account's id, or minus that id for
# a name kept when its person was deleted with the question whether they are you still open: it is replaced, and is no name of
# yours. NO_ID is such a name that no id is known for, as an HTML export has names only.
HANDLE = f"CASE WHEN o.user_id = {NO_ID} THEN 'name:' || o.value ELSE 'user' || abs(o.user_id) END"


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
    return _store(conn, [(int(user_id), kind, value) for kind, value in sorted(found)])


def _store(conn, rows: list[tuple[int, str, str]]) -> bool:
    rows = [r for r in rows if _is_name(r[2])]
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO own_names (user_id, kind, value) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", rows)
        return bool(rows) and cur.rowcount > 0


def _id_among(platform_user_ids) -> int:
    """The Telegram id that a person known by these is kept under."""
    return min((int(u) for uid in platform_user_ids if (u := uid.removeprefix("user")).isdecimal()), default=NO_ID)


def keep_of_person(conn, platform_user_ids, name: str | None) -> None:
    """Keep the name of someone who is you, known by these handles, so that its parts count too: as a nickname it is matched
    whole. Someone known by HTML exports only has no other name than their handles, which count by themselves (known)."""
    if under := _id_among(platform_user_ids):
        _store(conn, [(under, "name", (name or "").strip())])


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


_THEIRS = f"""FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = {HANDLE}
             AND h.person_id IS DISTINCT FROM %(me)s"""


def of_others(conn) -> list[tuple[int, str, str]]:
    """(person, "name" or "username", value) of each kept name whose account is someone else's here."""
    return [r for r in conn.execute(f"SELECT h.person_id, o.kind, o.value FROM own_names o, LATERAL (SELECT h.person_id {_THEIRS}) h "
                                    "ORDER BY o.kept_at, o.kind, o.value", {"me": db.me_person_id(conn)}) if _is_name(r[2])]


def _kept(conn, people: list[int]) -> list[tuple[int, str, str]]:
    """What a delete keeps of those of these people whom tealeaves still asks about, as rows of own_names: the names of the
    handles you haven't said no to, and what they are called here. Not the nicknames you gave them, which are no names of the
    account. All under minus their Telegram id where one is known, so that they go with it later."""
    rows = []
    for name, uids, refused in conn.execute(
            """SELECT p.display_name, array_agg(h.platform_user_id ORDER BY h.id),
                      coalesce(array_agg(h.platform_user_id) FILTER (WHERE h.yours = 'no'), '{}')
               FROM handles h JOIN persons p ON p.id = h.person_id WHERE h.person_id = ANY(%s) AND h.platform = 'telegram'
               GROUP BY p.id HAVING bool_or(h.yours = 'ask') ORDER BY p.id""", (people,)).fetchall():
        may_be_you = [uid for uid in uids if uid not in refused]
        under = -(_id_among(may_be_you) or _id_among(uids))
        rows += [(-abs(i) or under, kind, value) for i, kind, value in conn.execute(
            f"SELECT o.user_id, o.kind, o.value FROM own_names o WHERE {HANDLE} = ANY(%s)", (may_be_you,))]
        rows += [(under, "name", uid.removeprefix("name:")) for uid in may_be_you if uid.startswith("name:")]
        if not refused:  # with a no, it may be that account's name
            rows.append((under, "name", name))
    return sorted({r for r in rows if _is_name(r[2])})


def forget_accounts(conn, people: list[int], but_asked: bool = False) -> None:
    """Delete the names of the accounts that are these people's, before they or their handles go. but_asked: keep the names of
    those that tealeaves still asks about, who may be you."""
    kept = _kept(conn, people) if but_asked else []
    conn.execute(f"""DELETE FROM own_names o USING handles h WHERE h.person_id = ANY(%s) AND h.platform = 'telegram'
                       AND h.platform_user_id = {HANDLE}""", (people,))
    _store(conn, kept)


def _folded(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).split()).casefold().lstrip("@")


def forget_names(conn, names, yours: set[str]) -> None:
    """Delete the kept names of every account that nobody has here and that has one of these names, a forgotten person's: a
    delete can have kept them before that person came back in an export of another kind, and nothing says that it is the same
    one. yours: ids of your accounts that may have no message here (own_accounts.sure_ids), whose names stay."""
    gone = {_folded(n) for n in names if n}
    rows = conn.execute(f"""SELECT o.user_id, o.kind, o.value FROM own_names o WHERE {HANDLE} <> ALL(%s) AND NOT EXISTS (
                              SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = {HANDLE})""", (list(yours),)).fetchall()
    accounts = {abs(i) for i, _kind, value in rows if i != NO_ID and _folded(value) in gone}
    with conn.cursor() as cur:
        cur.executemany("DELETE FROM own_names WHERE (user_id, kind, value) = (%s, %s, %s)",
                        [r for r in rows if abs(r[0]) in accounts or _folded(r[2]) in gone])


def asked_about(conn, people: list[int]) -> list[str]:
    """The names that forget_accounts keeps with but_asked."""
    return sorted({value for _id, kind, value in _kept(conn, people) if kind == "name"})


def told(conn) -> bool:
    """Whether an export's account information or the account you connected said who you are. Not where its account is someone
    else here, or was deleted before you said whether it is yours."""
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM own_names o WHERE o.user_id > 0 AND NOT EXISTS (SELECT 1 {_THEIRS}))",
                        {"me": db.me_person_id(conn)}).fetchone()[0]


def of_account(conn, platform_user_id: str) -> str | None:
    """What this account or name of yours is called, or None where only its number is known."""
    if platform_user_id.startswith("name:"):
        return platform_user_id.removeprefix("name:")
    row = conn.execute("""SELECT value FROM own_names WHERE kind = 'name' AND 'user' || abs(user_id) = %s
                          ORDER BY kept_at DESC, value LIMIT 1""", (platform_user_id,)).fetchone()
    return row and row[0]


def known(conn, only_yours: bool = False, yours: set[str] = frozenset()) -> tuple[list[str], list[str]]:
    """(your names, your usernames without the @), from everything above. The names of an export's account that nobody has here
    are among them, so that they are replaced too; only_yours leaves them out once tealeaves knows
    you, for a list of what you are called. yours: ids of your accounts that may have no message here (own_accounts.sure_ids)."""
    found = conn.execute(f"""SELECT o.kind, o.value FROM own_names o WHERE NOT EXISTS (SELECT 1 {_THEIRS}) AND (NOT %(only)s OR EXISTS (
                               SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = {HANDLE})
                               OR {HANDLE} = ANY(%(yours)s)
                               OR o.user_id > 0 AND NOT EXISTS (SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.person_id = %(me)s))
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
