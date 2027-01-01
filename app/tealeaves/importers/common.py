"""Shared import path: every source turns into ParsedChat/ParsedMessage and goes through write_chats().

Applies the group-size rule and the exclude list before any message is stored, dedupes on
(chat_id, platform_message_id), updates edited messages and marks them for re-scoring, and queues
the analysis jobs for the chats that changed.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime

from psycopg.types.json import Jsonb

from .. import config as cfg
from .. import chat_accounts
from .. import chats as chat_store
from .. import db, jobs, logs, own_accounts, people_merge
from ..privacy import id_key
from ..privacy.forget import PREFIX, chat_key, forgotten_ids, is_forgotten, suppression_key

log = logging.getLogger(__name__)

WORD_RE = re.compile(r"\w+", re.UNICODE)
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def word_count(text: str | None) -> int:
    if not text:
        return 0
    # Chinese has no spaces: count each CJK character as a word, plus space-separated words.
    cjk = len(CJK_RE.findall(text))
    return cjk + len(WORD_RE.findall(CJK_RE.sub(" ", text)))


@dataclass
class ParsedMessage:
    platform_message_id: str
    sent_at: datetime
    sender_platform_id: str | None      # e.g. user12345
    sender_name: str | None
    body: str | None
    edited_at: datetime | None = None
    reply_to: str | None = None
    forwarded: bool = False
    media_type: str | None = None       # None, voice_message, photo, sticker, service, ...
    timed: bool = True                  # False: the export has no time for it, and sent_at is the message's before it


@dataclass
class ParsedChat:
    platform_chat_id: str
    kind: str                           # direct, group, channel, bot, saved
    title: str | None
    member_count: int | None            # None if unknown
    member_count_source: str            # api or distinct_senders
    counterpart_platform_id: str | None = None
    counterpart_name: str | None = None
    messages: list[ParsedMessage] = field(default_factory=list)
    # Whose chat it is, by their platform id, and their name: None where nothing says it (#668)
    account: str | None = None
    account_name: str | None = None
    shared_numbers: bool | None = None  # a group: whether its messages have one number for everyone, or None if it isn't known
    apart: bool = False                 # it is none of the stored chats whose account isn't known


@dataclass
class ImportStats:
    messages_new: int = 0
    messages_seen: int = 0
    messages_updated: int = 0
    chats_skipped: int = 0
    changed_chat_ids: set = field(default_factory=set)
    # For the import's own page (#404): report() makes counts of these, so no title or name is stored with an import, but
    # for owner_guess, which has the name of the sender taken as you.
    chats: dict = field(default_factory=dict)            # {platform chat id: kind} of the chats it read
    skipped: dict = field(default_factory=dict)          # {platform chat id: why} of the chats it skipped
    not_pulled: Counter = field(default_factory=Counter)  # chats Telegram listed that weren't asked for, by why
    unread: Counter = field(default_factory=Counter)     # content of the added messages that isn't text, by kind
    left_out: Counter = field(default_factory=Counter)   # messages of the chats it read that weren't stored, by why
    first: datetime | None = None                        # the oldest and the newest message it saw
    last: datetime | None = None
    history_from: str | None = None                      # the setting that left older messages out, as it was
    owner: str | None = None                             # unknown, apart or forgotten: your messages may not count as yours
    owner_guess: dict | None = None                      # who was taken as you, and the chat that showed it
    asked: int | None = None                             # the handle (handles.id) of a sender who may be you (#550)
    asked_in_group: bool = False                         # who only wrote in a group of it: it needn't be their export
    new_people: set = field(default_factory=set)
    someone_elses: set = field(default_factory=set)      # platform chat ids: chats of an account that isn't yours (#668)
    large: set = field(default_factory=set)              # of those, the large groups and channels, which are one chat for everyone (chats.id)
    unsure: set = field(default_factory=set)             # and those where nothing said whose they are
    beside: set = field(default_factory=set)             # and those with an older chat that has no message in common with them
    recounted: set = field(default_factory=set)          # stored chats that count from now on, or don't any more

    def skip(self, platform_chat_id: str, why: str) -> None:
        self.skipped[platform_chat_id] = why
        self.chats_skipped = len(self.skipped)

    def saw(self, at: datetime) -> None:
        self.first = min(self.first or at, at)
        self.last = max(self.last or at, at)

    def add(self, other: "ImportStats") -> None:
        """Take in what another part of the same import did: a pull writes a page of messages at a time."""
        for name in ("messages_new", "messages_seen", "messages_updated"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.changed_chat_ids |= other.changed_chat_ids
        self.new_people |= other.new_people
        self.someone_elses |= other.someone_elses
        self.large |= other.large
        self.unsure |= other.unsure
        self.beside |= other.beside
        self.recounted |= other.recounted
        self.chats |= other.chats
        self.skipped |= other.skipped
        self.chats_skipped = len(self.skipped)
        for name in ("not_pulled", "unread", "left_out"):
            getattr(self, name).update(getattr(other, name))
        for at in (other.first, other.last):
            if at:
                self.saw(at)
        self.history_from = other.history_from or self.history_from

    def report(self, conn) -> dict:
        """What is stored with the import: counts, dates and reasons, and the ids of people with the same name."""
        read = Counter(kind for pid, kind in self.chats.items() if pid not in self.skipped)
        over = [why for why in self.skipped.values() if why.startswith("group_size>")]
        return {"read": dict(read), "first": self.first and self.first.isoformat(),
                "last": self.last and self.last.isoformat(),
                "skipped": dict(Counter(why.partition(">")[0] for why in self.skipped.values())),
                "group_limit": int(over[0].partition(">")[2]) if over else None,
                "not_pulled": dict(self.not_pulled), "unread": dict(self.unread), "left_out": dict(self.left_out),
                "history_from": self.history_from, "owner": self.owner, "owner_guess": self.owner_guess,
                "asked": self.asked, "asked_in_group": self.asked_in_group,
                "someone_elses": len(self.someone_elses), "large": sorted(self.large), "unsure": len(self.unsure), "beside": len(self.beside),
                "same_name": same_name(conn, self.new_people)}


def same_name(conn, new_people: set) -> list[list[int]]:
    """The people an import added who have the name of someone else, with everyone of that name: two people, or one who
    came in twice, as an HTML export knows people only by name. The caller has chats.hold_people, so whoever forgets one of them
    waits until the report is stored, and then takes them out of it (privacy/forget.py). Nobody's row is held: the import
    goes on to chats.hold_words, which who keeps them out has by the time they wait for that row (#709)."""
    if not new_people:
        return []
    return [r[0] for r in conn.execute(
        """SELECT array_agg(p.id ORDER BY p.id) FROM persons p
           WHERE p.forgotten_at IS NULL AND p.id IS DISTINCT FROM %s
             AND lower(p.display_name) IN (SELECT lower(display_name) FROM persons WHERE id = ANY(%s))
           GROUP BY lower(p.display_name) HAVING count(*) > 1 ORDER BY lower(p.display_name)""",
        (db.me_person_id(conn), list(new_people)))]


def phone_hash(phone: str, salt: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return hashlib.sha256((salt + digits).encode()).hexdigest()


class PersonResolver:
    """how: by what me_platform_id is known to be yours (own_accounts.HOW), or None for one that was yours before. ask: the
    id of a sender who may be you, to be marked as soon as they are stored. claim: an earlier import may have made your id
    someone else's, and the caller is alone (chats.hold_people)."""

    def __init__(self, conn, platform: str, me_platform_id: str | None, me_person_id: int, how: str | None = own_accounts.SURE,
                 ask: str | None = None, claim: bool = True):
        self.conn = conn
        self.platform = platform
        self.me_platform_id = me_platform_id
        self.me_person_id = me_person_id
        self.cache: dict[str, int] = {}
        self.added: set[int] = set()  # people this import met for the first time
        self.own: dict[str, int] = {}  # your handles, by platform id
        self.named: set[str] = set()   # whose name was looked at
        self.ask = ask
        if me_platform_id:
            if claim:  # that person was you
                people_merge.claim_own_handle(conn, platform, me_platform_id, me_person_id, how or own_accounts.SURE)
            self._link(me_platform_id, me_person_id, None)
            if how:
                own_accounts.mark(conn, platform, me_platform_id, me_person_id, how)
        self.asked = own_accounts.ask(conn, platform, ask) if ask else None

    def own_handle(self, platform_user_id: str) -> int | None:
        """The number of your handle with this id, for messages.sent_as."""
        if platform_user_id not in self.own:
            row = self.conn.execute("SELECT id FROM handles WHERE platform = %s AND platform_user_id = %s",
                                    (self.platform, platform_user_id)).fetchone()
            self.own[platform_user_id] = row and row[0]
        return self.own[platform_user_id]

    def _link(self, platform_user_id: str, person_id: int, username: str | None) -> None:
        self.conn.execute(
            """INSERT INTO handles (person_id, platform, platform_user_id, username) VALUES (%s, %s, %s, %s)
               ON CONFLICT (platform, platform_user_id) DO NOTHING""",
            (person_id, self.platform, platform_user_id, username),
        )
        self.cache[platform_user_id] = person_id

    def known(self, platform_user_id: str | None) -> int | None:
        """The person with this id, if there is one already."""
        if not platform_user_id:
            return None
        if platform_user_id in self.cache:
            return self.cache[platform_user_id]
        if platform_user_id == self.me_platform_id:
            return self.me_person_id
        # A forgotten person keeps a hashed handle, so their id maps to the tombstone, also where they came back while its key was gone
        # (#596). An id that is yours beside that is one you gave yourself, and counts; a name from an HTML export never is
        # (telegram_html._owner)
        row = self.conn.execute(
            """SELECT person_id FROM handles WHERE platform = %(w)s AND platform_user_id = ANY(%(i)s)
               ORDER BY platform_user_id = %(u)s AND (person_id <> %(me)s OR %(n)s), platform_user_id <> %(u)s LIMIT 1""",
            {"w": self.platform, "i": [platform_user_id, suppression_key(self.platform, platform_user_id)], "u": platform_user_id,
             "me": self.me_person_id, "n": platform_user_id.startswith("name:")}).fetchone()
        if row:
            self.cache[platform_user_id] = row[0]
            return row[0]
        return None

    def resolve(self, platform_user_id: str | None, name: str | None) -> int | None:
        """The person with this id, who is added when there is none: only for a chat that is stored."""
        found = self.known(platform_user_id)
        if found is not None and name and name.strip() and platform_user_id not in self.named:
            self.named.add(platform_user_id)  # stored when no name was known, as one that was taken for you (not_me.py)
            self.conn.execute("UPDATE persons SET display_name = %s WHERE id = %s AND display_name = %s",
                              (name.strip(), found, f"Unknown {platform_user_id}"))
        if found is not None or not platform_user_id:
            return found
        display = (name or "").strip() or f"Unknown {platform_user_id}"
        pid = self.conn.execute(
            "INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (display,)
        ).fetchone()[0]
        self._link(platform_user_id, pid, None)
        if platform_user_id == self.ask:
            self.asked = own_accounts.ask(self.conn, self.platform, platform_user_id)
        self.added.add(pid)
        return pid


def gone(conn, platform: str, pc: ParsedChat, whose: chat_accounts.Whose | None = None, me: int | None = None) -> str | None:
    """Why nothing of this chat may be stored, not even its title or its person: "deleted" with "Keep it out of future
    imports", or "forgotten", a one-to-one chat (a bot's too) with someone you forgot, and any chat of an account that you
    forgot as a person. None for any other chat."""
    other = pc.counterpart_platform_id or (f"user{pc.platform_chat_id}" if pc.kind == "bot" else None)
    if other and is_forgotten(conn, platform, other) or whose and whose.other and is_forgotten(conn, platform, pc.account):
        return "forgotten"
    # The stub of a forgotten person's chat has a hash in place of the id. Only a one-to-one chat's: Telegram numbers groups
    # on their own, so a group can have the same number. An HTML export's id is no number, and says "group" of a one-to-one
    # chat in which only you wrote.
    ids = [pc.platform_chat_id]
    if pc.kind in ("direct", "bot") or not pc.platform_chat_id.isdecimal():
        ids.append(chat_key(platform, pc.platform_chat_id))
    return chat_accounts.blocked(conn, platform, ids, pc.kind, pc.shared_numbers, whose or chat_accounts.Whose(), me)


def _skip_reason(pc: ParsedChat, c: cfg.Config, excluded_ids: set[str]) -> str | None:
    if chat_accounts.telegram_id(pc.platform_chat_id) in excluded_ids:
        return "excluded"
    if pc.kind == "channel" and not c.get("filters.include_channels"):
        return "channel"
    if pc.kind == "bot" and not c.get("filters.include_bots"):
        return "bot"
    if pc.kind == "saved" and not c.get("filters.include_saved_messages"):
        return "saved_messages"
    limit = int(c.get("filters.group_size_limit") or 50)
    if pc.kind == "group" and pc.member_count is not None and pc.member_count > limit:
        return f"group_size>{limit}"
    return None


# What a chat's member count and its source become when an import meets the chat again: an API count wins over a
# count of distinct senders, and a count only grows while its source stays the same.
_COUNT = """CASE WHEN EXCLUDED.member_count_source = 'api' OR chats.member_count_source <> 'api'
                 THEN GREATEST(EXCLUDED.member_count, CASE WHEN chats.member_count_source = EXCLUDED.member_count_source
                                                           THEN chats.member_count ELSE 0 END)
                 ELSE chats.member_count END"""
_SOURCE = "CASE WHEN chats.member_count_source = 'api' THEN 'api' ELSE EXCLUDED.member_count_source END"
_REASON = "CASE WHEN chats.excluded THEN 'excluded' ELSE EXCLUDED.skipped_reason END"


def upsert_chat(conn, platform: str, pc: ParsedChat, c: cfg.Config, excluded_ids: set[str],
                counterpart_id: int | None, apart: str | None = None) -> tuple[int, str | None]:
    """pc.platform_chat_id: as it is stored here. apart: why it is stored but doesn't count (chat_accounts.APART)."""
    known = conn.execute(
        "SELECT member_count FROM chats WHERE platform = %s AND platform_chat_id = %s AND member_count_source = 'confirmed'",
        (platform, pc.platform_chat_id)).fetchone()
    if known and pc.member_count_source != "api":
        # A size you confirmed stands until Telegram itself gives one (#239): an export's count of senders doesn't
        # replace it, so the group stays in or out as you said.
        pc = replace(pc, member_count=known[0], member_count_source="confirmed")
    reason = _skip_reason(pc, c, excluded_ids) or apart
    limit = int(c.get("filters.group_size_limit") or 50)
    confirm = (pc.kind == "group" and pc.member_count_source == "distinct_senders"
               and pc.member_count is not None and limit * 0.8 <= pc.member_count <= limit)
    row = conn.execute(
        """INSERT INTO chats (platform, platform_chat_id, kind, title, member_count, member_count_at,
                              member_count_source, size_confirm_needed, excluded, skipped_reason,
                              counterpart_person_id, shared_numbers)
           VALUES (%s, %s, %s, %s, %s, now(), %s, %s, %s, %s, %s, %s)
           ON CONFLICT (platform, platform_chat_id) DO UPDATE SET
               title = EXCLUDED.title,
               member_count = {count},
               member_count_at = CASE WHEN chats.member_count IS DISTINCT FROM {count} THEN now()
                                      ELSE chats.member_count_at END,
               member_count_source = {source},
               size_confirm_needed = EXCLUDED.size_confirm_needed,
               excluded = chats.excluded OR EXCLUDED.excluded,
               skipped_reason = {reason},
               counterpart_person_id = COALESCE(chats.counterpart_person_id, EXCLUDED.counterpart_person_id)
           WHERE (chats.title, chats.member_count, chats.member_count_source, chats.size_confirm_needed,
                  chats.excluded, chats.skipped_reason, chats.counterpart_person_id)
                 IS DISTINCT FROM
                 (EXCLUDED.title, {count}, {source}, EXCLUDED.size_confirm_needed,
                  chats.excluded OR EXCLUDED.excluded, {reason},
                  COALESCE(chats.counterpart_person_id, EXCLUDED.counterpart_person_id))
           RETURNING id, skipped_reason""".format(count=_COUNT, source=_SOURCE, reason=_REASON),
        (platform, pc.platform_chat_id, pc.kind, pc.title, pc.member_count, pc.member_count_source,
         confirm, reason == "excluded", reason, counterpart_id, bool(pc.shared_numbers)),
    ).fetchone()
    if row is None:  # nothing changed, so nothing was written: an import calls this for every batch (#161)
        row = conn.execute("SELECT id, skipped_reason FROM chats WHERE platform = %s AND platform_chat_id = %s",
                           (platform, pc.platform_chat_id)).fetchone()
    return row[0], row[1]


@id_key.one_key()
def write_chats(conn, platform: str, source: str, chats: list[ParsedChat], me_platform_id: str | None,
                import_id: int, c: cfg.Config, total: ImportStats | None = None, how: str | None = own_accounts.SURE,
                ask: str | None = None) -> ImportStats:
    """Store what an export or a page of a pull holds, a chat at a time. total: where the counts go, chat by chat as each
    is stored, so that an import that breaks halfway still has those of the chats before it (#404). how and ask: as
    PersonResolver has them."""
    cfg.may_import(c)
    total = ImportStats() if total is None else total
    chat_store.hold_people(conn)  # first: what follows can change rows that a Forget changes too
    id_key.check(conn)  # or it would bring them back (#596)
    claim = bool(me_platform_id) and people_merge.to_claim(conn, platform, me_platform_id, db.me_person_id(conn))
    if claim:  # once at most for an account. Not beside another import, which is waited for
        conn.commit()
        chat_store.hold_people(conn, alone=True)
        chat_store.hold_words(conn)
    me_pid = db.ensure_me(conn, c)
    resolver = PersonResolver(conn, platform, me_platform_id, me_pid, how, ask, claim)
    _keep_asked(conn, import_id, resolver.asked, total)
    conn.commit()  # it can change many rows, when you were someone else before: none is held while a chat is waited for
    excluded_chat_ids = {str(x) for x in (c.get("filters.exclude.chats") or [])}
    history_from = c.get("filters.history_from")
    tz = cfg.tz(c)  # history_from is a day in your timezone, as every other date

    def before(m: ParsedMessage) -> bool:
        return bool(history_from) and m.sent_at.astimezone(tz).date().isoformat() < str(history_from)

    known = chat_accounts.is_known(conn, me_pid)

    for pc in chats:
        stats = ImportStats()
        chat_store.hold_people(conn)  # each chat is a transaction: someone can be forgotten between two of them
        id_key.check(conn)  # perhaps the first one, and the key can change too
        forgotten = forgotten_ids(conn)
        resolver.cache.clear()  # or deleted, or merged into someone else, or you said they are you
        chat_store.hold(conn, platform, pc.platform_chat_id)
        chat_store.hold_rows(conn, chat_accounts.with_id(conn, platform, pc.platform_chat_id))  # as the pages do: messages can go from one to another
        other = pc.counterpart_platform_id if pc.kind == "direct" else None
        whose = _whose(conn, resolver, pc, me_pid, known)
        reason = gone(conn, platform, pc, whose, me_pid)
        later = chat_accounts.Later()
        if reason is None:
            place = chat_accounts.place(conn, platform, pc.platform_chat_id, pc.kind, pc.shared_numbers, whose, me_pid,
                                        sent := said(pc.messages, resolver.known), pc.apart, bare=not pc.messages, later=later)
            if place.chat_id is None and place.reason:  # nothing is stored that is neither read nor counted
                reason = _skip_reason(pc, c, excluded_chat_ids) or (
                    chat_accounts.SECOND if place.reason == chat_accounts.SECOND and pc.shared_numbers is False else None)
            elif place.is_theirs and not _skip_reason(pc, c, excluded_chat_ids):
                resolver.resolve(pc.account, pc.account_name)
                place.platform_chat_id, place.reason, changed = chat_accounts.note(
                    conn, place.chat_id, own_accounts.handle(conn, pc.account, platform), me_pid, later=later)
                place.changed += changed
            total.recounted.update(place.changed)
            for cid in place.changed:  # as below, for an import that is stopped
                conn.execute("INSERT INTO import_chats (import_id, chat_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (import_id, cid))
        new = chat_accounts.new_in(conn, platform, pc.platform_chat_id, [(m, resolver.known(m.sender_platform_id)) for m in pc.messages]) \
            if reason is None and place.copy else None
        if new is not None and not new and place.chat_id is None:  # all of it is here
            stats.chats[pc.platform_chat_id] = pc.kind
            stats.messages_seen = len(pc.messages)
            for m in pc.messages:
                stats.saw(m.sent_at)
            total.add(stats)
            _end(conn, import_id, total, later)
            conn.commit()
            continue
        skipped, chat_id = reason, None
        if skipped is None:
            # Someone new is added only once the chat is to be stored (#583)
            counterpart = resolver.known(other)
            chat_id, reason = upsert_chat(conn, platform, replace(pc, platform_chat_id=place.platform_chat_id), c, excluded_chat_ids,
                                          counterpart, place.reason)
            skipped = None if reason in chat_accounts.APART else reason
            if not whose.other and not pc.shared_numbers:
                total.recounted.update(chat_accounts.left_too(conn, chat_id, _skip_reason(pc, c, excluded_chat_ids)))
        if skipped:
            total.skip(pc.platform_chat_id, skipped)
            log.info("skipping a chat (%s): %s", pc.kind, skipped)
            _end(conn, import_id, total, later, chat_id, place.takes_id if chat_id else None)
            conn.commit()
            continue
        if other and counterpart is None:
            conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s AND counterpart_person_id IS NULL",
                         (resolver.resolve(other, pc.counterpart_name or pc.title), chat_id))
        if place.chat_id is None and whose.known:
            resolver.resolve(pc.account, pc.account_name)
            conn.execute("UPDATE chats SET account = %s WHERE id = %s", (own_accounts.handle(conn, pc.account, platform), chat_id))
        elif place.chat_id is None and not pc.shared_numbers and reason != chat_accounts.OTHER:
            conn.execute("UPDATE chats SET mixed = true WHERE id = %s", (chat_id,))  # nothing says whose it is
        if reason == chat_accounts.OTHER:
            stats.someone_elses.add(pc.platform_chat_id)
            if pc.shared_numbers:
                stats.large.add(chat_id)
        if place.unsure:
            stats.unsure.add(pc.platform_chat_id)
        if place.beside:
            stats.beside.add(pc.platform_chat_id)
        others = chat_accounts.move_out(conn, chat_id, sent, source == "api") if whose.known and not pc.shared_numbers else []
        # A number can be another message's, so an edit counts only for one sent at the same moment
        shifts = chat_accounts.same_times(conn, chat_id, sent) if any(m.edited_at for m in pc.messages) else [0]
        stats.chats[pc.platform_chat_id] = pc.kind

        members: dict[int, list[datetime]] = {}
        changed, added, edited = False, [], []
        for m in pc.messages:
            if new is not None and m.platform_message_id not in new:
                stats.messages_seen += 1
                stats.saw(m.sent_at)
                continue
            if before(m):
                stats.left_out["before"] += 1
                stats.history_from = str(history_from)
                continue
            sender = resolver.resolve(m.sender_platform_id, m.sender_name)
            if sender in forgotten:  # their messages in group chats are left out
                stats.left_out["forgotten"] += 1
                continue
            is_me = sender is not None and sender == me_pid
            stats.messages_seen += 1
            stats.saw(m.sent_at)
            row = conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, edited_at,
                                         body, word_count, reply_to_message_id, forwarded, media_type, import_id, sent_as)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (chat_id, platform_message_id) DO UPDATE SET
                       body = EXCLUDED.body, edited_at = EXCLUDED.edited_at, word_count = EXCLUDED.word_count
                   WHERE EXCLUDED.edited_at IS NOT NULL
                     AND (messages.edited_at IS NULL OR EXCLUDED.edited_at > messages.edited_at)
                     AND extract(epoch FROM messages.sent_at - EXCLUDED.sent_at) = ANY(%s::numeric[])
                   RETURNING (xmax = 0) AS inserted""",
                (chat_id, m.platform_message_id, sender, is_me, m.sent_at, m.edited_at, m.body,
                 word_count(m.body) if m.media_type != "service" else 0, m.reply_to, m.forwarded,
                 m.media_type, import_id, resolver.own_handle(m.sender_platform_id) if is_me else None, shifts),
            ).fetchone()
            if row is not None:
                if row[0]:
                    added.append(m.platform_message_id)
                    stats.messages_new += 1
                    if m.media_type and m.media_type != "service":
                        stats.unread[m.media_type] += 1
                else:
                    edited.append(m.platform_message_id)
                    stats.messages_updated += 1
                    _mark_recompute(conn, chat_id, m.platform_message_id)
                stats.changed_chat_ids.add(chat_id)
                changed = True
            if sender is not None and m.media_type != "service":
                span = members.setdefault(sender, [m.sent_at, m.sent_at])
                span[0] = min(span[0], m.sent_at)
                span[1] = max(span[1], m.sent_at)

        for pid, (first, last) in members.items():
            conn.execute(
                """INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (chat_id, person_id) DO UPDATE SET
                     first_seen = LEAST(chat_members.first_seen, EXCLUDED.first_seen),
                     last_seen = GREATEST(chat_members.last_seen, EXCLUDED.last_seen)
                   WHERE EXCLUDED.first_seen < chat_members.first_seen
                      OR EXCLUDED.last_seen > chat_members.last_seen
                      OR chat_members.first_seen IS NULL OR chat_members.last_seen IS NULL""",
                (chat_id, pid, first, last),
            )
        left, here = _end(conn, import_id, total, later, chat_id, place.takes_id, added + edited)
        stats.messages_new -= len(here & set(added))  # they were in a chat from before
        stats.changed_chat_ids.update(others, left)
        if reason is not None:  # it counts no more: all that was read of it has to change
            total.recounted.update(left)
        for cid in others:
            conn.execute("INSERT INTO import_chats (import_id, chat_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (import_id, cid))
        if changed:
            # In the same transaction as the messages, so an import stopped after this commit still knows the chat
            # changed, edits included (recover_interrupted). One row per chat, however many pages or messages.
            conn.execute("INSERT INTO import_chats (import_id, chat_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                         (import_id, chat_id))
        _keep_asked(conn, import_id, resolver.asked, total)
        conn.commit()
        stats.new_people = set(resolver.added)
        total.add(stats)
    total.new_people |= resolver.added
    return total


def _end(conn, import_id: int, total: ImportStats, later: chat_accounts.Later, *chat) -> tuple[set[int], set[str]]:
    """chat_accounts.at_the_end, and note what changed by it, as for an import that is stopped."""
    left, counted, here = chat_accounts.at_the_end(conn, later, *(chat or (None, None)))
    total.recounted.update(counted)
    for cid in left:
        conn.execute("INSERT INTO import_chats (import_id, chat_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (import_id, cid))
    return left, here


def said(messages: list[ParsedMessage], known) -> chat_accounts.Sent:
    """What an import says of its messages, to tell them from others with their numbers. known: the person with a platform id, if
    there is one already."""
    people = {i: known(i) or 0 for i in {m.sender_platform_id for m in messages} if i}  # each once, also those who aren't here yet
    return {m.platform_message_id: chat_accounts.Said(
        m.sent_at if m.timed or m.media_type == "service" else None, people.get(m.sender_platform_id), m.body, m.edited_at,
        m.media_type == "service")
        for m in messages}


def _whose(conn, resolver: PersonResolver, pc: ParsedChat, me_pid: int, known: bool) -> chat_accounts.Whose:
    """Whose chat this is. known: tealeaves knows an account or a name of yours. Without one, nobody is taken for someone
    else, unless you said so or the import's page asks. Nor is the account that the import has as yours."""
    if pc.account is None:
        return chat_accounts.Whose()
    person = resolver.known(pc.account)
    handle, said = conn.execute("""SELECT id, yours IN ('ask', 'no') FROM handles WHERE platform = %s AND platform_user_id = %s""",
                                (resolver.platform, pc.account)).fetchone() or (None, False)
    yours = person == me_pid
    return chat_accounts.Whose(handle, True, yours, pc.account.startswith("name:"),
                               not yours and pc.account != resolver.me_platform_id
                               and bool(known or said or person is None and pc.account == resolver.ask))


def _keep_asked(conn, import_id: int, asked: int | None, total: ImportStats) -> None:
    """Store with the import whom it asks about as soon as that is known, so that one that is stopped says it too (#550)."""
    if asked is not None and asked != total.asked:
        conn.execute("UPDATE imports SET report = coalesce(report, '{}') || %s WHERE id = %s",
                     (Jsonb({"asked": asked, "asked_in_group": total.asked_in_group}), import_id))
    total.asked = asked


def _mark_recompute(conn, chat_id: int, platform_message_id: str) -> None:
    """A message whose text was edited loses its scores until it is scored again, for which the database queued it. An edit
    that left the text as it was, such as one of a link's preview, keeps them: nothing would score it again (#599). The
    session it sits in gets a new content hash when sessions are rebuilt, which makes its summary rerun and the older
    finding superseded."""
    conn.execute(
        """DELETE FROM message_scores WHERE message_id = (
             SELECT id FROM messages m WHERE chat_id = %s AND platform_message_id = %s
               AND (body IS NULL OR EXISTS (SELECT 1 FROM message_rescore q WHERE q.message_id = m.id)))""",
        (chat_id, platform_message_id),
    )


def queue_post_import(conn, import_id: int, stats: ImportStats) -> None:
    if stats.recounted:  # as when you keep a chat out or let it in
        chat_store.requeue(conn, sorted(stats.recounted), classify=True)
    if not (changed := stats.changed_chat_ids | stats.recounted):
        return
    jobs.enqueue(conn, "post_import", {"import_id": import_id, "chat_ids": sorted(changed)},
                 priority=10)


WAITS = "Stopped, because tealeaves can't tell who you forgot. It waits, and is read from its start once that is possible again."


def fail_import(conn, import_id: int, stats: ImportStats, error: Exception) -> None:
    """Close an upload that broke: the chats stored before that stay, so they count and are analysed, as after a pull
    that failed (#483). Never raises for the queueing, so that the caller's own error is the one reported."""
    conn.rollback()
    finish_import(conn, import_id, stats if stats.chats or stats.skipped else None, "failed",
                  WAITS if isinstance(error, id_key.CantTell) else repr(error)[:2000])
    try:
        with conn.transaction():  # a savepoint: the failure stays recorded when the queueing doesn't work
            queue_post_import(conn, import_id, stats)
    except Exception as e:
        log.error("could not queue the analysis of what import %s stored: %s\n%s", import_id, logs.what(e),
                  logs.where(e))
    conn.commit()


def recover_interrupted(conn) -> list[dict]:
    """Close imports a stopped importer left running, and queue their post-import work.

    An import queues post_import (sessions, scores, rollups, summaries) only when it ends, and an import
    that raises still does. A container restart, an OOM kill or a reboot ends it without either, so the
    messages it stored are never analysed: the next pull re-reads only the recent past. All imports run
    in the importer, one at a time, so when it starts any import still marked running was interrupted.

    Its chats are those it recorded in import_chats, which covers chats whose only change was an edit: an edited
    message keeps the import_id of the import that first stored it (#277). Chats holding messages it stored are
    added too, for an import interrupted by a version from before import_chats.
    """
    out = []
    chat_store.hold_people(conn)  # before the rows of the imports, which a Forget changes too
    for (iid,) in conn.execute("SELECT id FROM imports WHERE status = 'running' ORDER BY id").fetchall():
        chat_ids = sorted(r[0] for r in conn.execute(
            """SELECT chat_id FROM import_chats WHERE import_id = %(i)s
               UNION SELECT DISTINCT chat_id FROM messages WHERE import_id = %(i)s""", {"i": iid}))
        stored = conn.execute("SELECT count(*) FROM messages WHERE import_id = %s", (iid,)).fetchone()[0]
        conn.execute(
            """UPDATE imports SET status = 'failed', finished_at = now(), messages_new = %s, current_chat = NULL,
                      error = 'interrupted: the importer stopped before this import finished'
               WHERE id = %s""", (stored, iid))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (now(), 'import', %s)",
                     (f"interrupted: {stored} new messages kept",))
        if chat_ids:
            jobs.enqueue(conn, "post_import", {"import_id": iid, "chat_ids": chat_ids}, priority=10)
        conn.execute("DELETE FROM import_chats WHERE import_id = %s", (iid,))
        out.append({"import_id": iid, "messages": stored, "chats": len(chat_ids)})
    return out


