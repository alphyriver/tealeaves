"""Which account's chat is which (#668).

Telegram numbers the messages of one-to-one chats and small groups for each account on its own. So number 7 in your chat with
someone is another message than number 7 in someone else's chat with them, and each account's chat is a chat of its own here,
known by chats.account. Large groups and channels have one numbering for everyone, and stay one chat
(chats.shared_numbers), whose account is one that has it: one of yours as soon as an import of yours does.

A chat of an account that isn't yours is stored, and shown on Chats, but nothing counts or reads it (OTHER) until you say
that the account is yours. It still belongs to the contact, so whatever protects them covers it too. Of a small group that two
accounts of yours are in, one copy counts (SECOND). Both are reasons in chats.skipped_reason, as for any chat that isn't
analysed (eligible.CHAT).

Before 0.14.0 every account's messages went into one chat, where a number could be taken. Such a chat is mixed (chats.mixed):
- **An account's own chat gets every message of its imports,** whatever a mixed one has. Where the mixed chat shows nothing but this
  account's, it becomes that account's as it is (place), and a message that turns out to be another's moves out (move_out).
- **A mixed chat counts for as long as anything is left in it.** A message leaves it only when an account's own chat has the same one
  (take_out), and everything that points at it goes along.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

from . import config as cfg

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
    copy: bool = False            # of another account of a small group, nobody knows whose: only what isn't here yet is stored (new_in)
    beside: bool = False          # a chat from before stays beside this one, as they have no number in common
    changed: list[int] = field(default_factory=list)  # stored chats that count from now on, or don't any more
    takes_id: int | None = None   # the chat from before that leaves Telegram's own id to this new one (at_the_end)
    since: int | None = None      # a pull: the number after which it goes on, where that isn't the last one stored


@dataclass
class Later:
    """What an import does at the end of a chat (at_the_end). Both take the index of words, and whoever has that may wait for nobody, as
    for someone whom another import is adding."""
    leave_id: list[int] = field(default_factory=list)  # chats that leave Telegram's own id to yours
    take_out: list[int] = field(default_factory=list)  # chats that count from now on: what a mixed one has of them leaves that


def is_known(conn, me: int | None) -> bool:
    """Whether tealeaves knows an account or a name of yours."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE person_id = %s)", (me,)).fetchone()[0]


class Said(NamedTuple):
    """A message of an import, as far as it tells it from another one with its number."""
    at: datetime | None           # None where the import doesn't say when it was sent
    sender: int | None = None     # the person, where they are known
    body: str | None = None
    edited: datetime | None = None
    service: bool = False         # a line such as "pinned a message"


Sent = dict[str, Said]  # the messages of an import, by number


class Pair(NamedTuple):
    """A message of an import and the stored one with its number."""
    number: str
    shift: int                    # seconds between the stored time and the import's
    words: bool                   # both have the same
    edited: bool                  # one of them was, so the words can differ
    sender: bool                  # both are from the same person, as far as it is known
    body: str
    who: int | None               # who sent the stored one
    service: bool | None          # both are service lines, or None: one of them is, so they are two
    newer: datetime | None = None  # the stored one has other words, from an edit of this moment, which is later than the import's


def _pairs(conn, chat_id: int, sent: Sent) -> list[Pair]:
    """The numbers that both have."""
    timed = {n: m for n, m in sent.items() if m.at is not None}
    out = []
    for n, shift, body, edited, sender, service in conn.execute(
            """SELECT x.id, extract(epoch FROM m.sent_at - x.at)::bigint, coalesce(m.body, ''), m.edited_at, m.sender_person_id,
                      m.media_type IS NOT DISTINCT FROM 'service'
               FROM unnest(%s::text[], %s::timestamptz[]) x(id, at) JOIN messages m ON m.chat_id = %s AND m.platform_message_id = x.id
               ORDER BY 2, 1""", (list(timed), [m.at for m in timed.values()], chat_id)):
        m = timed[n]
        words = body == (m.body or "")
        out.append(Pair(n, shift, words, bool(edited or m.edited), None in (sender, m.sender) or sender == m.sender, body, sender,
                        service if service == m.service else None, edited if not words and edited and (m.edited is None or edited > m.edited) else None))
    return out


def _zones(pairs: list[Pair], writers: int, known=()) -> set[int]:
    """By how many seconds the stored times of one account's messages are off, as an old export has local times: where three that
    differ, with the same number, sender and words, say the same, of both sides where both wrote (writers: how many did), and no
    number says otherwise. And an hour from that, for summer. known: what was found before."""
    said, by = defaultdict(set), defaultdict(set)
    for p in pairs:
        if p.service is False and p.shift and not p.shift % QUARTER_S and abs(p.shift) <= ZONES_S and p.words and p.sender and p.body:
            said[p.shift].add(p.body)
            by[p.shift].add(p.who)

    def near(what, s):
        return set().union(*(what.get(s + h, ()) for h in (-3600, 0, 3600)))
    sure = {s for s in said if len(near(said, s)) >= 3 and len(near(by, s)) >= min(writers, 2)}
    found = {0, *known, *sure, *(s for s in said if {s - 3600, s + 3600} & (sure | set(known) - {0}))}
    return found if all(_is_same(p, found) for p in pairs) else {0, *known}


def _is_same(p: Pair, zones: set[int]) -> bool:
    """Whether both are the same message. Two service lines are taken for one: an export and a pull have other words for it, and an
    HTML export has no time for it."""
    if p.service is not False:
        return bool(p.service)
    return p.shift in zones and (p.sender or p.words if not p.shift else p.sender and (p.words or p.edited))


def compare(conn, chat_id: int, sent: Sent) -> tuple[bool | None, set[int]]:
    """Whether a chat holds the messages with these numbers: True when all that both have are the same, None when they share
    none. And the differences in time that one account's messages can have there (_zones)."""
    pairs = _pairs(conn, chat_id, sent)
    zones = _zones(pairs, *_known_times(conn, chat_id))
    agree = all(_is_same(p, zones) for p in pairs)
    return None if agree and all(p.service for p in pairs) else agree, zones


