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

from dataclasses import dataclass, field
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
    changed: list[int] = field(default_factory=list)  # stored chats that count from now on, or don't any more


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


End = tuple[int, datetime]  # the number of a message and when it was sent
LAST = 2**62  # a number that no message has yet


def _ends(sent: dict[str, datetime]) -> tuple[End, End] | None:
    """The first and the last of these messages by their numbers, which an account gives out in order."""
    numbered = sorted((int(n), at) for n, at in sent.items() if n.isdecimal())
    return (numbered[0], numbered[-1]) if numbered else None


def _meets(conn, chat_id: int, ends: tuple[End, End]) -> bool:
    """Whether a chat has a message that can't be of the account that has these as its first and its last: sent between them,
    or in another order than its number says. Old exports have local times, so an order counts from ZONES_S on."""
    (first, since), (last, till) = ends
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %(c)s AND (sent_at BETWEEN %(since)s AND %(till)s OR
             CASE WHEN platform_message_id ~ '^[0-9]{1,18}$' THEN
               platform_message_id::bigint > %(first)s AND sent_at < %(since)s - %(zones)s * interval '1 second'
               OR platform_message_id::bigint < %(last)s AND sent_at > %(till)s + %(zones)s * interval '1 second' END))""",
        {"c": chat_id, "first": first, "since": min(since, till), "last": last, "till": max(since, till), "zones": ZONES_S}).fetchone()[0]


def _covers(conn, sent, chat_id: int) -> bool:
    """Whether these numbers are all that the chat has. Counted, as Postgres looks for the first one with a loop in a loop."""
    return conn.execute(
        """SELECT count(*) = 0 FROM messages m LEFT JOIN unnest(%s::text[]) x(id) ON x.id = m.platform_message_id
           WHERE m.chat_id = %s AND x.id IS NULL""", (list(sent), chat_id)).fetchone()[0]


def _is_all_theirs(conn, sent, chat_id: int, kind: str, shared_numbers: bool | None) -> bool:
    """Whether a chat from before, which has the same messages as someone else's export, is theirs whole. A group that has
    messages the export lacks can be two accounts' copies in one, a one-to-one chat only where some are yours. An export that
    doesn't say whether a group is large (an HTML one) never takes it: a large one is yours as much as theirs."""
    if kind == "direct" and not conn.execute(
            "SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s AND is_me)", (chat_id,)).fetchone()[0]:
        return True
    return (kind != "group" or shared_numbers is False) and _covers(conn, sent, chat_id)


def _has_any(conn, chat_id: int) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s)", (chat_id,)).fetchone()[0]


