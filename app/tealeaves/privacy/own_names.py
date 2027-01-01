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
or an export of one chat asks about is kept then in the same way. When you forget someone, what a delete kept of anyone of
that name goes too (forget_names).
"""
from __future__ import annotations

import re
import unicodedata

from .. import db
from . import id_key

_UNKNOWN = re.compile(r"unknown(?:\s+\S+)?", re.IGNORECASE)
_CJK = re.compile(r"[\u3400-\u9fff]")
NO_ID = 0
# The handle that a row of own_names belongs to, while somebody has it here. user_id is an account's id, or minus that id for
# a name kept when its person was deleted with the question whether they are you still open: it is replaced, and is no name of
# yours. NO_ID is such a name that no id is known for, as an HTML export has names only.
# Where such a person had several names in HTML exports, NAMES_ONLY and lower holds them together: no Telegram id is that high.
NAMES_ONLY = -2**52
HANDLE = f"CASE WHEN o.user_id = {NO_ID} OR o.user_id <= {NAMES_ONLY} THEN 'name:' || o.value ELSE 'user' || abs(o.user_id) END"


def _is_name(value: str) -> bool:
    """Whether value says who you are: not a placeholder, and no sign or single letter, which would be found everywhere."""
    return not (db.unnamed(value) or _UNKNOWN.fullmatch(value)) and any(map(str.isalnum, value)) \
        and (len(value) > 1 or _CJK.match(value) is not None)


def _forgotten(conn, user_id) -> bool:
    """Whether you forgot this account as a person, or that can't be told, and it isn't known to be yours since."""
    from .forget import suppression_key

    there, yours = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s),
                  EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s AND person_id = %s)""",
        (suppression_key("telegram", f"user{user_id}"), f"user{user_id}", db.me_person_id(conn))).fetchone()
    return not yours and (there or id_key.trouble(conn) is not None)


def full_name(first, last) -> str:
    return " ".join(str(x).strip() for x in (first, last) if x and str(x).strip())


def keep(conn, user_id, name: str | None, usernames=(), sure: bool = False, wait_s: int | None = None) -> bool:
    """Keep what the Telegram account user_id, which is yours, is called. Whether any of it wasn't kept before. sure: you gave
    its id yourself, so it is yours also when you forgot it as a person. Nobody can be forgotten from here until the
    transaction ends, so a Forget that came first is seen, and a later one finds these names. wait_s: as chats.hold_people has it."""
    from .. import chats  # here: it reads this module

    if not str(user_id or "").isdecimal():
        return False
    chats.hold_people(conn, wait_s=wait_s)
    if not sure and _forgotten(conn, user_id):
        return False
    found = {("name", (name or "").strip())} | {("username", str(u or "").strip().lstrip("@")) for u in usernames}
    return _store(conn, [(int(user_id), kind, value) for kind, value in sorted(found)])


def _store(conn, rows: list[tuple[int, str, str]]) -> bool:
    rows = [r for r in rows if _is_name(r[2])]
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO own_names (user_id, kind, value) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", rows)
        return bool(rows) and cur.rowcount > 0


def _ids_among(platform_user_ids) -> list[int]:
    """The Telegram ids among these handles."""
    return sorted(int(u) for uid in platform_user_ids if (u := uid.removeprefix("user")).isdecimal())


def keep_of_person(conn, platform_user_ids, name: str | None) -> None:
    """Keep the name of someone who is you, known by these handles, so that its parts count too: as a nickname it is matched
    whole. Someone known by HTML exports only has no other name than their handles, which count by themselves (known)."""
    if ids := _ids_among(platform_user_ids):
        _store(conn, [(ids[0], "name", (name or "").strip())])


def keep_from_export(conn, info, sure: bool = False, wait_s: int | None = None) -> bool:
    """keep, for the account information (personal_information) of a Telegram Desktop export."""
    return isinstance(info, dict) and keep(
        conn, info.get("user_id"), full_name(info.get("first_name"), info.get("last_name")), [info.get("username")], sure, wait_s)


def keep_from_known_export(conn, info, wait_s: int | None = None) -> bool:
    """keep_from_export, for an export that was imported before (#588): only when its account is stored as yours, so that
    nobody becomes you by it."""
    return isinstance(info, dict) and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s AND person_id = %s)",
        (f"user{info.get('user_id')}", db.me_person_id(conn))).fetchone()[0] and keep_from_export(conn, info, wait_s=wait_s)


def _connected(conn) -> tuple | None:
    """(user id, name, username) of the connected Telegram account."""
    return conn.execute("SELECT user_id, display_name, username FROM telegram_account WHERE id = 1 AND user_id IS NOT NULL"
                        ).fetchone()