def _known_times(conn, chat_id: int) -> tuple[int, list[int]]:
    """How many people wrote in a chat, and the zones found in it before (chats.zones)."""
    return conn.execute("""SELECT (SELECT count(DISTINCT coalesce(sender_person_id, 0)) FROM messages WHERE chat_id = ch.id
                                     AND media_type IS DISTINCT FROM 'service'), zones FROM chats ch WHERE id = %s""", (chat_id,)).fetchone()


def same_times(conn, chat_id: int, sent: Sent) -> list[int]:
    """How far apart the stored time and the import's can be for an edit to count, as a number can be another message's. In a chat
    that has one numbering it can't, so there any time zone will do."""
    pairs = _pairs(conn, chat_id, sent)
    one = conn.execute("SELECT shared_numbers OR account IS NOT NULL AND NOT mixed FROM chats WHERE id = %s", (chat_id,)).fetchone()[0]
    return sorted(_zones(pairs, *_known_times(conn, chat_id)) | ({p.shift for p in pairs if not p.shift % QUARTER_S and abs(p.shift) <= ZONES_S} if one else set()))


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


def with_id(conn, platform: str, platform_chat_id: str) -> list[int]:
    """Every stored chat with this Telegram id."""
    return [r[0] for r in conn.execute("SELECT id FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s ORDER BY id",
                                       (platform, platform_chat_id))]


def copies(conn, platform: str, platform_chat_id: str) -> list[int]:
    """The other copies of a small group that don't count, as one of another account of yours did."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND skipped_reason = %s ORDER BY id",
        (platform, telegram_id(platform_chat_id), SECOND))]


def _in_turn(conn, chat_id: int, off_s: int = ZONES_S) -> bool:
    """Whether the messages were sent in the order of their numbers, as one account's are. Old exports have local times, so an
    order counts from ZONES_S on."""
    return not conn.execute(
        """SELECT EXISTS (SELECT 1 FROM (
             SELECT sent_at, max(sent_at) OVER (ORDER BY platform_message_id::bigint ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before
             FROM messages WHERE chat_id = %s AND platform_message_id ~ '^[0-9]{1,18}$') m
           WHERE sent_at < before - %s * interval '1 second')""", (chat_id, off_s)).fetchone()[0]


def _shows_two(conn, chat_id: int, kind: str, by_name: bool, me: int | None, but: int | None = None) -> bool:
    """Whether a chat from before shows that it has the messages of more than one account: they aren't in the order of their numbers,
    someone else than you and the contact wrote in a one-to-one chat, or a group has a message under two numbers. by_name: an HTML
    export's, where someone else can be an earlier name of yours. but: someone who wrote there as you."""
    if kind == "direct" and not by_name:
        found = conn.execute("""SELECT EXISTS (SELECT 1 FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.id = %s
                                  AND ch.counterpart_person_id <> m.sender_person_id AND m.sender_person_id IS DISTINCT FROM %s
                                  AND m.sender_person_id IS DISTINCT FROM %s)""", (chat_id, me, but))
    else:
        found = conn.execute("""SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s AND body <> '' AND media_type IS DISTINCT FROM 'service'
                                  GROUP BY sent_at, sender_person_id, body HAVING count(*) > 1)""", (chat_id,))
    return found.fetchone()[0] or not _in_turn(conn, chat_id)


def looks_mixed(conn, chat_id: int, me: int | None, but: int | None = None) -> bool:
    """Whether a chat from before has the messages of two accounts. but: as _shows_two has it."""
    kind, pid = conn.execute("SELECT kind, platform_chat_id FROM chats WHERE id = %s", (chat_id,)).fetchone()
    return _shows_two(conn, chat_id, kind, pid.startswith("html-"), me, but)


def _others_of_yours(conn, platform: str, whose: Whose, me: int | None) -> bool:
    """Whether another account than this one is yours too, or, for an HTML export, another name. Then a chat from before can be
    that one's."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM handles WHERE platform = %s AND person_id = %s AND id IS DISTINCT FROM %s
                                            AND platform_user_id LIKE 'name:%%' = %s)""", (platform, me, whose.handle, whose.by_name)).fetchone()[0]


def _is_yours_by_another_name(conn, sent: Sent, chat_id: int, kind: str) -> bool:
    """Whether an export under a name that isn't known as yours is of your account all the same, as after you changed your name:
    it has a message of yours from this chat, or, for a group, none of the chat's under another number."""
    if kind == "group":
        return any(m.at is not None for m in sent.values()) and not _shares_moments(conn, chat_id, sent)
    mine = {r[0] for r in conn.execute("SELECT platform_message_id FROM messages WHERE chat_id = %s AND is_me AND platform_message_id = ANY(%s)",
                                       (chat_id, list(sent)))}
    return any(p.number in mine and not p.shift for p in _pairs(conn, chat_id, sent))


def _shares_moments(conn, chat_id: int, sent: Sent, asked: list[str] | None = None) -> bool:
    """Whether a small group has messages of these under another number, so that it is another account's copy, at least in part.
    asked: a pull asked for these numbers alone. Another picture of an album that it didn't ask for says nothing."""
    numbers: dict[datetime, set[str]] = {}
    for n, m in sent.items():
        if m.at is not None:
            numbers.setdefault(m.at, set()).add(n)
    return bool(numbers) and any(n not in sent and (asked is None or n in asked) for n, in conn.execute(
        """SELECT platform_message_id FROM messages WHERE chat_id = %s AND media_type IS DISTINCT FROM 'service' AND sent_at = ANY(%s)""",
        (chat_id, list(numbers))))


def left_too(conn, chat_id: int, reason: str | None) -> list[int]:
    """What is left from before of a chat is left out, and comes back, with it, where the settings say so: as too large a group, or as
    one to keep out. Returns those whose figures change."""
    ids = [cid for cid, nobodys in _mixed_ones(conn, chat_id) if nobodys]
    return [r[0] for r in conn.execute(
        """UPDATE chats SET skipped_reason = %(r)s::text, excluded = %(r)s::text IS NOT DISTINCT FROM 'excluded' WHERE id = ANY(%(c)s) AND NOT excluded
             AND (skipped_reason IS NULL OR skipped_reason LIKE 'group\\_size>%%') AND skipped_reason IS DISTINCT FROM %(r)s::text RETURNING id""",
        {"r": reason, "c": ids}).fetchall()] if ids else []


