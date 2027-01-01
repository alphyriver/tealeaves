"""Which account's chat is which (#668).

Telegram numbers the messages of one-to-one chats and small groups for each account on its own. So number 7 in your chat with
someone is another message than number 7 in someone else's chat with them, and each account's chat is a chat of its own here,
known by chats.account. Large groups and channels have one numbering for everyone, and stay one chat
(chats.shared_numbers), whose account is one that has it: one of yours as soon as an import of yours does.

A chat of an account that isn't yours is stored, and shown on Chats, but nothing counts or reads it (OTHER) until you say
that the account is yours. It still belongs to the contact, so whatever protects them covers it too. Of a small group that two
accounts of yours are in, one copy counts (SECOND). Both are reasons in chats.skipped_reason, as for any chat that isn't
analysed (eligible.CHAT). Nothing here moves a message to another chat, or deletes one that is nowhere else (drop_twice).
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta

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
    since: int | None = None      # a pull: the number after which it goes on, where that isn't the last one stored


def is_known(conn, me: int | None) -> bool:
    """Whether tealeaves knows an account or a name of yours."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE person_id = %s)", (me,)).fetchone()[0]


Sent = dict[str, datetime | None]  # the messages of an import, by number: when they were sent, None where it doesn't say


def _shifts(conn, chat_id: int, sent: Sent) -> dict[int, int]:
    """{seconds between the stored time and the import's: how many messages}, for the numbers that both have. A service line of
    an HTML export isn't one: it is stored with the time of the message before it."""
    timed = {n: at for n, at in sent.items() if at is not None}
    return dict(conn.execute(
        """SELECT extract(epoch FROM m.sent_at - x.at)::bigint, count(*)
           FROM unnest(%s::text[], %s::timestamptz[]) x(id, at) JOIN messages m ON m.chat_id = %s AND m.platform_message_id = x.id
           WHERE m.media_type IS DISTINCT FROM 'service' OR (SELECT platform_chat_id NOT LIKE 'html-%%' FROM chats WHERE id = m.chat_id)
           GROUP BY 1 ORDER BY 1""", (list(timed), list(timed.values()), chat_id)).fetchall())


# The same message m of an account as x, which has its number: sent at the same moment, or as long ago as another time zone's
# export says it, with the same words
_SAME_MOMENT = f"""(m.sent_at = x.at OR m.body = x.body AND abs(extract(epoch FROM m.sent_at - x.at)) <= {ZONES_S}
                    AND extract(epoch FROM m.sent_at - x.at)::bigint %% {QUARTER_S} = 0)"""


# A chat ch with the same contact that counts, where one of the two can have messages of the other's account
_MIXED = """chats ch ON ch.platform = own.platform AND ch.id <> own.id AND (ch.mixed OR own.mixed)
  AND split_part(own.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1) AND ch.deleted_at IS NULL AND ch.skipped_reason IS NULL"""


def _is_zone(shift: int) -> bool:
    return shift % QUARTER_S == 0 and abs(shift) <= ZONES_S


def compare(conn, chat_id: int, sent: Sent) -> tuple[bool | None, bool, tuple]:
    """Whether a chat holds the messages with these numbers: True when those that both have were sent at the same moments,
    None when they share none. Then whether any was, by the time of some place, and the seconds between the times: an old export
    has local times, so it can be a time zone's. There can be a few: one for summer and one for winter, a third where the clocks
    change on other days, and none for what a pull or a newer export brought into the same chat. More than those take more
    messages in common, as another account's message can be whole quarters of an hour away by chance."""
    found = _shifts(conn, chat_id, sent)
    if not found:
        return None, False, (0,)
    away = [s for s in found if s]
    zone = all(map(_is_zone, found)) and (not away or max(away) - min(away) <= 2 * 3600 or sum(found.values()) >= 4 * len(found))
    return zone, any(map(_is_zone, found)), tuple(found) if zone else (0,)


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


def _in_order(sent: Sent) -> list[End]:
    return sorted((int(n), at) for n, at in sent.items() if at is not None and n.isdecimal())


def _ends(sent: Sent) -> tuple[End, End] | None:
    """The first and the last of these messages by their numbers, which an account gives out in order."""
    numbered = _in_order(sent)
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