def place(conn, platform: str, chat_id: str, kind: str, shared_numbers: bool | None, whose: Whose, me: int | None,
          sent: dict[str, datetime], apart: bool = False, ends: tuple[End, End] | None = None) -> Place:
    """The chat that messages with these numbers and times belong to. chat_id: as Telegram has it. shared_numbers: whether
    this group has one numbering for everyone (None: the export doesn't say). apart: it is none of those whose account
    isn't known, as a pull looked before (importers/telegram_api.py). ends: the first and the last message that this account has
    in it, where sent doesn't say. The caller holds the chat (chats.hold).

    It is the chat of this account, where there is one. Else one whose account isn't known, or known by a name alone, where
    the messages that both have were sent at the same moments. With none in common, only yours goes on in a chat from before,
    unless its messages can't be of the same account (_meets), and an export that doesn't say whose it is goes into the chat
    there is. Anything else is a chat of its own. Without a message to compare, nothing is noted of a chat that has some."""
    if kind != "saved":  # someone's Saved Messages have their own id, as your chat with them does. Before, that could go into their
        # row, which has someone on the other side since. A row without a message only says that they were skipped
        conn.execute("""UPDATE chats SET kind = %s WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND counterpart_person_id IS NOT NULL""", (kind, platform, chat_id))
        conn.execute("""DELETE FROM chats ch WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND skipped_reason = 'saved_messages' AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id)""", (platform, chat_id))
    rows = conn.execute(
        """SELECT ch.id, ch.platform_chat_id, ch.account, h.person_id = %(me)s, ch.skipped_reason IS NOT DISTINCT FROM %(other)s,
                  h.platform_user_id LIKE 'name:%%'
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
             AND (ch.kind = 'saved') = %(saved)s
           ORDER BY ch.platform_chat_id <> %(c)s, ch.id""", {"saved": kind == "saved", "me": me, "other": OTHER, "p": platform, "c": chat_id}).fetchall()
    if shared_numbers and kind not in ("direct", "bot", "saved"):
        return Place(next((r[0] for r in rows if r[1] == chat_id), None), chat_id)
    ends = ends or _ends(sent)
    same = next((r for r in rows if whose.handle is not None and r[2] == whose.handle), None)
    unsure, conflict = False, []
    if same is None:
        open_to = [r for r in rows if r[2] is None or r[5] or not whose.known] if not apart else []
        for r in open_to:
            agree, some, _ = compare(conn, r[0], sent)
            if agree:
                same = r
                break
            if agree is False or whose.yours and ends and _meets(conn, r[0], ends):
                conflict.append((r, some))
        if same is None:
            clash = {r[0] for r, _ in conflict}
            left = [r for r in open_to if r[0] not in clash and not r[4] and ("@" not in r[1] or kind == "saved")]
            if whose.yours:
                same = next((r for r in left if r[2] is None or whose.by_name and r[3]), None)
            elif not whose.known:
                same = next(iter(left), None)
                unsure = same is not None and bool(sent) and _has_any(conn, same[0])
    if same:
        cid, _, account, yours = same[:4]
        # Yours also takes one that was known by someone else's name, as a large group is one for both
        is_theirs = whose.known and (ends is not None or account is not None or not _has_any(conn, cid)) and (
            account is None and (whose.yours or _is_all_theirs(conn, sent, cid, kind, shared_numbers))
            or whose.yours and account is not None and not yours)
        pid, reason, changed = note(conn, cid, whose.handle if is_theirs else None, me)
        return Place(cid, pid, reason, is_theirs and whose.handle is None, unsure, changed)
    changed = []
    if whose.yours:
        # Your own copy is here whole from now on, so one that shares messages with it, or another copy of the same
        # small group, would count them twice
        for r, some in sorted(conflict, key=lambda x: x[0][0]):
            if r[2] is None and (some or kind == "group"):
                changed += note(conn, r[0], None, me, apart=True)[2]
    reason = None
    if whose.other or not whose.known and any(not r[4] for r, _ in conflict):  # one that is only not Robin's can be yours
        reason = OTHER
    elif whose.yours and kind == "group" and _counted(conn, platform, chat_id, me):
        reason = SECOND
    return Place(None, _apart_id(conn, platform, chat_id) if reason == OTHER else free_id(conn, platform, chat_id), reason,
                 changed=changed)


def note(conn, chat_id: int, handle: int | None, me: int | None, again: bool = False,
         apart: bool = False) -> tuple[str, str | None, list[int]]:
    """Note whose chat it is, where handle says it, or that it is of an account that isn't yours (apart), and work out whether
    it counts. Its id here now, why it doesn't count (APART), and [chat_id] when that changed. again: it was just let in,
    so a small group may have another copy that counts."""
    if handle is not None:
        conn.execute("UPDATE chats SET account = %s WHERE id = %s", (handle, chat_id))
    platform, pid, kind, was, out, has, yours, said = conn.execute(
        """SELECT ch.platform, ch.platform_chat_id, ch.kind, ch.skipped_reason, ch.excluded, ch.account IS NOT NULL,
                  h.person_id = %s, h.yours IN ('ask', 'no')
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.id = %s""", (me, chat_id)).fetchone()
    if apart or ("@" in pid if not has else not yours and (said or is_known(conn, me))):
        now = OTHER
        if "@" not in pid:  # it leaves the plain id to yours
            pid = _apart_id(conn, platform, pid)
            conn.execute("UPDATE chats SET platform_chat_id = %s WHERE id = %s", (pid, chat_id))
    else:
        now = SECOND if has and kind == "group" and (was or again) and _counted(conn, platform, telegram_id(pid), me, chat_id, again) else None
    if out or was == now or was not in (None, *APART):  # any other reason stands: the import looks at it again
        return pid, now, []
    conn.execute("UPDATE chats SET skipped_reason = %s WHERE id = %s", (now, chat_id))
    return pid, now, [chat_id] if None in (was, now) else []