def start_import(conn, platform: str, source: str, file_name: str | None, file_hash: str | None) -> int:
    return conn.execute(
        "INSERT INTO imports (platform, source, file_name, file_hash) VALUES (%s, %s, %s, %s) RETURNING id",
        (platform, source, file_name, file_hash),
    ).fetchone()[0]


def _guess_now(conn, import_id: int, guess: dict) -> dict | None:
    """owner_guess as it may be stored now. What is stored with the import already goes first, as a Forget or a chat's delete
    has taken out of that what may not stay. The name goes when its chat was deleted or a person of it was forgotten, as
    nothing of that chat is kept, and a forgotten person's id is hashed. None while it can't be told who was forgotten."""
    cid, kind = guess["chat"], guess["kind"]
    chat_store.hold_people(conn)  # before the import's row, which both change too
    chat_store.hold(conn, "telegram", cid)
    if id_key.trouble(conn) is not None:
        return None
    guess = conn.execute("SELECT report->'owner_guess' FROM imports WHERE id = %s", (import_id,)).fetchone()[0] or guess
    chat = ParsedChat(cid, kind, None, None, "distinct_senders", f"user{cid}" if kind == "direct" else None)
    why, theirs = gone(conn, "telegram", chat), is_forgotten(conn, "telegram", guess["id"])
    if why or theirs:
        guess = {k: v for k, v in guess.items() if k != "name"}
    if why == "forgotten":
        guess["chat"] = chat_key("telegram", cid)
    if theirs and not guess["id"].startswith(PREFIX):
        guess["id"] = suppression_key("telegram", guess["id"])
    return guess


