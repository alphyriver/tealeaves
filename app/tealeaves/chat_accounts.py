"""Which account's chat is which (#668).

Telegram numbers the messages of one-to-one chats and small groups for each account on its own. So number 7 in your chat with
someone is another message than number 7 in someone else's chat with them, and each account's chat is a chat of its own here,
known by chats.account. Large groups and channels have one numbering for everyone, and stay one chat.

A chat of an account that isn't yours is stored, and shown on Chats, but nothing counts or reads it (OTHER) until you say
that the account is yours. It still belongs to the contact, so whatever protects them covers it too. Of a small group that two
accounts of yours are in, one copy counts (SECOND). Both are reasons in chats.skipped_reason, as for any chat that isn't
analysed (eligible.CHAT), and nothing here deletes a message or moves one to another chat.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

OTHER, SECOND = APART = ("other_account", "second_copy")

QUARTER_S, ZONES_S = 15 * 60, 26 * 3600  # what a time zone is a multiple of, and how far two can be apart


def telegram_id(platform_chat_id: str) -> str:
    """The id that Telegram has for a chat, from the one stored here."""
    return platform_chat_id.partition("@")[0]


@dataclass
class Whose:
    """The account an export or a pull is from."""
    handle: int | None = None     # handles.id; None: nothing says whose it is, or nothing of them is stored yet
    known: bool = False           # whether it is known whose it is
    yours: bool = False
    by_name: bool = False         # an HTML export's: a name, which can change
    other: bool = False           # it isn't yours, as far as tealeaves knows


@dataclass
class Place:
    """The chat an import writes to."""
    chat_id: int | None = None    # None: a new one
    platform_chat_id: str = ""
    reason: str | None = None     # OTHER or SECOND
    is_theirs: bool = False       # it is this account's, which can't be noted before there is a handle (note)
    unsure: bool = False          # nothing says whose export it is, and no message says whether it is this chat


def is_known(conn, me: int | None) -> bool:
    """Whether tealeaves knows an account or a name of yours."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE person_id = %s)", (me,)).fetchone()[0]


def compare(conn, chat_id: int, sent: dict[str, datetime]) -> tuple[bool | None, bool, tuple]:
    """Whether a chat holds the messages with these numbers: True when those that both have were sent at the same moments,
    None when they share none. Then whether any was, and the seconds between the times: an old export has local times, so
    it can be a time zone's, and in one with summer time there are two, an hour apart."""
    found = conn.execute(
        """SELECT extract(epoch FROM m.sent_at - x.at)::bigint, count(*)
           FROM unnest(%s::text[], %s::timestamptz[]) x(id, at) JOIN messages m ON m.chat_id = %s AND m.platform_message_id = x.id
           GROUP BY 1 ORDER BY 1""", (list(sent), list(sent.values()), chat_id)).fetchall()
    shifts = tuple(r[0] for r in found)
    if not shifts:
        return None, False, (0,)
    zone = (len(shifts) == 1 or len(shifts) == 2 and shifts[1] - shifts[0] == 3600) and all(
        s % QUARTER_S == 0 and abs(s) <= ZONES_S for s in shifts)
    return zone, zone or 0 in shifts, shifts if zone else (0,)


def _apart_id(conn, platform: str, base: str) -> str:
    """An id for one more chat with this Telegram id. The caller holds the chat (chats.hold)."""
    return base + "@" + str(conn.execute(
        """SELECT coalesce(max(nullif(split_part(platform_chat_id, '@', 2), '')::int), 1) + 1 FROM chats
           WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s""", (platform, base)).fetchone()[0])


def free_id(conn, platform: str, chat_id: str) -> str:
    """What a new chat with this Telegram id has as its id here. The caller holds the chat (chats.hold)."""
    taken = conn.execute("SELECT EXISTS (SELECT 1 FROM chats WHERE platform = %s AND platform_chat_id = %s)",
                         (platform, chat_id)).fetchone()[0]
    return _apart_id(conn, platform, chat_id) if taken else chat_id


def copies(conn, platform: str, platform_chat_id: str) -> list[int]:
    """The other copies of a small group that don't count, as one of another account of yours did."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND skipped_reason = %s ORDER BY id",
        (platform, telegram_id(platform_chat_id), SECOND))]


def set_apart(conn, chat_id: int) -> None:
    """Note that a chat is of an account that isn't yours. It leaves the plain id to yours."""
    platform, pid = conn.execute("SELECT platform, platform_chat_id FROM chats WHERE id = %s", (chat_id,)).fetchone()
    conn.execute("""UPDATE chats SET platform_chat_id = %s, skipped_reason = CASE WHEN excluded THEN skipped_reason ELSE %s END
                    WHERE id = %s""", (pid if "@" in pid else _apart_id(conn, platform, pid), OTHER, chat_id))