def _only_pulled(conn, chat_id: int) -> bool:
    """Whether all that a chat has came with pulls, which are of the account you signed in with, and not with an export."""
    return conn.execute("""SELECT NOT EXISTS (SELECT 1 FROM messages m LEFT JOIN imports i ON i.id = m.import_id
                             WHERE m.chat_id = %s AND i.source IS DISTINCT FROM 'api')""", (chat_id,)).fetchone()[0]


def _covers(conn, sent: Sent, chat_id: int) -> bool:
    """Whether these numbers are all that the chat has. Counted, as Postgres looks for the first one with a loop in a loop."""
    return conn.execute(
        """SELECT count(*) = 0 FROM messages m LEFT JOIN unnest(%s::text[]) x(id) ON x.id = m.platform_message_id
           WHERE m.chat_id = %s AND x.id IS NULL""", (list(sent), chat_id)).fetchone()[0]


def _mixed_ones(conn, chat_id: int) -> list[tuple[int, bool]]:
    """The mixed chats with the same Telegram id as this one, and whether each is nobody's."""
    return conn.execute(
        """SELECT o.id, o.account IS NULL FROM chats ch JOIN chats o ON o.platform = ch.platform AND o.id <> ch.id
             AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
           WHERE ch.id = %s AND o.mixed AND o.deleted_at IS NULL ORDER BY o.id""", (chat_id,)).fetchall()


def has_mixed(conn, chat_id: int) -> bool:
    return bool(_mixed_ones(conn, chat_id))


def has_left(conn, platform: str, base: str) -> bool:
    """Whether a mixed chat that is nobody's is left of the one with this Telegram id."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND mixed AND account IS NULL
                                            AND deleted_at IS NULL)""", (platform, base)).fetchone()[0]


def _own(conn, platform: str, base: str, account: int | None):
    """This account's own chat, or the one that a large group is for everyone: its id, mixed, pulled_to, kind and shared_numbers."""
    return conn.execute("""SELECT id, mixed, pulled_to, kind, shared_numbers FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s
                             AND (account = %s OR shared_numbers) AND deleted_at IS NULL ORDER BY shared_numbers DESC, id LIMIT 1""",
                        (platform, base, account)).fetchone()


def to_look_up(conn, platform: str, base: str, account: int | None) -> int | None:
    """The chat that a pull for this account has to look up messages of, as nothing says yet whether it has only theirs."""
    own = _own(conn, platform, base, account)
    if own:
        return own[0] if own[1] and own[2] is None else None
    row = conn.execute("""SELECT id FROM chats WHERE platform = %s AND platform_chat_id = %s AND account IS NULL AND NOT shared_numbers
                            AND deleted_at IS NULL""", (platform, base)).fetchone()
    return row and row[0]


def pull_from(conn, platform: str, base: str, whose: Whose, me: int | None, sent: Sent) -> int | None:
    """The number after which a pull of this account goes on in its own chat, or None: after the newest one it has. That is where the
    last pull ended. The first time, what is there can be another account's in part: then the pull reads from the first message where
    anything says so, and else after the last one that Telegram has too, of those it looked up (sent)."""
    own = _own(conn, platform, base, whose.handle)
    if own is None or own[2] is not None:
        return own and own[2]
    if own[4]:  # an export can be of someone who has other messages than you
        return None if _only_pulled(conn, own[0]) else 0
    if has_mixed(conn, own[0]):
        return 0
    if not own[1]:
        return None
    pairs = _pairs(conn, own[0], sent)
    zones = compare(conn, own[0], sent)[1]
    if (_others_of_yours(conn, platform, whose, me) or _shows_two(conn, own[0], own[3], whose.by_name, me) or not _in_turn(conn, own[0], 0)
            or not all(_is_same(p, zones) for p in pairs)):
        return 0
    # Of those that came with a pull, where there are any: between them and an export's there can be some that nothing brought, and
    # between two exports too
    there = [p.number for p in pairs]
    return max([int(r[0]) for r in conn.execute("""SELECT m.platform_message_id FROM messages m JOIN imports i ON i.id = m.import_id AND i.source = 'api'
                                                   WHERE m.chat_id = %s AND m.platform_message_id = ANY(%s)""", (own[0], there))]
               or (map(int, there) if conn.execute("SELECT count(DISTINCT import_id) < 2 FROM messages WHERE chat_id = %s", (own[0],)).fetchone()[0] else ()), default=0)


def read_to(conn, platform: str, base: str, account: int | None, number: int) -> None:
    """Note how far a pull has read an account's own chat, or a large group."""
    if own := _own(conn, platform, base, account):
        conn.execute("UPDATE chats SET pulled_to = %s WHERE id = %s AND pulled_to IS DISTINCT FROM %s", (number, own[0], number))


def pulls_as(conn, account: int) -> None:
    """A pull is of this account. Where the last one was of another, it reads the large groups from the start once, as this one can
    have more of them."""
    from . import chats
    if cfg.get_state(conn, "telegram_pulled_as") == account:
        return
    chats.hold_people(conn)
    chats.hold_rows(conn, [r[0] for r in conn.execute("SELECT id FROM chats WHERE platform = 'telegram' AND kind = 'group'")])
    conn.execute("UPDATE chats SET pulled_to = 0 WHERE platform = 'telegram' AND kind = 'group' AND (shared_numbers OR mixed)")
    cfg.set_state(conn, "telegram_pulled_as", account)