def _has_more(conn, chat_id: int, kind: str, sent: Sent, asked: set[str] | None, others: bool, out: set[str] = frozenset()) -> bool:
    """Whether a chat from before has a message that can be of this account and isn't among these. So an import of a part
    doesn't stop the whole chat from counting. asked: the numbers that a pull looked up. It has all that Telegram still has, so
    only what is older than that can be missing, as after you cleared the chat there, or what you wrote and deleted there. out: what the
    import has and doesn't store, as it is from before the day that the history starts. others: another account is yours too, so
    any message can be yours.

    By its number and its time, it fits between two of these, or before the first or after the last. And it isn't known to be
    another account's: because that one's chat is here and has it, in a one-to-one chat by who sent it, or who sent those around
    it where the contact did, and in a group because these have it under another number."""
    mine = _in_order(sent)
    if not mine:
        return False
    numbers, times = [n for n, _ in mine], {at for n, at in mine if str(n) not in out}
    zones = {0, *(s for s in _shifts(conn, chat_id, sent) if _is_zone(s))}
    rows = conn.execute(
        """SELECT m.platform_message_id, m.sent_at,
                  CASE WHEN o.id IS NOT NULL THEN false WHEN ch.kind <> 'direct' THEN NULL WHEN m.is_me THEN true
                       WHEN m.sender_person_id IS NOT NULL AND m.sender_person_id <> ch.counterpart_person_id THEN false END
           FROM messages m JOIN chats ch ON ch.id = m.chat_id
             LEFT JOIN LATERAL (SELECT x.id FROM chats oc JOIN messages x ON x.chat_id = oc.id AND x.platform_message_id = m.platform_message_id
                                  AND x.sent_at = m.sent_at
                                WHERE oc.platform = ch.platform AND split_part(oc.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
                                  AND oc.id <> ch.id AND oc.skipped_reason = %s LIMIT 1) o ON true
           WHERE m.chat_id = %s AND m.platform_message_id ~ '^[0-9]{1,18}$' ORDER BY m.platform_message_id::bigint""", (OTHER, chat_id)).fetchall()
    sure = [is_yours for *_, is_yours in rows]  # where that is sure
    for at, (n, _, _) in enumerate(rows):
        if kind == "direct" and sure[at] is None and n in sent and sent[n] is not None and (rows[at][1] - sent[n]).total_seconds() in zones:
            sure[at] = True
    before, after = (_nearest(sure), _nearest(sure[::-1])[::-1]) if kind == "direct" else (sure, sure)
    for k, (n, at, _) in enumerate(rows):
        if n in sent and (not others or sent[n] is None or (at - sent[n]).total_seconds() in zones) and n not in out or asked is not None and n not in asked:
            continue
        if n in out and sent[n] is not None and (at - sent[n]).total_seconds() in zones:
            return True
        if others:
            if kind == "group" and any(at - timedelta(seconds=s) in times for s in zones):
                continue
            return True
        if sure[k] is False or sure[k] is None and False in (before[k], after[k]) and True not in (before[k], after[k]):
            continue
        i = bisect_left(numbers, int(n))
        if asked is not None and i and sure[k] is not True:
            continue
        for s in zones:
            then = at - timedelta(seconds=s)
            if kind == "group" and then in times:
                break
            if (not i or mine[i - 1][1] <= then) and (i == len(mine) or then <= mine[i][1]):
                return True
    return False


def _nearest(sure: list[bool | None]) -> list[bool | None]:
    """For each, the last one before it that is known."""
    out, last = [], None
    for x in sure:
        out.append(last)
        last = last if x is None else x
    return out


def counted_already(conn, chat_id: int, sent: Sent, bodies: dict[str, str], edited: set[str] = frozenset(),
                    import_id: int | None = None) -> dict[str, int]:
    """{number: the message (messages.id) that counts already} of an import of an account of yours, for those that would count
    twice in this chat. Before, tealeaves stored the chats of several accounts in one, and it doesn't take that apart: they are in
    such a chat with the same contact, or, for a small group, in this one from another account's copy, with another number.
    edited: the numbers of those that were. import_id: what this import stored itself is no copy."""
    timed = {n: at for n, at in sent.items() if at is not None}
    if not timed:
        return {}
    several = conn.execute("SELECT mixed AND kind = 'group' FROM chats WHERE id = %s", (chat_id,)).fetchone()[0]
    there = conn.execute(f"""SELECT m.platform_message_id, m.id, m.sent_at, m.body FROM chats own JOIN {_MIXED}
                               JOIN messages m ON m.chat_id = ch.id AND m.platform_message_id = ANY(%s) WHERE own.id = %s""",
                         (list(timed), chat_id)).fetchall()
    found = _same_number([(n, mid, _seconds(at) - _seconds(timed[n]), body == bodies.get(n), n in edited) for n, mid, at, body in there])
    if several:
        found |= {n: m for n, m in _under_another_number(conn, chat_id, timed, bodies, edited, import_id).items() if n not in found}
    return found