def keep_connected(conn, wait_s: int | None = None) -> None:
    """keep, for the connected Telegram account, before it is disconnected or another one takes its place."""
    if account := _connected(conn):
        keep(conn, account[0], account[1], [account[2]], wait_s=wait_s)


_THEIRS = f"""FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = {HANDLE}
             AND h.person_id IS DISTINCT FROM %(me)s"""


def of_others(conn) -> list[tuple[int, str, str]]:
    """(person, "name" or "username", value) of each kept name whose account is someone else's here."""
    return [r for r in conn.execute(f"SELECT h.person_id, o.kind, o.value FROM own_names o, LATERAL (SELECT h.person_id {_THEIRS}) h "
                                    "ORDER BY o.kept_at, o.kind, o.value", {"me": db.me_person_id(conn)}) if _is_name(r[2])]


def _kept(conn, people: list[int]) -> list[tuple[int, str, str]]:
    """What a delete keeps of those of these people whom tealeaves still asks about, as rows of own_names: the names of the
    handles you haven't said no to, and what they are called here. Not the nicknames you gave them, which are no names of the
    account. All of them under minus each Telegram id they have, or else together, so that they go whichever of their ids or
    names they come back as."""
    rows = []
    for name, uids, refused, first in conn.execute(
            """SELECT p.display_name, array_agg(h.platform_user_id ORDER BY h.id),
                      coalesce(array_agg(h.platform_user_id) FILTER (WHERE h.yours = 'no'), '{}'), min(h.id)
               FROM handles h JOIN persons p ON p.id = h.person_id WHERE h.person_id = ANY(%s) AND h.platform = 'telegram'
               GROUP BY p.id HAVING bool_or(h.yours = 'ask') ORDER BY p.id""", (people,)).fetchall():
        may_be_you = [uid for uid in uids if uid not in refused]
        before = conn.execute(f"SELECT o.user_id, o.kind, o.value FROM own_names o WHERE {HANDLE} = ANY(%s)", (may_be_you,)).fetchall()
        called = {(kind, value) for _id, kind, value in before} | {
            ("name", uid.removeprefix("name:")) for uid in may_be_you if uid.startswith("name:")}
        if not refused:  # with a no, it may be that account's name
            called.add(("name", name))
        together = min((i for i, *_ in before if i <= NAMES_ONLY), default=NAMES_ONLY - first if len(called) > 1 else NO_ID)
        rows += [(under, *what) for under in [-i for i in _ids_among(uids)] or [together] for what in called]
    return sorted({r for r in rows if _is_name(r[2])})


def forget_accounts(conn, people: list[int], but_asked: bool = False) -> None:
    """Delete the names of the accounts that are these people's, before they or their handles go. but_asked: keep the names of
    those that tealeaves still asks about, who may be you."""
    kept = _kept(conn, people) if but_asked else []
    conn.execute(f"""DELETE FROM own_names o USING handles h WHERE h.person_id = ANY(%s) AND h.platform = 'telegram'
                       AND h.platform_user_id = {HANDLE}""", (people,))
    _store(conn, kept)


def _folded(name: str) -> str:
    from .anonymiser import as_stored  # here: it reads this module while it loads

    read = unicodedata.normalize("NFKC", as_stored(name)).replace("\xad", "")  # what doesn't show, as as_stored has it
    return "".join(read.split()).casefold().lstrip("@")


def forget_names(conn, pid: int, names, yours: set[str]) -> None:
    """Delete what a delete kept of everyone who has one of these names, those of pid, who is being forgotten and still has
    their handles: they can have come back in an export of another kind, and nothing says that it is the same one. Not the names
    of someone else who is here. An account's own row (user_id above 0) stays: nothing in it says whether the account is yours.
    yours: ids of your accounts that may have no message here (own_accounts.sure_ids), whose names stay."""
    gone = {_folded(n) for n in names if n}
    rows = conn.execute(f"""SELECT o.user_id, o.kind, o.value FROM own_names o WHERE o.user_id <= 0 AND {HANDLE} <> ALL(%s) AND NOT EXISTS (
                              SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.platform_user_id = {HANDLE} AND h.person_id <> %s)""",
                        (list(yours), pid)).fetchall()
    theirs = {i for i, _kind, value in rows if i != NO_ID and _folded(value) in gone}
    with conn.cursor() as cur:
        cur.executemany("DELETE FROM own_names WHERE (user_id, kind, value) = (%s, %s, %s)",
                        [r for r in rows if r[0] in theirs or _folded(r[2]) in gone])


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