def read_again(conn, chat_id: int) -> None:
    """Before a mixed chat is deleted: the next pull reads the accounts' own chats from the start once, where none has yet."""
    conn.execute("""UPDATE chats o SET pulled_to = 0 FROM chats ch WHERE ch.id = %s AND ch.mixed AND o.platform = ch.platform AND o.id <> ch.id
                      AND o.account IS NOT NULL AND o.pulled_to IS NULL AND NOT o.shared_numbers AND o.deleted_at IS NULL
                      AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)""", (chat_id,))


def _has_any(conn, chat_id: int) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s)", (chat_id,)).fetchone()[0]


def place(conn, platform: str, chat_id: str, kind: str, shared_numbers: bool | None, whose: Whose, me: int | None,
          sent: Sent, apart: bool = False, asked: list[str] | None = None, bare: bool = False, later: Later | None = None) -> Place:
    """The chat that messages with these numbers and times belong to. chat_id: as Telegram has it. shared_numbers: whether
    this group has one numbering for everyone (None: the export doesn't say). apart: it is none of those whose account
    isn't known, as a pull looked before (importers/telegram_api.py). asked: the numbers that the pull looked up. bare:
    the import has no messages of it, and only says that it is there, and how large. later: as note has it. The caller holds the chat (chats.hold).

    It is the chat of this account, where there is one. Else one whose account isn't known, or known by a name alone, where the
    messages that both have are the same. A chat from before becomes yours only if nothing shows that it has another account's
    messages too (_shows_two). Of a small group, another account's copy has the same messages, which would count twice in one chat: so either
    this account has all that is there, or all of it came with pulls. An export that doesn't say whose it is goes into the chat there is.
    Anything else is a chat of its own, and nothing that is stored changes by it. Without a message to compare, a chat from before stays beside yours (Place.beside)."""
    if kind != "saved":  # someone's Saved Messages have their own id, as your chat with them does. Before, that could go into their
        # row, which has someone on the other side since. A row without a message only says that they were skipped
        conn.execute("""UPDATE chats SET kind = %s WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND counterpart_person_id IS NOT NULL""", (kind, platform, chat_id))
        conn.execute("""DELETE FROM chats ch WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind = 'saved'
                          AND skipped_reason = 'saved_messages' AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id)""", (platform, chat_id))
    whole = bool(asked) and len(asked) == len(sent)
    rows = conn.execute(
        """SELECT ch.id, ch.platform_chat_id, ch.account, h.person_id = %(me)s, ch.skipped_reason IS NOT DISTINCT FROM %(other)s,
                  h.platform_user_id LIKE 'name:%%', ch.excluded, ch.skipped_reason IS NULL
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account
           WHERE ch.platform = %(p)s AND split_part(ch.platform_chat_id, '@', 1) = %(c)s AND ch.deleted_at IS NULL
             AND (ch.kind = 'saved') = %(saved)s
           ORDER BY ch.platform_chat_id <> %(c)s, ch.id""", {"saved": kind == "saved", "me": me, "other": OTHER, "p": platform, "c": chat_id}).fetchall()
    if shared_numbers and kind not in ("direct", "bot", "saved"):
        if (same := next((r for r in rows if r[1] == chat_id), None)) is None:
            return Place(None, chat_id, OTHER if whose.other else None)
        conn.execute("UPDATE chats SET shared_numbers = true, mixed = false WHERE id = %s AND NOT shared_numbers", (same[0],))
        is_theirs = whose.yours and not same[3]
        pid, reason, changed = note(conn, same[0], whose.handle if is_theirs else None, me, later=later)
        return Place(same[0], pid, reason, is_theirs and whose.handle is None, changed=changed)
    if own := next((r for r in rows if whose.handle is not None and r[2] == whose.handle), None):
        pid, reason, changed = note(conn, own[0], None, me, later=later)
        return Place(own[0], pid, reason, changed=changed)
    refused = conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE id = %s AND yours = 'no')", (whose.handle,)).fetchone()[0]  # you said it isn't you
    second = whose.yours and kind == "group" and _counted(conn, platform, chat_id, me, sent)
    same, unsure, beside, by_another_name, left, conflict, copies_ = None, False, False, False, [], [], []
    for r in [r for r in rows if r[2] is None or r[5] or not whose.known] if not apart else []:
        from_before = r[2] is None and not r[4]
        agree, zones = compare(conn, r[0], sent)
        if whose.yours and from_before:
            if (r[6] or bare) and ("@" not in r[1] or kind == "saved"):  # what you kept out before stays out. What is only left of a chat is no such choice
                return Place(r[0], r[1])
            has_any = _has_any(conn, r[0])
            beside |= has_any and agree is None and asked != []
            fits = agree is not False and not second and not (kind == "group" and _shares_moments(conn, r[0], sent, asked)) \
                and not (has_any and _shows_two(conn, r[0], kind, whose.by_name, me))
            if fits and agree and (kind != "group" or _only_pulled(conn, r[0]) or whole or _covers(conn, sent, r[0])):
                same = r
                break
            if has_any:
                conflict.append(r)
                continue
        elif agree:
            by_another_name = whose.other and not refused and not r[4] and (r[2] is not None or kind == "direct") and _is_yours_by_another_name(conn, sent, r[0], kind)
            if not whose.other or r[4] or by_another_name:
                same = r
                break
        elif agree is False:
            conflict.append(r)
            continue
        if not r[4]:
            (copies_ if "@" in r[1] and kind != "saved" else left).append(r)
    agreed = same is not None
    if same is None and whose.yours:
        same = next((r for r in left if r[2] is None and not second), None)  # there is nothing in it
    elif same is None and not whose.known:
        same = next(iter(left), None)
        unsure = same is not None and bool(sent) and _has_any(conn, same[0])
        if unsure and kind == "group" and same[7]:  # another account's copy has the same messages under other numbers
            at = next((r for r in copies_ if r[2] is None and r[7]), None)
            return Place(at and at[0], at[1] if at else _apart_id(conn, platform, chat_id), copy=True)
    if same:
        cid, _, account, yours = same[:4]
        # Yours also takes one that was known by someone else's name, as a large group is one for both, or by an earlier name of yours
        is_theirs = not by_another_name and whose.known and (agreed or not _has_any(conn, cid)) and (
            whose.yours or account is None and same[4])
        if by_another_name or not is_theirs and not agreed and _has_any(conn, cid):
            conn.execute("UPDATE chats SET mixed = true WHERE id = %s AND NOT mixed", (cid,))
        if is_theirs and agreed and (zones := sorted(zones - {0})):
            conn.execute("UPDATE chats SET zones = %s::int[] WHERE id = %s AND zones <> %s::int[]", (zones, cid, zones))
        pid, reason, changed = note(conn, cid, whose.handle if is_theirs else None, me, later=later)
        return Place(cid, pid, reason, is_theirs and whose.handle is None, unsure=unsure, changed=changed,
                     copy=not whose.known and kind == "group" and account is None and not same[4] and "@" in same[1])
    takes_id = None
    if whose.yours and not second and (plain := next((r for r in rows if r[1] == chat_id and r[2] is None and not r[4]), None)):
        if later is None:
            _rename(conn, plain[0], _apart_id(conn, platform, chat_id))  # yours has the plain id
        else:
            takes_id = plain[0]
    reason = None
    if whose.other or not whose.known and any(not r[4] for r in conflict):  # one that is only not Robin's can be yours
        reason = OTHER
    elif second:
        reason = SECOND
    return Place(None, _apart_id(conn, platform, chat_id) if reason == OTHER else free_id(conn, platform, chat_id), reason, beside=beside,
                 takes_id=takes_id)