def _seconds(at: datetime) -> int:
    return int(at.timestamp())


def _same_number(pairs) -> dict[str, int]:
    """{number: the message there} of pairs with the same number (number, message there, seconds between the two, whether the words
    are the same, whether one was edited): sent at the same moment, or a time zone away with the same words. One that was edited
    has other words: then as far away as those around it."""
    zones = {s for _, _, s, same, _ in pairs if same and _is_zone(s)}
    return {n: mid for n, mid, s, same, edited in pairs if not s or same and _is_zone(s) or edited and s in zones}


def _under_another_number(conn, chat_id: int, timed: dict[str, datetime], bodies: dict[str, str], edited: set[str],
                          import_id: int | None) -> dict[str, int]:
    """{number: the same message (messages.id)} of a small group, where the chat has it under a number of another account.

    With the same words at the same moment, or an edited one's other words where there are such. Or a time zone away, where that
    holds for three that differ and for half of those from the first to the last, and where the numbers show two accounts: a bot
    that says the same each day at the same time does so in the order of the account's own numbers. What is missed counts twice, which
    a whole export puts right, and what is taken for the same by mistake would be lost."""
    day, own, there = timedelta(seconds=ZONES_S), set(), []
    for row in conn.execute(
            """SELECT id, platform_message_id, sent_at, coalesce(body, ''), edited_at IS NOT NULL FROM messages WHERE chat_id = %s
                 AND media_type IS DISTINCT FROM 'service' AND import_id IS DISTINCT FROM %s AND sent_at BETWEEN %s AND %s ORDER BY sent_at, id""",
            (chat_id, import_id, min(timed.values()) - day, max(timed.values()) + day)):
        there.append((row[0], row[1], _seconds(row[2]), *row[3:]))
    zones = {0, *(at - _seconds(timed[n]) for _, n, at, body, _ in there if n in timed and body == (bodies.get(n) or ""))}
    own = {n for _, n, at, *_ in there if n in timed and _is_zone(at - _seconds(timed[n])) and at - _seconds(timed[n]) in zones}
    by_moment: dict[int, list[tuple]] = {}
    by_words: dict[str, list[tuple]] = {}
    for m in there:
        if m[1] not in own:
            by_moment.setdefault(m[2], []).append(m)
            by_words.setdefault(m[3], []).append(m)
    new = [n for n in timed if n not in own]
    out = {n: m[0] for n in new for m in by_moment.get(_seconds(timed[n]), ())[::-1] if m[3] == (bodies.get(n) or "")}
    if out:
        taken = set(out.values())
        out |= {n: m[0] for n in new if n not in out for m in by_moment.get(_seconds(timed[n]), ()) if (n in edited or m[4]) and m[0] not in taken}
    numbers = sorted(int(n) for n in timed if n.isdecimal())
    moments = sorted(map(_seconds, timed.values()))

    def another(m) -> bool:  # its place by its number isn't the one by its time
        return not m[1].isdecimal() or not bisect_left(moments, m[2]) <= bisect_left(numbers, int(m[1])) <= bisect_right(moments, m[2])
    by_shift: dict[int, dict[str, tuple]] = {}
    for n in new:
        if (body := bodies.get(n)) and n not in out and body in by_words:
            said, then = by_words[body], _seconds(timed[n])
            for k in range(bisect_left(said, then - ZONES_S, key=lambda m: m[2]), len(said)):
                if (shift := said[k][2] - then) > ZONES_S:
                    break
                if shift and _is_zone(shift) and (n not in (found := by_shift.setdefault(shift, {})) or another(said[k])):
                    found[n] = said[k]
    for shift, found in sorted(((s, by_shift.get(s + 3600, {}) | f) for s, f in by_shift.items()), key=lambda x: -len(x[1])):  # summer
        first, last = min(timed[n] for n in found), max(timed[n] for n in found)
        if len({bodies[n] for n in found}) >= 3 and 2 * sum(map(another, found.values())) >= len(found) \
                and 2 * len(found) >= sum(1 for n in bodies if first <= timed.get(n, last) <= last):
            out = {n: m[0] for n, m in found.items()} | out
    return out