def _counted(conn, platform: str, chat_id: str, me: int | None, but: int = 0, now: bool = False) -> bool:
    """Whether another account of yours has a copy of this small group here that counts, or that you keep out or deleted: an
    import doesn't bring the group back with the other copy. now: only one that counts, as you let this one in yourself."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.platform = %s AND ch.kind = 'group'
             AND split_part(ch.platform_chat_id, '@', 1) = %s AND h.person_id = %s AND ch.id <> %s
             AND (ch.skipped_reason IS NULL OR ch.skipped_reason IN ('excluded', 'deleted') AND NOT %s))""",
        (platform, chat_id, me, but, now)).fetchone()[0]


# Whether another copy of the small group ch counts. Then what you keep out or deleted is that copy, not the group.
_ANOTHER_COUNTS = """EXISTS (SELECT 1 FROM chats o JOIN handles oh ON oh.id = o.account WHERE o.platform = ch.platform AND o.kind = 'group'
  AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1) AND oh.person_id = h.person_id
  AND o.id <> ch.id AND o.skipped_reason IS NULL)"""


def settle(conn, me: int | None, chat_ids, let_in: bool = False) -> list[int]:
    """Work out again which of these chats count, by whose they are now. Returns those that do since."""
    counts = []
    for cid in sorted(chat_ids):
        if conn.execute("SELECT deleted_at IS NULL FROM chats WHERE id = %s", (cid,)).fetchone()[0]:
            _, reason, changed = note(conn, cid, None, me, let_in)
            counts += [] if reason else changed
    return counts


def take_plain_id(conn, chat_ids) -> None:
    """Of these chats, the first of each whose account isn't known gets the plain Telegram id where no chat has it any more, as if
    the one it stood back for had never been there (not_me.py)."""
    for cid in sorted(chat_ids):
        conn.execute("""UPDATE chats ch SET platform_chat_id = split_part(ch.platform_chat_id, '@', 1)
                        WHERE ch.id = %s AND ch.account IS NULL AND ch.deleted_at IS NULL AND ch.platform_chat_id LIKE '%%@%%'
                          AND NOT EXISTS (SELECT 1 FROM chats o WHERE o.platform = ch.platform AND o.platform_chat_id = split_part(ch.platform_chat_id, '@', 1))""", (cid,))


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
        f"""SELECT split_part(ch.platform_chat_id, '@', 1), ch.deleted_at IS NOT NULL FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = 'telegram' AND (ch.deleted_at IS NOT NULL OR ch.excluded)
             AND (ch.account = %s OR ch.account IS NULL AND ch.platform_chat_id NOT LIKE '%%@%%'
                  OR ch.kind = 'group' AND h.person_id = (SELECT person_id FROM handles WHERE id = %s) AND NOT {_ANOTHER_COUNTS})""", (account, account)).fetchall()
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
    account, and one whose account went with it for every account but yours. A small group's holds for all your accounts, unless
    another copy of it counts."""
    for pid, account, yours, why, another in conn.execute(
            f"""SELECT ch.platform_chat_id, ch.account, h.person_id = %s, coalesce(ch.skipped_reason, 'deleted'), {_ANOTHER_COUNTS}
               FROM chats ch LEFT JOIN handles h ON h.id = ch.account
               WHERE ch.platform = %s AND split_part(ch.platform_chat_id, '@', 1) = ANY(%s) AND ch.deleted_at IS NOT NULL
               ORDER BY ch.id""", (me, platform, chat_ids)):
        plain = "@" not in pid
        if (plain and (account is None or not whose.known or shared_numbers) or account is not None and account == whose.handle
                or not plain and account is None and whose.known and not whose.yours
                or yours and whose.yours and (whose.by_name or kind == "group" and not another)):
            return why
    return None
