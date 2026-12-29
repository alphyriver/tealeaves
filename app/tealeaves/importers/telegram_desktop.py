"""Telegram Desktop export (Settings > Advanced > Export Telegram data, machine-readable JSON).

Accepts a full-account export (result.json with personal_information and chats.list) or a single-chat
export (result.json that is one chat object).

Only a full export with its account information says who you are. Without that (and without me.telegram_user_id), an
owner the database already knows is used. Only while it knows none does a one-to-one chat tell: the sender who isn't the
chat is taken as you, and the import's page names them. A group by itself doesn't tell, and nobody is guessed: the
page says so.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .. import config as cfg, db
from ..privacy import own_names
from ..privacy.forget import suppression_key
from .common import (ImportStats, ParsedChat, ParsedMessage, fail_import, finish_import, queue_post_import,
                     start_import, write_chats)

log = logging.getLogger(__name__)

KIND_MAP = {
    "personal_chat": "direct",
    "bot_chat": "bot",
    "saved_messages": "saved",
    "private_group": "group",
    "private_supergroup": "group",
    "public_supergroup": "group",
    "private_channel": "channel",
    "public_channel": "channel",
}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def flatten_text(text, entities=None) -> str:
    """Flatten Telegram's text (string or list of strings and entity dicts) to plain text. Mentions stay."""
    if entities:
        return "".join(e.get("text", "") for e in entities)
    if isinstance(text, str):
        return text
    if isinstance(text, list):
        parts = []
        for t in text:
            parts.append(t if isinstance(t, str) else t.get("text", ""))
        return "".join(parts)
    return ""


def _ts(msg: dict, key: str, tz: ZoneInfo) -> datetime | None:
    unix = msg.get(f"{key}_unixtime")
    if unix:
        return datetime.fromtimestamp(int(unix), tz=timezone.utc)
    val = msg.get(key)
    if not val:
        return None
    # Older exports carry local time of the exporting machine with no offset.
    return datetime.fromisoformat(val).replace(tzinfo=tz)


def _media_type(msg: dict) -> str | None:
    if msg.get("type") == "service":
        return "service"
    if msg.get("media_type"):
        return msg["media_type"]
    if "photo" in msg:
        return "photo"
    if "file" in msg:
        return "file"
    if "poll" in msg:
        return "poll"
    if "location_information" in msg:
        return "location"
    if "contact_information" in msg:
        return "contact"
    return None


def parse_chat(chat: dict, tz: ZoneInfo, me_platform_id: str | None) -> ParsedChat:
    kind = KIND_MAP.get(chat.get("type", ""), "group")
    msgs: list[ParsedMessage] = []
    senders: set[str] = set()
    for m in chat.get("messages", []):
        sent = _ts(m, "date", tz)
        if sent is None:
            continue
        media = _media_type(m)
        sender_id = m.get("from_id") or m.get("actor_id")
        sender_name = m.get("from") if "from" in m else m.get("actor")
        if sender_id and media != "service":
            senders.add(sender_id)
        body = flatten_text(m.get("text"), m.get("text_entities"))
        if media == "service":
            body = m.get("action") or body
        msgs.append(ParsedMessage(
            platform_message_id=str(m["id"]),
            sent_at=sent,
            sender_platform_id=sender_id,
            sender_name=sender_name,
            body=body or None,
            edited_at=_ts(m, "edited", tz),
            reply_to=str(m["reply_to_message_id"]) if m.get("reply_to_message_id") else None,
            forwarded=bool(m.get("forwarded_from")),
            media_type=media,
        ))
    counterpart = None
    if kind == "direct":
        counterpart = f"user{chat['id']}"
    # An export only shows who spoke, so distinct senders undercount members.
    member_count = len(senders | ({me_platform_id} if me_platform_id else set())) if kind == "group" else None
    return ParsedChat(
        platform_chat_id=str(chat.get("id")),
        kind=kind,
        title=chat.get("name"),
        member_count=member_count,
        member_count_source="distinct_senders",
        counterpart_platform_id=counterpart,
        counterpart_name=chat.get("name"),
        messages=msgs,
    )


def parse_export(data: dict, tz: ZoneInfo, configured_me_id: str | None) -> tuple[list[ParsedChat], str | None]:
    me_id = None
    pi = data.get("personal_information")
    if pi and pi.get("user_id"):
        me_id = f"user{pi['user_id']}"
    elif configured_me_id:
        me_id = f"user{configured_me_id}" if not str(configured_me_id).startswith("user") else str(configured_me_id)
    if "chats" in data:
        raw = data["chats"].get("list", [])
    elif "messages" in data:
        raw = [data]
    else:
        raise ValueError("not a Telegram Desktop JSON export: no chats.list or messages")
    return [parse_chat(ch, tz, me_id) for ch in raw], me_id


_ACCOUNT = re.compile(r'"personal_information"\s*:\s*(?=\{)')
_START = 1 << 20  # bytes: Telegram writes the account information first, before the contacts and the chats