def _counts_elsewhere(conn, chat_id: int) -> bool:
    """Whether a message of this chat counts in another one with the same contact: it is left of two accounts' chats in one."""
    return conn.execute(
        f"""SELECT EXISTS (SELECT 1 FROM chats own JOIN {_MIXED} JOIN messages m ON m.chat_id = ch.id
                             JOIN (SELECT chat_id, platform_message_id, sent_at AS at, body FROM messages) x
                               ON x.chat_id = own.id AND x.platform_message_id = m.platform_message_id AND {_SAME_MOMENT}
                           WHERE own.id = %s)""", (chat_id,)).fetchone()[0]


def drop_twice(conn, chat_ids) -> list[int]:
    """Take out of one-to-one chats that begin to count what counts already in another chat with the contact, where one of the two
    is mixed. The newer of two texts stays. Returns the chats whose messages changed: their conversations are made again."""
    changed = set()
    for cid in chat_ids:
        rows = conn.execute(
            f"""SELECT x.platform_message_id, x.id, m.id, m.chat_id, extract(epoch FROM m.sent_at - x.sent_at)::bigint, m.body IS NOT DISTINCT FROM x.body,
                       x.edited_at IS NOT NULL OR m.edited_at IS NOT NULL
               FROM chats own JOIN {_MIXED} JOIN messages x ON x.chat_id = own.id
                 JOIN messages m ON m.chat_id = ch.id AND m.platform_message_id = x.platform_message_id
               WHERE own.id = %s AND own.kind = 'direct'""", (cid,)).fetchall()
        for chat in {r[3] for r in rows}:
            here = [r for r in rows if r[3] == chat]
            same = _same_number([(n, stays, *rest) for n, _, stays, _, *rest in here])
            goes, stays = zip(*pairs) if (pairs := [(r[1], r[2]) for r in here if same.get(r[0]) == r[2]]) else ((), ())
            if not goes:
                continue
            conn.execute("""UPDATE messages m SET body = x.body, edited_at = x.edited_at, word_count = x.word_count
                            FROM unnest(%s::bigint[], %s::bigint[]) p(goes, stays) JOIN messages x ON x.id = p.goes
                            WHERE m.id = p.stays AND x.edited_at > coalesce(m.edited_at, '-infinity')""", (list(goes), list(stays)))
            conn.execute("DELETE FROM message_scores WHERE message_id = ANY(%s) AND message_id IN (SELECT message_id FROM message_rescore)", (list(stays),))
            conn.execute("DELETE FROM embeddings WHERE scope = 'message' AND ref_id = ANY(%s)", (list(goes),))
            conn.execute("DELETE FROM messages WHERE id = ANY(%s)", (list(goes),))
            changed |= {cid, chat}
    return sorted(changed)


def _others_of_yours(conn, platform: str, handle: int | None, me: int | None) -> bool:
    """Whether another account than this one is yours too. Then a chat from before can be that one's."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM handles WHERE platform = %s AND person_id = %s AND id IS DISTINCT FROM %s
                                            AND platform_user_id NOT LIKE 'name:%%')""", (platform, me, handle)).fetchone()[0]


def _covers(conn, sent, chat_id: int) -> bool:
    """Whether these numbers are all that the chat has. Counted, as Postgres looks for the first one with a loop in a loop."""
    return conn.execute(
        """SELECT count(*) = 0 FROM messages m LEFT JOIN unnest(%s::text[]) x(id) ON x.id = m.platform_message_id
           WHERE m.chat_id = %s AND x.id IS NULL""", (list(sent), chat_id)).fetchone()[0]


