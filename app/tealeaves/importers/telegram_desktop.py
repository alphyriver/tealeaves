"""Telegram Desktop export (Settings > Advanced > Export Telegram data, machine-readable JSON).

Accepts a full-account export (result.json with personal_information and chats.list) or a single-chat
export (result.json that is one chat object).
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .. import config as cfg
from .common import ImportStats, ParsedChat, ParsedMessage, finish_import, queue_post_import, start_import, write_chats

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


def import_file(conn, path: Path, c: cfg.Config) -> dict:
    fh = file_sha256(path)
    dup = conn.execute(
        "SELECT id FROM imports WHERE file_hash = %s AND status = 'done' LIMIT 1", (fh,)
    ).fetchone()
    if dup:
        iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
        finish_import(conn, iid, None, "duplicate", f"same file as import {dup[0]}")
        conn.commit()
        log.info("%s was already imported (import %s); nothing to do", path.name, dup[0])
        return {"import_id": iid, "status": "duplicate", "messages_new": 0}

    iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
    conn.commit()
    stats = ImportStats()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        tz = cfg.tz(c)
        chats, me_id = parse_export(data, tz, c.get("me.telegram_user_id"))
        if me_id is None:
            log.warning("no account owner id in the export and me.telegram_user_id not set: "
                        "your own messages cannot be told apart")
        write_chats(conn, "telegram", "desktop_json", chats, me_id, iid, c, stats)
        finish_import(conn, iid, stats, "done")
        queue_post_import(conn, iid, stats)
        conn.commit()
        return {"import_id": iid, "status": "done", "messages_new": stats.messages_new,
                "messages_updated": stats.messages_updated, "messages_seen": stats.messages_seen,
                "chats_skipped": stats.chats_skipped}
    except Exception as e:  # record the failure, then re-raise
        conn.rollback()
        # The chats before the one that failed are stored, so they count
        finish_import(conn, iid, stats if stats.chats or stats.skipped else None, "failed", repr(e)[:2000])
        conn.commit()
        raise
