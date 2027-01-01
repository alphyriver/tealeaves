"""Telegram Desktop HTML exports (Export chat history, format: HTML).

Each chat is a folder of pages: messages.html, messages2.html, ... A single-chat export is one such
folder; a full-account export has one per chat under chats/. Prefer the machine-readable JSON format
when you can: an HTML export carries the real Telegram message ids, but not the ids of chats or people,
only their display names. So:

- chats are keyed by title (platform id "html-<hash of the title>"), and people by display name
  (sender id "name:<display name>"). An HTML import therefore dedupes against later HTML imports of
  the same chat, but not against JSON exports or the Telegram API pull, which use real ids.
- a chat whose title is one of exactly one or two sender names is a direct chat with that person, and
  the other name is you while tealeaves doesn't know you. After that only a name of yours is, and the import's page asks
  about any other (own_accounts.py). In group chats your name comes from those direct chats or, failing that, from
  me.names in the settings.
- message edits are not in HTML exports, so edited_at stays empty.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from .. import config as cfg, db, own_accounts, who_sent
from ..privacy import id_key
from ..privacy.forget import is_forgotten
from .common import (ImportStats, ParsedChat, ParsedMessage, fail_import, finish_import, queue_post_import,
                     start_import, write_chats)

log = logging.getLogger(__name__)

PAGE = re.compile(r"^messages(\d*)\.html$")
DATE_TITLE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2}):(\d{2})(?: UTC([+-])(\d{2}):(\d{2}))?")
GO_TO = re.compile(r"#go_to_message(\d+)")
MESSAGE_ID = re.compile(r"^message(-?\d+)$")
MEDIA_CLASSES = {  # class on the media link or block -> media_type, as the JSON export names them
    "photo_wrap": "photo", "media_photo": "photo",
    "sticker_wrap": "sticker",
    "video_file_wrap": "video_file", "media_video": "video_message",
    "animated_wrap": "animation",
    "media_voice_message": "voice_message",
    "media_audio_file": "audio_file",
    "media_file": "file",
    "media_contact": "contact",
    "media_location": "location", "media_live_location": "location",
    "media_poll": "poll", "poll": "poll",
}


def page_order(path: Path) -> int:
    m = PAGE.match(path.name)
    return int(m.group(1) or 1) if m else 0


def chat_dirs(root: Path) -> list[Path]:
    """Every folder under root that holds messages.html pages, root included."""
    dirs = {p.parent for p in root.rglob("messages*.html") if PAGE.match(p.name)}
    return sorted(dirs)


def parse_date_title(title: str, tz: ZoneInfo) -> datetime | None:
    m = DATE_TITLE.search(title or "")
    if not m:
        return None
    d, mo, y, h, mi, s = (int(x) for x in m.groups()[:6])
    if m.group(7):
        off = timedelta(hours=int(m.group(8)), minutes=int(m.group(9)))
        zone = timezone(off if m.group(7) == "+" else -off)
    else:
        zone = tz
    return datetime(y, mo, d, h, mi, s, tzinfo=zone)


def _norm(name: str) -> str:
    return " ".join(name.split())


class _Msg:
    __slots__ = ("id", "service", "joined", "sender", "date", "text", "reply_to", "forwarded", "media")

    def __init__(self, mid: int, service: bool, joined: bool):
        self.id, self.service, self.joined = mid, service, joined
        self.sender: str | None = None
        self.date: datetime | None = None
        self.text: list[str] = []
        self.reply_to: str | None = None
        self.forwarded = False
        self.media: str | None = None


class _ChatParser(HTMLParser):
    """Parses the pages of one chat, in order. Keeps the last sender across pages for joined messages."""

    def __init__(self, tz: ZoneInfo):
        super().__init__(convert_charrefs=True)
        self.tz = tz
        self.title_parts: list[str] = []
        self.title: str | None = None
        self.messages: list[_Msg] = []
        self._last_sender: str | None = None
        self._reset_page()

    def _reset_page(self) -> None:
        self._stack: list[set[str]] = []   # classes of each open div
        self._msg: _Msg | None = None
        self._msg_depth = 0
        self._in_title = False
        self._title_depth = 0
        self._name_parts: list[str] | None = None
        self._name_depth = 0
        self._span_in_name = 0

    def feed_page(self, html: str) -> None:
        self._reset_page()
        self.feed(html)
        self.close()
        if self.title is None and self.title_parts:
            self.title = _norm("".join(self.title_parts)) or None

    def _inside(self, cls: str) -> bool:
        return any(cls in s for s in self._stack[self._msg_depth:])

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        if tag == "br":
            if self._msg and self._inside("text"):
                self._msg.text.append("\n")
            return
        if tag == "span" and self._name_parts is not None:
            self._span_in_name += 1
        if tag == "a" and self._msg:
            href = a.get("href") or ""
            if self._inside("reply_to") and (m := GO_TO.search(href)):
                self._msg.reply_to = m.group(1)
            self._media(classes)
        if tag != "div":
            return
        self._stack.append(classes)
        depth = len(self._stack)
        if "page_header" in classes and self.title is None:
            self._title_depth = -depth  # the title is the bold text inside the header
        elif self._title_depth < 0 and {"text", "bold"} <= classes:
            self._in_title, self._title_depth = True, depth
        if "message" in classes and (m := MESSAGE_ID.match(a.get("id") or "")):
            self._msg = _Msg(int(m.group(1)), "service" in classes, "joined" in classes)
            self._msg_depth = depth
            return
        if not self._msg:
            return
        forwarded = self._inside("forwarded")
        if "forwarded" in classes:
            self._msg.forwarded = True
        if {"date", "details"} <= classes and self._msg.date is None and not forwarded:
            self._msg.date = parse_date_title(a.get("title") or "", self.tz)
        if "from_name" in classes and not forwarded and self._msg.sender is None:
            self._name_parts, self._name_depth, self._span_in_name = [], depth, 0
        self._media(classes)

    def _media(self, classes: set[str]) -> None:
        if self._msg and self._msg.media is None:
            for c in classes:
                if c in MEDIA_CLASSES:
                    self._msg.media = MEDIA_CLASSES[c]
                    return

    def handle_endtag(self, tag):
        if tag == "span" and self._name_parts is not None and self._span_in_name:
            self._span_in_name -= 1
            return
        if tag != "div" or not self._stack:
            return
        depth = len(self._stack)
        if self._in_title and depth == self._title_depth:
            self._in_title, self._title_depth = False, 0
            self.title = _norm("".join(self.title_parts)) or None
        elif self._title_depth < 0 and depth == -self._title_depth:
            self._title_depth = 0
        if self._name_parts is not None and depth == self._name_depth:
            name = _norm("".join(self._name_parts))
            if self._msg and name:
                self._msg.sender = name
            self._name_parts = None
        if self._msg and depth == self._msg_depth:
            self._finish()
        self._stack.pop()

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        if self._name_parts is not None and not self._span_in_name:
            self._name_parts.append(data)
        elif self._msg and self._inside("text") and not self._inside("reply_to"):
            self._msg.text.append(data)
        elif self._msg and self._msg.service and self._inside("details") and self._msg.id > 0:
            self._msg.text.append(data)

    def _finish(self) -> None:
        m, self._msg, self._msg_depth = self._msg, None, 0
        if m.id <= 0 or (m.date is None and not m.service):
            return  # negative ids are the date dividers between days
        if m.service:
            m.media = "service"
        elif m.sender is None and m.joined:
            m.sender = self._last_sender
        if not m.service and m.sender:
            self._last_sender = m.sender
        self.messages.append(m)


def title_hash(title: str) -> str:
    return "html-" + hashlib.sha256(title.casefold().encode()).hexdigest()[:16]


def parse_chat_dir(folder: Path, tz: ZoneInfo) -> tuple[ParsedChat, str | None]:
    """Parse one chat folder. Returns the chat and, for a direct chat, your display name (else None)."""
    p = _ChatParser(tz)
    for page in sorted((x for x in folder.iterdir() if PAGE.match(x.name)), key=page_order):
        p.feed_page(page.read_text(encoding="utf-8"))
    title = p.title or folder.name
    names = Counter(m.sender for m in p.messages if m.sender and not m.service)
    kind = "direct" if title in names and len(names) <= 2 else "group"
    me_name = next((n for n in names if n != title), None) if kind == "direct" else None
    last_date = None
    msgs = []
    for m in p.messages:
        sent = m.date or last_date
        if sent is None:
            continue
        last_date = sent
        body = "".join(m.text).strip() or None
        msgs.append(ParsedMessage(
            platform_message_id=str(m.id), sent_at=sent,
            sender_platform_id=f"name:{m.sender}" if m.sender else None, sender_name=m.sender,
            body=body, edited_at=None, reply_to=m.reply_to, forwarded=m.forwarded, media_type=m.media, timed=m.date is not None))
    chat = ParsedChat(
        platform_chat_id=title_hash(title), kind=kind, title=title,
        member_count=len(names) if kind == "group" else None, member_count_source="distinct_senders",
        counterpart_platform_id=f"name:{title}" if kind == "direct" else None,
        counterpart_name=title if kind == "direct" else None, messages=msgs)
    return chat, me_name


def parse_html_export(root: Path, tz: ZoneInfo) -> tuple[list[ParsedChat], list[tuple[str, str]]]:
    """Parse every chat folder under root. Returns the chats, and for each direct chat its title and the name of the other
    sender, who may be you."""
    folders = chat_dirs(root)
    if not folders:
        raise ValueError("not a Telegram Desktop HTML export: no messages.html found")
    chats, others = [], []
    for f in folders:
        chat, me_name = parse_chat_dir(f, tz)
        chats.append(chat)
        if me_name:
            others.append((chat.title, me_name))
            chat.account, chat.account_name = f"name:{me_name}", me_name
    return chats, others


def _owner(conn, c: cfg.Config, chats: list[ParsedChat], others: list[tuple[str, str]]
           ) -> tuple[str | None, str | None, str | None, bool, bool]:
    """(your sender id, by what it is known to be yours, the sender id to ask about), each None where there is none,
    whether the one to ask about only wrote somewhere in it, such as in a group, so that the export needn't be theirs, and
    whether nobody is you or asked about because of someone you forgot. A name of yours in the place of
    the other sender of a direct chat is you, also when the contact shares one. Someone else there is taken as you only while
    tealeaves knows nobody; after that the import's page asks (#550), but for a chat with you: there that sender is your
    contact. A name that an earlier import stored as another person's is never taken, as a contact can have your name: the
    page asks about it. The name of someone you forgot is neither taken nor asked about, also when it is one of yours: a
    question would store them again, and Forget promised that nothing of them comes back."""
    names, typed = own_accounts.names(conn, c), [_norm(n) for n in c.get("me.names") or []]

    def refused(name: str) -> bool:
        return own_accounts.refused(conn, f"name:{name}")

    def theirs(name: str) -> bool:
        return own_accounts.someone_elses(conn, f"name:{name}")

    def forgotten(name: str) -> bool:
        return is_forgotten(conn, "telegram", f"name:{name}")

    ours = [n for n, _ in Counter(n for _, n in others).most_common() if own_accounts.folded(n) in names
            and not refused(n) and not forgotten(n)]
    if mine := next((n for n in ours if not theirs(n)), None):
        return f"name:{mine}", own_accounts.SURE if mine in typed else own_accounts.GUESS, None, False, False
    knows = own_accounts.sure_ids(conn, c) or own_accounts.handles(conn)
    votes = Counter(n for title, n in others if not (knows and own_accounts.folded(title) in names))
    top = next(iter(ours), None) or next((n for n, _ in votes.most_common(1)), None)
    if top is not None and forgotten(top):
        top = None
    if top and not knows and not refused(top) and not theirs(top) and not own_accounts.may_be_refused(conn, [top]):
        return f"name:{top}", own_accounts.GUESS, None, False, False
    seen = {m.sender_name for ch in chats for m in ch.messages if m.sender_name} - {ch.title for ch in chats if ch.kind == "direct"}
    as_typed = {own_accounts.folded(n) for n in typed}
    gone = any(forgotten(n) for n in {n for _, n in others} | {n for n in seen if own_accounts.folded(n) in as_typed})
    spoke = [n for n in typed if n in seen and not refused(n) and not forgotten(n)]
    me = next((f"name:{n}" for n in spoke if not theirs(n)), None)
    wrote = None if top or me else next(iter(spoke), None)
    return me, me and own_accounts.SURE, (top or wrote) and f"name:{top or wrote}", wrote is not None, \
        gone and not (me or top or wrote)


def export_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("messages*.html") if PAGE.match(p.name)):
        h.update(str(f.relative_to(root)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def _may_be_you(conn, chats: list[ParsedChat]) -> bool:
    """Whether some sender in these chats may be you without tealeaves knowing: someone other than a one-to-one chat's
    other side wrote, and no name there is one already stored as yours. A name is all an HTML export has, and two people
    can share one, so no other name is ever taken for yours."""
    senders = {m.sender_platform_id for ch in chats for m in ch.messages
               if m.sender_platform_id not in (None, ch.counterpart_platform_id)}
    mine = {r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND person_id = %s",
                                       (db.me_person_id(conn),))}
    return bool(senders) and not senders & mine


def parsed(root: Path, c: cfg.Config) -> list[ParsedChat]:
    """The chats of an export, with whose account each is from, for reading it again (who_sent.py)."""
    chats, _ = parse_html_export(root, cfg.tz(c))
    _say_whose(chats)
    return chats


def _say_whose(chats: list[ParsedChat]) -> None:
    if len(names := {ch.account for ch in chats if ch.account}) == 1:  # one account's, so its groups are too (#668)
        for ch in chats:
            ch.account = ch.account or next(iter(names))
            ch.account_name = ch.account.removeprefix("name:")


def import_dir(conn, root: Path, c: cfg.Config) -> dict:
    id_key.check(conn)
    fh = export_hash(root)
    dup = conn.execute("SELECT id FROM imports WHERE file_hash = %s AND status = 'done' LIMIT 1", (fh,)).fetchone()
    if dup and who_sent.any_unknown(conn) and (found := who_sent.read(conn, parsed(root, c))):
        log.info("this export was read again (import %s): it says who sent %d older messages of yours", dup[0], found)
        return {"import_id": dup[0], "status": "read again", "messages_new": 0}
    if dup:
        iid = start_import(conn, "telegram", "desktop_html", root.name, fh)
        finish_import(conn, iid, None, "duplicate", f"same export as import {dup[0]}")
        conn.commit()
        return {"import_id": iid, "status": "duplicate", "messages_new": 0}
    iid = start_import(conn, "telegram", "desktop_html", root.name, fh)
    conn.commit()
    stats = ImportStats()
    try:
        tz = cfg.tz(c)
        chats, others = parse_html_export(root, tz)
        me_id, how, ask, stats.asked_in_group, forgotten = _owner(conn, c, chats, others)
        _say_whose(chats)
        if me_id is None and ask is None and not forgotten:
            log.warning("HTML export: could not tell which sender is you; set me.names in the settings")
        write_chats(conn, "telegram", "desktop_html", chats, me_id, iid, c, stats, how, ask)
        if forgotten:
            stats.owner = "forgotten"
        elif me_id is None and stats.asked is None and _may_be_you(conn, [ch for ch in chats if ch.platform_chat_id in stats.chats]):
            stats.owner = "unknown"
        finish_import(conn, iid, stats, "done")
        queue_post_import(conn, iid, stats)
        conn.commit()
        who_sent.after_an_import(conn, chats)
        return {"import_id": iid, "status": "done", "messages_new": stats.messages_new,
                "messages_updated": stats.messages_updated, "messages_seen": stats.messages_seen,
                "chats_skipped": stats.chats_skipped, "owner_known": me_id is not None}
    except Exception as e:
        fail_import(conn, iid, stats, e)
        raise