def place(conn, platform: str, chat_id: str, kind: str, shared_numbers: bool | None, whose: Whose, me: int | None,
          sent: dict[str, datetime], apart: bool = False) -> Place:
    """The chat that messages with these numbers and times belong to. chat_id: as Telegram has it. shared_numbers: whether
    this group has one numbering for everyone (None: the export doesn't say). apart: it is none of those whose account
    isn't known, as a pull looked before (importers/telegram_api.py). The caller holds the chat (chats.hold).

    It is the chat of this account, where there is one. Else one whose account isn't known, or known by a name alone, where
    the messages that both have were sent at the same moments. With none in common, only yours goes on in a chat from before,
    and an export of nobody knows whom goes into the chat there is. Anything else is a chat of its own."""
    if shared_numbers and kind not in ("direct", "bot", "saved"):
        return Place(platform_chat_id=chat_id)
    rows = conn.execute(
        """SELECT ch.id, ch.platform_chat_id, ch.account, h.person_id = %(me)s, ch.skipped_reason = %(other)s, h.platform_user_id LIKE 'name:%%'
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
           ORDER BY ch.platform_chat_id <> %(c)s, ch.id""", {"me": me, "other": OTHER, "p": platform, "c": chat_id}).fetchall()
    same = next((r for r in rows if whose.handle is not None and r[2] == whose.handle), None)
    unsure, conflict = False, []
    if same is None:
        open_to = [r for r in rows if r[2] is None or r[5] or not whose.known] if not apart else []
        for r in open_to:
            agree, some, _ = compare(conn, r[0], sent)
            if agree:
                same = r
                break
            if agree is False:
                conflict.append((r, some))
        if same is None:
            clash = {r[0] for r, _ in conflict}
            left = [r for r in open_to if r[0] not in clash and not r[4] and "@" not in r[1]]
            if whose.yours:
                same = next((r for r in left if r[2] is None or whose.by_name and r[3]), None)
            elif not whose.known:
                same = next(iter(left), None)
                unsure = same is not None and bool(sent) and conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s)", (same[0],)).fetchone()[0]
    if same:
        cid, _, account = same[:3]
        is_theirs = account is None and whose.known and (whose.yours or kind != "direct" or not conn.execute(
                "SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s AND is_me)", (cid,)).fetchone()[0])  # with some of yours, two accounts were mixed in it: it stays as it is
        now = note(conn, cid, whose.handle if is_theirs else None, me)
        return Place(cid, *now, is_theirs and whose.handle is None, unsure)
    if whose.yours:
        # Your own copy is here whole from now on, so one that shares messages with it, or another copy of the same
        # small group, would count them twice
        for r, some in sorted(conflict, key=lambda x: x[0][0]):
            if r[2] is None and (some or kind == "group"):
                set_apart(conn, r[0])
    reason = OTHER if whose.other or (not whose.known and conflict) else SECOND if whose.yours and kind == "group" and _counted(
        conn, platform, chat_id, me) else None
    return Place(None, _apart_id(conn, platform, chat_id) if reason == OTHER else free_id(conn, platform, chat_id), reason)


def note(conn, chat_id: int, handle: int | None, me: int | None) -> tuple[str, str | None]:
    """Note whose chat it is, where handle says it. Its id here now, and why it doesn't count (APART)."""
    if handle is not None:
        conn.execute("UPDATE chats SET account = %s WHERE id = %s", (handle, chat_id))
    settle(conn, me, [chat_id])
    pid, reason = conn.execute("SELECT platform_chat_id, skipped_reason FROM chats WHERE id = %s", (chat_id,)).fetchone()
    return pid, reason if reason in APART else None


def _counted(conn, platform: str, chat_id: str, me: int | None, but: int = 0) -> bool:
    """Whether another account of yours has a copy of this small group here, also one you keep out or deleted."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.platform = %s AND ch.kind = 'group'
             AND split_part(ch.platform_chat_id, '@', 1) = %s AND h.person_id = %s AND ch.id <> %s
             AND ch.skipped_reason IS DISTINCT FROM %s)""", (platform, chat_id, me, but, SECOND)).fetchone()[0]