def _is_all_theirs(conn, sent, chat_id: int, kind: str, shared_numbers: bool | None) -> bool:
    """Whether a chat from before, which has the same messages as someone else's export, is theirs whole. A group that has
    messages the export lacks can be two accounts' copies in one. So can a one-to-one chat, where some are yours, or are the
    contact's and not between two of theirs, or are missing in the middle of what the export has. An export that doesn't say whether
    a group is large (an HTML one) never takes it: a large one is yours as much as theirs."""
    if kind == "direct":
        rows = conn.execute(
            """SELECT m.platform_message_id, m.is_me, m.sender_person_id IS NOT DISTINCT FROM ch.counterpart_person_id FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE ch.id = %s AND m.platform_message_id ~ '^[0-9]{1,18}$' ORDER BY m.platform_message_id::bigint""", (chat_id,)).fetchall()
        numbers = [int(n) for n in sent if n.isdecimal()] or [0]
        if any(by_contact and n not in sent and min(numbers) < int(n) < max(numbers) for n, _, by_contact in rows):
            return False
        theirs = [n in sent or by_contact is False or None for n, _, by_contact in rows]
        both = zip(theirs, _nearest(theirs), _nearest(theirs[::-1])[::-1])
        if not any(r[1] for r in rows) and all(sure or before and after for sure, before, after in both):
            return True
    return (kind != "group" or shared_numbers is False) and _covers(conn, sent, chat_id)


def _is_yours_by_another_name(conn, sent: Sent, chat_id: int, kind: str) -> bool:
    """Whether an export under a name that isn't known as yours is of your account all the same, as after you changed your name:
    it has a message of yours from this chat, or, for a group, none of the chat's under another number."""
    timed = {n: at for n, at in sent.items() if at is not None}
    if kind == "group":
        return bool(timed) and not _shares_moments(conn, chat_id, timed)
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM unnest(%s::text[], %s::timestamptz[]) x(id, at)
                            JOIN messages m ON m.chat_id = %s AND m.is_me AND m.platform_message_id = x.id AND m.sent_at = x.at)""",
        (list(timed), list(timed.values()), chat_id)).fetchone()[0]


def _shares_moments(conn, chat_id: int, sent: Sent) -> bool:
    """Whether a small group has messages of these under another number, so that it is another account's copy, at least in part."""
    timed = {n: at for n, at in sent.items() if at is not None}
    if not timed:
        return False
    numbers: dict[datetime, set[str]] = {}
    for n, at in timed.items():
        numbers.setdefault(at, set()).add(n)
    return any(n not in timed and at in numbers for n, at in conn.execute(
        """SELECT platform_message_id, sent_at FROM messages WHERE chat_id = %s AND media_type IS DISTINCT FROM 'service'
             AND sent_at BETWEEN %s AND %s""", (chat_id, min(numbers), max(numbers))))


def known_to(conn, chat_id: int, sent: Sent) -> int:
    """Where a pull goes on in a chat that can have another account's messages too: at the last one that Telegram has as well, of
    those it looked up (sent). What comes after can be the other account's, and yours with a lower number would be missed."""
    return max((int(n) for n, at in conn.execute(
        "SELECT platform_message_id, sent_at FROM messages WHERE chat_id = %s AND platform_message_id = ANY(%s)", (chat_id, list(sent)))
        if sent[n] is not None and _is_zone(int((at - sent[n]).total_seconds()))), default=0)


def read_to(conn, chat_id: int, number: int | None) -> None:
    """Note how far a pull has read a mixed chat, or with None that the next one looks again."""
    conn.execute("UPDATE chats SET pulled_to = %s WHERE id = %s AND mixed", (number, chat_id))


def read_again(conn, chat_id: int) -> None:
    """Before a mixed chat is deleted: the next pull reads the other chats with this id from the start once, as what they share
    with it is stored only there."""
    conn.execute("""UPDATE chats o SET mixed = true, pulled_to = 0 FROM chats ch WHERE ch.id = %s AND ch.mixed AND NOT ch.shared_numbers
                      AND o.platform = ch.platform AND o.id <> ch.id AND o.deleted_at IS NULL
                      AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)""", (chat_id,))


def _has_any(conn, chat_id: int) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s)", (chat_id,)).fetchone()[0]