def move_out(conn, chat_id: int, sent: Sent, live: bool = False) -> list[int]:
    """Take out of an account's own chat what its import shows to be another's, as the account has another message under that number,
    or has other words in it than those of a later edit here. But an export can't know of an edit that came after it, so then the newer
    words stay, and the chat stays mixed. live: a pull, which knows them all. What is taken out goes on to count in a chat of its own,
    which is what is left from before. Only a mixed one can have such. Returns the chats that changed."""
    if not conn.execute("SELECT mixed FROM chats WHERE id = %s", (chat_id,)).fetchone()[0]:
        return []
    zones, changed = compare(conn, chat_id, sent)[1], []
    pairs = _pairs(conn, chat_id, sent)
    newest = max((x for m in sent.values() for x in (m.at, m.edited) if x), default=None)
    after = {p.number for p in pairs if p.newer and not live and p.newer > newest}
    if numbers := [p.number for p in pairs if p.newer and p.service is False and p.number not in after or not _is_same(p, zones)]:
        to = next((cid for cid, nobodys in _mixed_ones(conn, chat_id) if nobodys and conn.execute(
            """SELECT skipped_reason IS NULL AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id AND platform_message_id = ANY(%s))
               FROM chats ch WHERE id = %s""", (numbers, cid)).fetchone()[0]), None)
        if to is None:
            platform, pid = conn.execute("SELECT platform, platform_chat_id FROM chats WHERE id = %s", (chat_id,)).fetchone()
            to = conn.execute(
                """INSERT INTO chats (platform, platform_chat_id, kind, title, member_count, member_count_at, member_count_source, counterpart_person_id, mixed)
                   SELECT platform, %s, kind, title, member_count, member_count_at, member_count_source, counterpart_person_id, true
                   FROM chats WHERE id = %s RETURNING id""", (_apart_id(conn, platform, telegram_id(pid)), chat_id)).fetchone()[0]
        _move(conn, to, [r[0] for r in conn.execute("SELECT id FROM messages WHERE chat_id = %s AND platform_message_id = ANY(%s)", (chat_id, numbers))])
        changed = [chat_id, to]
    # What the import has whole is this account's alone from now on
    conn.execute("""UPDATE chats ch SET mixed = false WHERE id = %s AND NOT EXISTS (
                      SELECT 1 FROM messages WHERE chat_id = ch.id AND NOT platform_message_id = ANY(%s))""", (chat_id, list(sent.keys() - after)))
    return changed


def _keep_read(conn, chat_id: int, message_ids: list[int], new: dict[int, int] | None = None) -> None:
    """Messages that go to another chat stay read for the follow-ups they were read for (follow_ups.was_read). new: the ids they have
    there."""
    new = new or {i: i for i in message_ids}
    conn.execute("""INSERT INTO follow_up_reads (follow_up_id, message_id)
                    SELECT t.follow_up_id, p.now FROM unnest(%s::bigint[], %s::bigint[]) p(was, now) JOIN messages m ON m.id = p.was
                      JOIN follow_up_read_to t ON t.chat_id = %s AND m.id <= t.read_id AND (t.until IS NULL OR m.sent_at <= t.until)
                    ON CONFLICT DO NOTHING""", (list(new), list(new.values()), chat_id))


def _follow_ups_go_along(conn, chat_id: int, to: int) -> None:
    """A saved follow-up is of the chat that its message is in, and goes when that one does."""
    conn.execute("""UPDATE follow_ups u SET chat_id = %(to)s WHERE chat_id = %(c)s
                      AND NOT EXISTS (SELECT 1 FROM follow_up_messages l JOIN messages m ON m.id = l.message_id
                                      WHERE l.follow_up_id = u.id AND l.role = 'source' AND m.chat_id = %(c)s)
                      AND (EXISTS (SELECT 1 FROM follow_up_messages l JOIN messages m ON m.id = l.message_id
                                   WHERE l.follow_up_id = u.id AND l.role = 'source' AND m.chat_id = %(to)s)
                           OR NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = %(c)s))""", {"c": chat_id, "to": to})