def keep_guess(conn, import_id: int, guess: dict) -> None:
    """Store owner_guess before anything of the import, so that one that is killed still says that it was a guess (#586).
    In a transaction of its own: a Forget changes the same row, and write_chats waits for a Forget."""
    conn.commit()
    if guess := _guess_now(conn, import_id, guess):
        conn.execute("UPDATE imports SET report = %s WHERE id = %s", (Jsonb({"owner_guess": guess}), import_id))
    conn.commit()


def finish_import(conn, import_id: int, stats: ImportStats | None, status: str, error: str | None = None) -> None:
    s = stats or ImportStats()
    chat_store.hold_people(conn)  # before the import's row, which a Forget changes too
    if s.owner_guess:
        s = replace(s, owner_guess=_guess_now(conn, import_id, s.owner_guess))
    conn.execute(
        """UPDATE imports SET finished_at = now(), messages_new = %s, messages_seen = %s, messages_updated = %s,
                  chats_skipped = %s, status = %s, error = %s, report = coalesce(%s, report) WHERE id = %s""",
        (s.messages_new, s.messages_seen, s.messages_updated, s.chats_skipped, status, error,
         Jsonb(s.report(conn)) if stats else None, import_id),
    )
    # Its post-import work goes by stats.changed_chat_ids (queue_post_import), so the record kept for recovery goes.
    conn.execute("DELETE FROM import_chats WHERE import_id = %s", (import_id,))
    conn.execute(
        "INSERT INTO annotations (at, kind, text) VALUES (now(), 'import', %s)",
        (f"{status}: {s.messages_new} new, {s.messages_updated} edited",),
    )