def place(conn, platform: str, chat_id: str, kind: str, shared_numbers: bool | None, whose: Whose, me: int | None,
          sent: Sent, apart: bool = False, ends: tuple[End, End] | None = None, asked: set[str] | None = None,
          into: int | None = None, out: set[str] = frozenset()) -> Place:
    """The chat that messages with these numbers and times belong to. chat_id: as Telegram has it. shared_numbers: whether
    this group has one numbering for everyone (None: the export doesn't say). apart: it is none of those whose account
    isn't known, as a pull looked before (importers/telegram_api.py). ends: the first and the last message that this account has
    in it, where sent doesn't say. asked: the numbers that a pull looked up for it. into: the chat that a pull goes on in. out: the
    numbers of what isn't stored (_has_more).
    The caller holds the chat (chats.hold).

    It is the chat of this account, where there is one. Else one whose account isn't known, or known by a name alone, where
    the messages that both have were sent at the same moments. With none in common, only yours goes on in a chat from before,
    unless its messages can't be of the same account (_meets) or it can be another account of yours, and an export that doesn't
    say whose it is goes into the chat there is. Yours goes on too in a chat from before that has messages of two accounts, as
    long as some of yours may be only there. Anything else is a chat of its own. Without a message to compare, nothing is noted
    of a chat that has some."""
    if kind != "saved":  # someone's Saved Messages have their own id, as your chat with them does. Before, that could go into their
        # row, which has someone on the other side since. A row without a message only says that they were skipped
        conn.execute("""UPDATE chats SET kind = %s WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND counterpart_person_id IS NOT NULL""", (kind, platform, chat_id))
        conn.execute("""DELETE FROM chats ch WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND skipped_reason = 'saved_messages' AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id)""", (platform, chat_id))
    rows = conn.execute(
        """SELECT ch.id, ch.platform_chat_id, ch.account, h.person_id = %(me)s, ch.skipped_reason IS NOT DISTINCT FROM %(other)s,
                  h.platform_user_id LIKE 'name:%%', ch.excluded
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
             AND (ch.kind = 'saved') = %(saved)s
           ORDER BY ch.platform_chat_id <> %(c)s, ch.id""", {"saved": kind == "saved", "me": me, "other": OTHER, "p": platform, "c": chat_id}).fetchall()
    if shared_numbers and kind not in ("direct", "bot", "saved"):
        if (same := next((r for r in rows if r[1] == chat_id), None)) is None:
            return Place(None, chat_id, OTHER if whose.other else None)
        conn.execute("UPDATE chats SET shared_numbers = true WHERE id = %s AND NOT shared_numbers", (same[0],))
        is_theirs = whose.yours and not same[3]
        pid, reason, changed = note(conn, same[0], whose.handle if is_theirs else None, me)
        return Place(same[0], pid, reason, is_theirs and whose.handle is None, changed=changed)
    if into is not None and any(r[0] == into for r in rows):
        return Place(into, *note(conn, into, None, me)[:2])
    ends = ends or _ends(sent)
    same = next((r for r in rows if whose.handle is not None and r[2] == whose.handle), None)
    unsure, mixed, conflict, whole, agreed = False, False, [], [], same is not None
    if same and whose.yours and not whose.by_name and compare(conn, same[0], sent)[0] is False:
        # It was taken for this account's whole, by the messages that an import before this one had
        conn.execute("UPDATE chats SET account = NULL WHERE id = %s", (same[0],))
        rows, same = [(*r[:2], None, None, *r[4:]) if r is same else r for r in rows], None
    if same is None:
        open_to = [r for r in rows if r[2] is None or r[5] or not whose.known] if not apart else []
        for r in open_to:
            if whose.yours and r[4] and r[2] is None and _counts_elsewhere(conn, r[0]):
                continue
            agree, some, _ = compare(conn, r[0], sent)
            renamed = agree and whose.other and not r[4] and (r[2] is not None or kind == "direct") and _is_yours_by_another_name(conn, sent, r[0], kind)
            if agree and (not whose.other or r[4] or renamed or r[2] is None and _is_all_theirs(conn, sent, r[0], kind, shared_numbers)):
                same, mixed, agreed = r, renamed, True
                break
            if agree is False or whose.yours and ends and _meets(conn, r[0], ends):
                conflict.append((r, some))
        if same is None:
            clash = {r[0] for r, _ in conflict}
            left = [r for r in open_to if r[0] not in clash and not r[4] and ("@" not in r[1] or kind == "saved")]
            before = [(r, some) for r, some in conflict if r[2] is None and not r[4] and ("@" not in r[1] or kind == "saved")]
            if whose.yours:
                others = _others_of_yours(conn, platform, whose.handle, me)
                can_be_theirs = others and not whose.by_name and (kind != "group" or signed_in(conn) != whose.handle)
                same = next((r for r in left if r[2] is None or whose.by_name and r[3]), None)
                if same and not same[6] and can_be_theirs and _has_any(conn, same[0]):
                    same = None
                # What you kept out before stays out, and what only the chat from before has goes on to count
                same = same or next((r for r, some in before if r[6] or some and _has_more(conn, r[0], kind, sent, asked, others, out)), None)
                mixed = same is not None and same[0] in clash
                if same is None and kind == "group" and (others and not whose.by_name or out):
                    # One copy counts, and nothing says which account's the one from before is. It gives way to one that has all
                    # of it, and gets what it doesn't have yet from any other (counted_already)
                    for r in [*(r for r in left if r[2] is None), *(r for r, _ in before)]:
                        if not others and not _shares_moments(conn, r[0], {n: sent[n] for n in out}):
                            continue
                        if asked is None and _in_order(sent) and not _has_more(conn, r[0], kind, sent, None, True, out):
                            whole.append(r)
                        else:
                            same, mixed = r, True
            elif not whose.known:
                same = next(iter(left), None)
                unsure = same is not None and bool(sent) and _has_any(conn, same[0])
    if same:
        cid, _, account, yours = same[:4]
        # Yours also takes one that was known by someone else's name, as a large group is one for both
        is_theirs = not mixed and whose.known and (ends is not None or account is not None or not _has_any(conn, cid)) and (
            account is None and (whose.yours or _is_all_theirs(conn, sent, cid, kind, shared_numbers))
            or whose.yours and account is not None and not yours)
        if mixed or not agreed and _has_any(conn, cid):
            conn.execute("UPDATE chats SET mixed = true, pulled_to = NULL WHERE id = %s AND NOT mixed", (cid,))
        elif is_theirs and _covers(conn, sent, cid):  # its messages are all here, at the same moments
            conn.execute("UPDATE chats SET mixed = false WHERE id = %s AND mixed", (cid,))
        pid, reason, changed = note(conn, cid, whose.handle if is_theirs else None, me)
        return Place(cid, pid, reason, is_theirs and whose.handle is None, unsure, changed)
    changed = []
    if whose.yours:
        # Your own copy is here whole from now on, so one that shares messages with it, or another copy of the same
        # small group, would count them twice. But one that can be another account's of yours counts, and this one doesn't
        gives_way = kind == "group" and (signed_in(conn) == whose.handle or not _others_of_yours(conn, platform, whose.handle, me))
        for r, some in sorted({r[0]: (r, some) for r, some in [*conflict, *((r, True) for r in whole)]}.values(), key=lambda x: x[0][0]):
            if r[2] is None and (some or gives_way):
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
    platform, pid, kind, was, out, has, shared, yours, said = conn.execute(
        """SELECT ch.platform, ch.platform_chat_id, ch.kind, ch.skipped_reason, ch.excluded, ch.account IS NOT NULL,
                  ch.shared_numbers, h.person_id = %s, h.yours IN ('ask', 'no')
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.id = %s""", (me, chat_id)).fetchone()
    if apart or ("@" in pid or shared and was == OTHER if not has else not yours and (said or is_known(conn, me))):
        now = OTHER
        if "@" not in pid and not shared:  # it leaves the plain id to yours
            pid = _apart_id(conn, platform, pid)
            conn.execute("UPDATE chats SET platform_chat_id = %s WHERE id = %s", (pid, chat_id))
    else:
        now = SECOND if has and kind == "group" and not shared and (was or again) and _counted(conn, platform, telegram_id(pid), me, chat_id, again) else None
    if out or was == now or was not in (None, *APART):  # any other reason stands: the import looks at it again
        return pid, now, []
    conn.execute("UPDATE chats SET skipped_reason = %s WHERE id = %s", (now, chat_id))
    changed = [chat_id] if None in (was, now) else []
    if was is None and kind == "group" and not apart:  # another copy may count in its place. Where apart, the new one does
        changed += settle(conn, me, copies(conn, platform, pid))
    return pid, now, changed