def account_information(f) -> dict | None:
    """The account information at the start of a result.json, given as a binary file, without reading the rest."""
    text = f.read(_START).decode("utf-8", errors="ignore")
    if not (found := _ACCOUNT.search(text)):
        return None
    try:
        return json.JSONDecoder().raw_decode(text, found.end())[0]
    except ValueError:
        return None


def one_to_one_owner(chats: list[ParsedChat]) -> tuple[str, ParsedChat] | None:
    """(your id, the chat that shows it) as the one-to-one chats, bots and Saved Messages of an export have it, or None
    where they don't, or don't agree."""
    found: dict[str, ParsedChat] = {}
    for ch in chats:
        if ch.kind not in ("direct", "bot", "saved"):
            continue
        own = f"user{ch.platform_chat_id}"
        # only "user<id>" is compared with the chat's own id: a bare number would make the other side you
        users = {s for m in ch.messages if str(s := m.sender_platform_id).startswith("user")}
        others = users & {own} if ch.kind == "saved" else users - {own}
        if len(others) == 1:
            found.setdefault(others.pop(), ch)
    return found.popitem() if len(found) == 1 else None


def _owner(conn, chats: list[ParsedChat]) -> tuple[str | None, bool, ParsedChat | None]:
    """(your id, apart, the chat it was inferred from) for an export that doesn't say. apart: the chats show which sender
    is you, but an earlier import stored that sender as another person, who is left as they are: only an export or a
    setting that names you may join two people into one."""
    mine = {r[0] for r in conn.execute(
        "SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND person_id = %s "
        "AND platform_user_id LIKE 'user%%'", (db.me_person_id(conn),))}
    if mine:
        # Nothing is inferred then: someone else's export of their own chat looks the same as one from another account of
        # yours. mine also counts you as a member of a group where you didn't write.
        return min(mine & {m.sender_platform_id for ch in chats for m in ch.messages} or mine), False, None
    if (found := one_to_one_owner(chats)) is None:
        return None, False, None
    uid, chat = found
    taken = {r[0] for r in conn.execute(
        "SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND platform_user_id = ANY(%s)",
        ([uid, suppression_key("telegram", uid)],))}
    return (None, uid in taken, None) if taken else (uid, False, chat)


def import_file(conn, path: Path, c: cfg.Config) -> dict:
    fh = file_sha256(path)
    dup = conn.execute(
        "SELECT id FROM imports WHERE file_hash = %s AND status = 'done' LIMIT 1", (fh,)
    ).fetchone()
    if dup:
        iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
        finish_import(conn, iid, None, "duplicate", f"same file as import {dup[0]}")
        with open(path, "rb") as f:  # an import before 0.13.0 didn't keep your name (#548)
            own_names.keep_from_export(conn, account_information(f))
        conn.commit()
        log.info("this export was already imported (import %s); nothing to do", dup[0])
        return {"import_id": iid, "status": "duplicate", "messages_new": 0}

    iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
    conn.commit()
    stats = ImportStats()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        own_names.keep_from_export(conn, data.get("personal_information"))
        conn.commit()  # before write_chats, which waits for a Forget: that can wait for these names
        tz = cfg.tz(c)
        chats, me_id = parse_export(data, tz, c.get("me.telegram_user_id"))
        apart, told_by = False, None
        if me_id is None:
            me_id, apart, told_by = _owner(conn, chats)
            if me_id is not None:  # read again: a group's member count includes you
                chats, me_id = parse_export(data, tz, me_id)
        if me_id is None:
            log.warning("no account owner id in the export and me.telegram_user_id not set: "
                        "your own messages cannot be told apart")
        if told_by:  # kept with the import, so that its page can say who was taken as you
            name = next((m.sender_name for m in told_by.messages if m.sender_platform_id == me_id and m.sender_name), None)
            stats.owner_guess = {"id": me_id, "name": name, "chat": told_by.platform_chat_id, "kind": told_by.kind}
            # stored with the first messages, so that an import that is killed still says it was a guess (#586)
            conn.execute("UPDATE imports SET report = %s WHERE id = %s", (Jsonb({"owner_guess": stats.owner_guess}), iid))
        write_chats(conn, "telegram", "desktop_json", chats, me_id, iid, c, stats)
        read = [ch for ch in chats if ch.platform_chat_id in stats.chats]
        if apart and read:
            stats.owner = "apart"
        elif me_id is None and any(m.sender_platform_id not in (None, ch.counterpart_platform_id)
                                   for ch in read for m in ch.messages):
            stats.owner = "unknown"  # someone here may be you
        finish_import(conn, iid, stats, "done")
        queue_post_import(conn, iid, stats)
        conn.commit()
        return {"import_id": iid, "status": "done", "messages_new": stats.messages_new,
                "messages_updated": stats.messages_updated, "messages_seen": stats.messages_seen,
                "chats_skipped": stats.chats_skipped}
    except Exception as e:  # record the failure, then re-raise
        fail_import(conn, iid, stats, e)
        raise