def take_out(conn, chat_id: int, numbers: list[str] | None = None) -> tuple[list[int], set[str]]:
    """Take out of the mixed chats what this account's own chat has too, and let all that points at it point at the one here: the
    message with the same number, moment, sender and text. In a small group it can have another account's number (_copies). One
    with another text stays there: nothing says whether it was edited or is someone else's. numbers: only for these messages of this
    chat. Returns the mixed chats that changed, and the numbers here of what was in them.

    A chat that doesn't count takes nothing where that could stop yours from counting: a group's, and an HTML export's, where
    the account can be you under another name."""
    kind, account, counts, by_name, shared, again = conn.execute(
        """SELECT ch.kind, ch.account, ch.skipped_reason IS NULL, h.platform_user_id LIKE 'name:%%', ch.shared_numbers, ch.compared
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.id = %s""", (chat_id,)).fetchone()
    mixed = dict(_mixed_ones(conn, chat_id)) if account is not None and not shared and (counts or kind != "group" and not by_name) else {}
    if not mixed or numbers is not None and not numbers:
        return [], set()
    if kind == "group" and not again:
        conn.execute("UPDATE chats SET compared = true WHERE id = %s", (chat_id,))
    only, own = ("", {}) if numbers is None else ("AND x.platform_message_id = ANY(%(n)s)", {"n": numbers})
    found = {goes: stays for goes, stays in conn.execute(
        f"""SELECT m.id, x.id FROM messages x JOIN messages m ON m.chat_id = ANY(%(m)s) AND m.platform_message_id = x.platform_message_id
              AND m.sent_at = x.sent_at AND (m.sender_person_id IS NOT DISTINCT FROM x.sender_person_id OR m.sender_person_id IS NULL AND NOT m.is_me)
              AND m.body IS NOT DISTINCT FROM x.body
            WHERE x.chat_id = %(c)s {only}""", {"m": list(mixed), "c": chat_id, **own})}
    if kind == "group":
        found = _copies(conn, chat_id, [cid for cid, nobodys in mixed.items() if nobodys], numbers, again and numbers is None, found) | found
    if not found:
        return [], set()
    goes, stays = list(found), list(found.values())
    conn.execute("SELECT 1 FROM messages WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (goes + stays,))  # in the order in which moods are stored
    chats = {cid: [r[0] for r in rows] for cid, rows in _by(conn.execute(
        "SELECT id, chat_id FROM messages WHERE id = ANY(%s) ORDER BY id", (goes,)), 1).items()}
    for cid, ids in chats.items():
        _keep_read(conn, cid, [], {i: found[i] for i in ids})
    p = {"g": goes, "s": stays}
    pairs = "unnest(%(g)s::bigint[], %(s)s::bigint[]) p(goes, stays)"
    conn.execute(f"""INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, emotion, toxicity, language, created_at)
                     SELECT p.stays, model, model_version, sentiment, sentiment_label, emotion, toxicity, language, c.created_at
                     FROM {pairs} JOIN message_scores c ON c.message_id = p.goes ON CONFLICT DO NOTHING""", p)
    conn.execute(f"""DELETE FROM message_rescore r USING {pairs} WHERE r.message_id = p.stays
                       AND EXISTS (SELECT 1 FROM message_scores WHERE message_id = p.goes)
                       AND NOT EXISTS (SELECT 1 FROM message_rescore WHERE message_id = p.goes)
                       AND EXISTS (SELECT 1 FROM message_scores WHERE message_id = p.stays)""", p)
    conn.execute(f"""INSERT INTO follow_up_messages (follow_up_id, message_id, role, says, model, prompt_version, run_id)
                     SELECT follow_up_id, p.stays, role, says, model, prompt_version, run_id FROM {pairs} JOIN follow_up_messages l ON l.message_id = p.goes
                     ORDER BY role = 'later' ON CONFLICT DO NOTHING""", p)
    conn.execute(f"INSERT INTO follow_up_reads SELECT follow_up_id, p.stays FROM {pairs} JOIN follow_up_reads l ON l.message_id = p.goes ON CONFLICT DO NOTHING", p)
    for table in ("check_items", "reactions"):
        conn.execute(f"UPDATE {table} t SET message_id = p.stays FROM {pairs} WHERE t.message_id = p.goes", p)
    conn.execute("DELETE FROM embeddings WHERE scope = 'message' AND ref_id = ANY(%(g)s)", p)
    conn.execute("DELETE FROM messages WHERE id = ANY(%(g)s)", p)
    # Two accounts were in there, and where both had a number one message was never stored: the next pull reads it from the start
    conn.execute("UPDATE chats SET pulled_to = 0 WHERE id = ANY(%s) AND NOT shared_numbers", (list(chats),))
    for cid in chats:
        _follow_ups_go_along(conn, cid, chat_id)
    return sorted(chats), {r[0] for r in conn.execute("SELECT platform_message_id FROM messages WHERE id = ANY(%(s)s)", p)}


def _move(conn, to: int, message_ids: list[int]) -> list[int]:
    """Returns the chats that they were in."""
    was = {cid: [r[0] for r in rows] for cid, rows in _by(conn.execute(
        "SELECT id, chat_id FROM messages WHERE id = ANY(%s) ORDER BY id", (message_ids,)), 1).items()} if message_ids else {}
    for cid, ids in was.items():
        _keep_read(conn, cid, ids)
        conn.execute("UPDATE messages SET chat_id = %s WHERE id = ANY(%s)", (to, ids))
        conn.execute("""INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen)
                        SELECT chat_id, sender_person_id, min(sent_at), max(sent_at) FROM messages
                        WHERE chat_id = %s AND sender_person_id IS NOT NULL AND media_type IS DISTINCT FROM 'service' GROUP BY 1, 2
                        ON CONFLICT (chat_id, person_id) DO UPDATE SET first_seen = EXCLUDED.first_seen, last_seen = EXCLUDED.last_seen""", (to,))
        _follow_ups_go_along(conn, cid, to)
    return list(was)


def _by(rows, column: int) -> dict:
    out = defaultdict(list)
    for r in rows:
        out[r[column]].append(r)
    return dict(out)


def _copies(conn, chat_id: int, mixed: list[int], numbers: list[str] | None, again: bool, found: dict[int, int]) -> dict[int, int]:
    """{message of a mixed chat: the same one here} of a small group, where it has another account's number: from the same person at
    the same moment, with the same text. Never one without a text, such as a picture, as nothing says that it is the same one.
    found: those with the same number.

    Two of the same second can be alike, and each account can have deleted another one of them. So only one that is
    alone stands for the other: here, and there among those of its import and with numbers close to its own. One that is alone can
    still be the rest of several of this account. Then its number is close to the one here, and it stays, unless its import shows that
    it was another account's: by another message under a number that this chat has. And one that stayed before isn't looked at again
    later, when the others of its second are gone: numbers, or again (chats.compared), which takes only what came after the one here."""
    here = _groups((r[:2], *r[2:]) for r in conn.execute(
        """SELECT id, platform_message_id, sent_at, sender_person_id, body FROM messages
           WHERE chat_id = %s AND body <> '' AND sent_at IN (SELECT sent_at FROM messages WHERE chat_id = %s AND (%s::text[] IS NULL OR platform_message_id = ANY(%s)))""",
        (chat_id, chat_id, numbers, numbers)))
    there = _groups((r[:3], *r[3:]) for r in conn.execute(
        """SELECT id, platform_message_id, (chat_id, import_id)::text, sent_at, sender_person_id, body FROM messages
           WHERE chat_id = ANY(%s) AND body <> '' AND sent_at = ANY(%s)""", (mixed, [what[0] for what in here])))
    of_others = {r[0] for r in conn.execute(
        """SELECT DISTINCT (m.chat_id, m.import_id)::text FROM messages m JOIN messages x ON x.chat_id = %s AND x.platform_message_id = m.platform_message_id
           WHERE m.chat_id = ANY(%s) AND x.sent_at <> m.sent_at AND x.body IS DISTINCT FROM m.body""", (chat_id, mixed))} if there else set()
    asked, out = None if numbers is None else set(numbers), {}
    for what, theirs in there.items():
        ours = here.get(what, ())
        if len(ours) != 1 or asked is not None and ours[0][1] not in asked:
            continue
        stays, number = ours[0]
        for goes, n, one_import in theirs:
            another = one_import in of_others
            alone = not any(i != goes and (of == one_import or _is_close(m, n) and not (another and i in found)) for i, m, of in theirs)
            if alone and (another or not _is_close(n, number)) and (goes > stays or not again):
                out[goes] = stays
    return out


def _is_close(n: str, other: str) -> bool:
    """Whether one account can have sent both in the same second. An album has up to ten."""
    return not (n.isdecimal() and other.isdecimal()) or abs(int(n) - int(other)) <= 20


def new_in(conn, platform: str, chat_id: str, messages) -> set[str]:
    """The numbers of those of these messages (importers.common.ParsedMessage, and who sent each) that no chat with this Telegram id has, by the
    moment, the sender and the text."""
    there = Counter(conn.execute(
        """SELECT m.sent_at, m.sender_person_id, coalesce(m.body, '') FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE ch.platform = %s AND split_part(ch.platform_chat_id, '@', 1) = %s AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL
             AND m.sent_at = ANY(%s)""", (platform, chat_id, [m.sent_at for m, _ in messages])))
    new = set()
    for m, sender in messages:
        key = (m.sent_at, sender, m.body or "")
        if there[key]:
            there[key] -= 1
        else:
            new.add(m.platform_message_id)
    return new


def _groups(rows) -> dict[tuple, list]:
    out = defaultdict(list)
    for mid, *what in rows:
        out[tuple(what)].append(mid)
    return out


def _rename(conn, chat_id: int, platform_chat_id: str) -> None:
    """Holds the index of words first: whoever has it stores what refers to this chat, and waits for its row from now on. So an
    import does this last (Later)."""
    from . import chats
    chats.hold_words(conn)
    conn.execute("UPDATE chats SET platform_chat_id = %s WHERE id = %s", (platform_chat_id, chat_id))


def at_the_end(conn, later: Later, chat_id: int | None, takes_id: int | None, numbers: list[str] | None = None) -> tuple[set[int], set[int], set[str]]:
    """The end of an import's chat, chat_id. takes_id: the chat whose id it takes. numbers: what the import added to it or changed. Returns
    the mixed chats that changed, those of them that changed because another chat counts now, and the numbers here of what was in them."""
    counted, left, here = set(), set(), set()
    for cid in dict.fromkeys(later.take_out):
        mixed, numbers_here = take_out(conn, cid)
        counted.update(mixed)
        here |= numbers_here if cid == chat_id else set()
    if numbers and chat_id not in later.take_out:
        mixed, here = take_out(conn, chat_id, numbers)
        left.update(mixed)
    for cid in [*later.leave_id, *([takes_id] if takes_id else [])]:
        platform, pid = conn.execute("SELECT platform, platform_chat_id FROM chats WHERE id = %s", (cid,)).fetchone()
        _rename(conn, cid, _apart_id(conn, platform, telegram_id(pid)))
        if cid == takes_id:
            _rename(conn, chat_id, pid)
    return left | counted, counted, here


def drop_empty(conn, chat_id: int) -> bool:
    """A mixed chat goes once nothing is left in it, unless you keep it out: then it says so for every import."""
    conn.execute("SELECT 1 FROM chats WHERE id = %s FOR UPDATE", (chat_id,))  # an import that is storing something in it has this row
    return conn.execute("""DELETE FROM chats ch WHERE id = %s AND mixed AND account IS NULL AND NOT excluded AND deleted_at IS NULL
                             AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id) RETURNING id""", (chat_id,)).fetchone() is not None


def note(conn, chat_id: int, handle: int | None, me: int | None, again: bool = False, later: Later | None = None) -> tuple[str, str | None, list[int]]:
    """Note whose chat it is, where handle says it, and work out whether it counts. Its id here now, why it doesn't count
    (APART), and [chat_id] when that changed. again: it was just let in, so a small group may have another copy that counts.
    later: an import's, which gives chats another id and takes out of the mixed ones at its end."""
    if handle is not None:
        conn.execute("UPDATE chats SET account = %s WHERE id = %s", (handle, chat_id))
    platform, pid, kind, was, out, has, shared, yours, said, mixed = conn.execute(
        """SELECT ch.platform, ch.platform_chat_id, ch.kind, ch.skipped_reason, ch.excluded, ch.account IS NOT NULL,
                  ch.shared_numbers, h.person_id = %s, h.yours IN ('ask', 'no'), ch.mixed
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.id = %s""", (me, chat_id)).fetchone()
    if "@" in pid and not mixed or shared and was == OTHER if not has else not yours and (said or is_known(conn, me)):
        now = OTHER
        if "@" not in pid and not shared:  # it leaves the plain id to yours
            if later is None:
                pid = _apart_id(conn, platform, pid)
                _rename(conn, chat_id, pid)
            elif chat_id not in later.leave_id:
                later.leave_id.append(chat_id)
    else:
        now = SECOND if has and kind == "group" and not shared and (was or again) and _counted(conn, platform, telegram_id(pid), me, None, chat_id, again) else None
    if out or was == now or was not in (None, *APART):  # any other reason stands: the import looks at it again
        return pid, now, _begins(conn, chat_id, later) if handle is not None and was is now is None else []
    conn.execute("UPDATE chats SET skipped_reason = %s WHERE id = %s", (now, chat_id))
    changed = [chat_id] if None in (was, now) else []
    if now is None:  # what a mixed one has of it leaves that
        changed += _begins(conn, chat_id, later)
    if was is None and kind == "group":  # another copy may count in its place
        changed += settle(conn, me, copies(conn, platform, pid), later=later)
    return pid, now, changed


def _begins(conn, chat_id: int, later: Later | None) -> list[int]:
    if later is None:
        return take_out(conn, chat_id)[0]
    later.take_out.append(chat_id)
    return []


def _counted(conn, platform: str, chat_id: str, me: int | None, sent: Sent | None, but: int = 0, now: bool = False) -> bool:
    """Whether another account of yours has a copy of this small group here that counts, or that you keep out or deleted: an
    import doesn't bring the group back with the other copy. A chat from before, whose account isn't known, is none: what both have
    leaves it (take_out). An HTML export knows a group by its title alone, which two groups can have: so one of these is a copy
    only where both have a message in common.
    sent, or but, which is this copy itself: its messages. now: only one that counts, as you let this one in yourself."""
    if not chat_id.isdecimal():
        mine = [(m.at, m.body) for m in sent.values() if m.at and m.body and not m.service] if sent is not None else conn.execute(
            "SELECT sent_at, body FROM messages WHERE chat_id = %s AND body <> '' AND media_type IS DISTINCT FROM 'service'", (but,)).fetchall()
        common = """AND EXISTS (SELECT 1 FROM messages m JOIN unnest(%s::timestamptz[], %s::text[]) x(at, body) ON m.sent_at = x.at AND m.body = x.body
                                 WHERE m.chat_id = ch.id AND m.media_type IS DISTINCT FROM 'service')"""
        given = ([at for at, _ in mine], [body for _, body in mine])
    else:
        common, given = "", ()
    return conn.execute(
        f"""SELECT EXISTS (SELECT 1 FROM chats ch LEFT JOIN handles h ON h.id = ch.account WHERE ch.platform = %s AND ch.kind = 'group'
             AND split_part(ch.platform_chat_id, '@', 1) = %s AND ch.id <> %s
             AND h.person_id = %s
             AND (ch.skipped_reason IS NULL OR ch.skipped_reason IN ('excluded', 'deleted') AND NOT %s) {common})""",
        (platform, chat_id, but, me, now, *given)).fetchone()[0]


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
        _rename(conn, chat_id, _apart_id(conn, *row))


def settle(conn, me: int | None, chat_ids, let_in: bool = False, later: Later | None = None) -> list[int]:
    """Work out again which of these chats count, by whose they are now. Returns those that do since, and the mixed ones that
    changed by it."""
    counts = []
    for cid in sorted(chat_ids):
        if conn.execute("SELECT deleted_at IS NULL FROM chats WHERE id = %s", (cid,)).fetchone()[0]:
            _, reason, changed = note(conn, cid, None, me, let_in, later)
            counts += [] if reason else changed
    return sorted(set(counts))


def take_plain_id(conn, chat_ids) -> None:
    """Of these chats, the first of each whose account isn't known gets the plain Telegram id where no chat has it any more, as if
    the one it stood back for had never been there (not_me.py)."""
    for cid in sorted(chat_ids):
        conn.execute("""UPDATE chats ch SET platform_chat_id = split_part(ch.platform_chat_id, '@', 1)
                        WHERE ch.id = %s AND ch.account IS NULL AND ch.deleted_at IS NULL AND ch.platform_chat_id LIKE '%%@%%'
                          AND NOT EXISTS (SELECT 1 FROM chats o WHERE o.platform = ch.platform AND o.platform_chat_id = split_part(ch.platform_chat_id, '@', 1))""", (cid,))


def now_yours(conn, me: int, handles) -> list[int]:
    """After you said that an account is yours, or signed in with it: its chats count. Returns those whose figures change. Also a large
    group that an export of someone else brought first, where one of this account had it too."""
    conn.execute("""UPDATE chats ch SET account = (i.report->>'asked')::bigint FROM imports i
                    WHERE (i.report->>'asked')::bigint = ANY(%s) AND i.report->'large' @> to_jsonb(ch.id)
                      AND ch.shared_numbers AND ch.skipped_reason = %s AND ch.deleted_at IS NULL""", (list(handles), OTHER))
    return settle(conn, me, [r[0] for r in conn.execute("SELECT id FROM chats WHERE account = ANY(%s) AND skipped_reason = %s",
                                                        (list(handles), OTHER))])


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
    """These chats, the other copies of the groups among them, which can begin or stop to count with them, and the mixed ones, which
    messages can leave."""
    return [r[0] for r in conn.execute(
        """SELECT id FROM chats WHERE id = ANY(%s) UNION
           SELECT o.id FROM chats ch JOIN chats o ON o.platform = ch.platform AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
           WHERE ch.id = ANY(%s) AND (ch.kind = 'group' OR o.mixed)""", (list(chat_ids), list(chat_ids)))]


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
                or yours and whose.yours and (not another if kind == "group" else whose.by_name)):
            return why
    return None