def _counted(conn, platform: str, chat_id: str, me: int | None, but: int = 0, now: bool = False) -> bool:
    """Whether another account of yours has a copy of this small group here that counts, or that you keep out or deleted: an
    import doesn't bring the group back with the other copy. A copy from before, whose account isn't known, is one too.
    now: only one that counts, as you let this one in yourself."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.platform = %s AND ch.kind = 'group'
             AND split_part(ch.platform_chat_id, '@', 1) = %s AND ch.id <> %s
             AND (h.person_id = %s OR ch.account IS NULL AND ch.platform_chat_id NOT LIKE '%%@%%')
             AND (ch.skipped_reason IS NULL OR ch.skipped_reason IN ('excluded', 'deleted') AND NOT %s))""",
        (platform, chat_id, but, me, now)).fetchone()[0]


# Whether another copy of the small group ch counts. Then what you keep out or deleted is that copy, not the group.
_ANOTHER_COUNTS = """EXISTS (SELECT 1 FROM chats o LEFT JOIN handles oh ON oh.id = o.account WHERE o.platform = ch.platform AND o.kind = 'group'
  AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
  AND (oh.person_id = h.person_id OR o.account IS NULL AND o.platform_chat_id NOT LIKE '%%@%%')
  AND o.id <> ch.id AND o.skipped_reason IS NULL)"""