def settle(conn, me: int | None, chat_ids, let_in: bool = False) -> list[int]:
    """Work out again which of these chats count, by whose they are now. Returns those that do since. let_in: they were
    just let in again, so a small group may have another copy that counts."""
    counts = []
    for cid in sorted(chat_ids):
        row = conn.execute(
            """SELECT ch.platform, ch.platform_chat_id, ch.kind, ch.skipped_reason, ch.account IS NOT NULL,
                      h.person_id = %(me)s, ch.counterpart_person_id IS NOT DISTINCT FROM %(me)s, h.yours IN ('ask', 'no')
               FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.id = %(c)s AND ch.deleted_at IS NULL
                 AND NOT ch.excluded AND (ch.skipped_reason IS NULL OR ch.skipped_reason = ANY(%(apart)s))""",
            {"me": me, "c": cid, "apart": list(APART)}).fetchone()
        if row is None:
            continue
        platform, pid, kind, was, has, yours, with_you, said = row
        if "@" in pid if not has else not yours and not with_you and (said or is_known(conn, me)):
            if was != OTHER or "@" not in pid:
                set_apart(conn, cid)
            continue
        now = SECOND if has and kind == "group" and (was or let_in) and _counted(conn, platform, telegram_id(pid), me, cid) else None
        if now != was:
            conn.execute("UPDATE chats SET skipped_reason = %s WHERE id = %s", (now, cid))
            if now is None:
                counts.append(cid)
    return counts


def now_yours(conn, me: int, handles) -> list[int]:
    """After you said that an account is yours, or signed in with it: its chats count. Returns them."""
    return settle(conn, me, [r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE account = ANY(%s) AND skipped_reason = %s", (list(handles), OTHER))])


def drop_stub(conn, chat_id: int) -> bool:
    """Take away the stub of a deleted chat whose account isn't here any more, when you allow the chat again. Nothing would
    find it: the next import that has the chat makes a new one. False for any other chat."""
    return conn.execute("""DELETE FROM chats WHERE id = %s AND skipped_reason = 'deleted' AND account IS NULL
                             AND platform_chat_id LIKE '%%@%%' RETURNING id""", (chat_id,)).fetchone() is not None


def left_out(conn, account: int | None) -> tuple[set[str], set[str]]:
    """The Telegram ids of the chats that you deleted, and of those you keep out, as they are for this account of yours."""
    rows = conn.execute(
        """SELECT split_part(ch.platform_chat_id, '@', 1), ch.deleted_at IS NOT NULL FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = 'telegram' AND (ch.deleted_at IS NOT NULL OR ch.excluded)
             AND (ch.account = %s OR ch.account IS NULL AND ch.platform_chat_id NOT LIKE '%%@%%'
                  OR ch.kind = 'group' AND h.person_id = (SELECT person_id FROM handles WHERE id = %s))""", (account, account)).fetchall()
    return {pid for pid, gone in rows if gone}, {pid for pid, gone in rows if not gone}


def signed_in(conn) -> int | None:
    """The handle of the account you signed in with."""
    row = conn.execute("""SELECT h.id FROM telegram_account t JOIN handles h ON h.platform = 'telegram'
                            AND h.platform_user_id = 'user' || t.user_id WHERE t.id = 1""").fetchone()
    return row and row[0]


def listed(conn, platform_chat_id: str) -> int | None:
    """The stored chat that Telegram's list means by an id."""
    return conn.execute("SELECT telegram_listed_chat(%s)", (platform_chat_id,)).fetchone()[0]


def blocked(conn, platform: str, chat_ids: list[str], kind: str, shared_numbers: bool | None, whose: Whose, me: int | None) -> str | None:
    """Why a chat you deleted with "Keep it out of future imports" isn't stored again. Its stub holds for the account whose chat
    it was, so that deleting someone else's never stops yours. What says less holds for more: a stub from before for every
    account, and one whose account went with it for every account but yours."""
    for pid, account, yours, why in conn.execute(
            """SELECT ch.platform_chat_id, ch.account, h.person_id = %s, coalesce(ch.skipped_reason, 'deleted')
               FROM chats ch LEFT JOIN handles h ON h.id = ch.account
               WHERE ch.platform = %s AND split_part(ch.platform_chat_id, '@', 1) = ANY(%s) AND ch.deleted_at IS NOT NULL
               ORDER BY ch.id""", (me, platform, chat_ids)):
        plain = "@" not in pid
        if (plain and (account is None or not whose.known or shared_numbers) or account is not None and account == whose.handle
                or not plain and account is None and whose.known and not whose.yours
                or yours and whose.yours and (kind == "group" or whose.by_name)):
            return why
    return None