def keep_apart(conn, chat_id: int, me: int | None) -> None:
    """Before a chat is deleted with a stub that keeps it out: the stub of a large group that only someone else's account has
    leaves the group's id to yours, also where you had kept it out before."""
    row = conn.execute("""SELECT ch.platform, ch.platform_chat_id FROM chats ch LEFT JOIN handles h ON h.id = ch.account
                          WHERE ch.id = %s AND ch.shared_numbers AND ch.platform_chat_id NOT LIKE '%%@%%'
                            AND (ch.skipped_reason = %s OR h.person_id IS DISTINCT FROM %s AND ch.account IS NOT NULL)""",
                       (chat_id, OTHER, me)).fetchone() if is_known(conn, me) else None
    if row:
        conn.execute("UPDATE chats SET platform_chat_id = %s WHERE id = %s", (_apart_id(conn, *row), chat_id))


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
    counts = settle(conn, me, [r[0] for r in conn.execute("SELECT id FROM chats WHERE account = ANY(%s) AND skipped_reason = %s",
                                                          (list(handles), OTHER))])
    return sorted({*counts, *drop_twice(conn, counts)})


def drop_stub(conn, chat_id: int) -> bool:
    """Take away the stub of a deleted chat whose account isn't here any more, or of someone else's large group, when you allow
    the chat again. Nothing would find it: the next import that has the chat makes a new one. False for any other chat."""
    return conn.execute("""DELETE FROM chats WHERE id = %s AND skipped_reason = 'deleted' AND (account IS NULL OR shared_numbers)
                             AND platform_chat_id LIKE '%%@%%' RETURNING id""", (chat_id,)).fetchone() is not None


def left_out(conn, account: int | None) -> tuple[set[str], set[str]]:
    """The Telegram ids of the chats that you deleted, and of those you keep out, as they are for this account of yours."""
    rows = conn.execute(
        f"""SELECT split_part(ch.platform_chat_id, '@', 1), ch.deleted_at IS NOT NULL FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = 'telegram' AND (ch.deleted_at IS NOT NULL OR ch.excluded)
             AND (ch.account = %s OR (ch.account IS NULL OR ch.shared_numbers) AND ch.platform_chat_id NOT LIKE '%%@%%'
                  OR ch.kind = 'group' AND h.person_id = (SELECT person_id FROM handles WHERE id = %s) AND NOT {_ANOTHER_COUNTS})""", (account, account)).fetchall()
    return {pid for pid, gone in rows if gone}, {pid for pid, gone in rows if not gone}


def every_copy(conn, chat_ids) -> list[int]:
    """These chats and the other copies of the groups among them, which can begin or stop to count with them."""
    return [r[0] for r in conn.execute(
        """SELECT id FROM chats WHERE id = ANY(%s) UNION
           SELECT o.id FROM chats ch JOIN chats o ON o.platform = ch.platform AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
           WHERE ch.id = ANY(%s) AND ch.kind = 'group'""", (list(chat_ids), list(chat_ids)))]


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
