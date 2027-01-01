"""Telegram Desktop export (Settings > Advanced > Export Telegram data, machine-readable JSON).

Accepts a full-account export (result.json with personal_information and chats.list) or a single-chat
export (result.json that is one chat object).

While tealeaves doesn't know you, a full export says who you are with its account information, and an export of a one-to-one
chat by its senders: the one who isn't the chat is taken as you, and the import's page names them. A group by itself doesn't
tell, and nobody is guessed: the page says so. Once you are known, no export makes someone else you: where one may be from
another account of yours, the import's page asks (own_accounts.py), and until you answer its sender is someone else.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


from .. import chats as chat_store
from .. import config as cfg, own_accounts, who_sent
from ..privacy import id_key, own_names
from ..privacy.forget import is_forgotten, suppression_key
from .common import (ImportStats, ParsedChat, ParsedMessage, fail_import, finish_import, keep_guess, queue_post_import,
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
SHARED_NUMBERS = {"private_group": False, "private_supergroup": True, "public_supergroup": True,
                  "private_channel": True, "public_channel": True}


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
        shared_numbers=SHARED_NUMBERS.get(chat.get("type", "")),
        messages=msgs,
    )


def account_id(data: dict) -> str | None:
    """Whose export it is, as its account information says."""
    info = data.get("personal_information")
    return f"user{info['user_id']}" if info and info.get("user_id") else None


def parse_export(data: dict, tz: ZoneInfo, configured_me_id: str | None) -> tuple[list[ParsedChat], str | None]:
    if me_id := account_id(data):
        pass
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


@dataclass
class Owner:
    """Who you are in an export, as far as it can be told."""
    id: str | None = None
    how: str | None = None                # by what the id is known to be yours (own_accounts.HOW); None: it was yours before
    told_by: ParsedChat | None = None     # the chat it was guessed from
    apart: bool = False                   # the chats show which sender is you, but an earlier import stored them as someone else
    ask: str | None = None                # a sender who may be you: the import's page asks
    forgotten: bool = False               # the export's account is one you forgot as a person


def _with_you(chat: ParsedChat, ids: set[str], names: set[str]) -> bool:
    """Whether a one-to-one chat is with you, so that its other sender is your contact. names: what you are called, while no
    id of yours is known. A contact can share your name, so it is no chat with you when you wrote in it."""
    if chat.kind == "saved" or f"user{chat.platform_chat_id}" in ids:
        return chat.kind != "saved"
    return own_accounts.folded(chat.title) in names and not any(
        own_accounts.folded(m.sender_name) in names for m in chat.messages if m.sender_platform_id != chat.counterpart_platform_id)


def _say_whose(chats: list[ParsedChat], said: str | None, name: str | None) -> None:
    """Note on each chat whose account it is from: the export's own, or the sender its one-to-one chats show (#668)."""
    found = None if said else one_to_one_owner(chats)
    for ch in chats:
        own = found or (None if said else one_to_one_owner([ch]))
        ch.account = said or (own and own[0])
        ch.account_name = name if said else own and next(
            (m.sender_name for c in (own[1], ch) for m in c.messages if m.sender_platform_id == own[0] and m.sender_name), None)


def _known_owner(conn, c: cfg.Config, chats: list[ParsedChat], said: str | None) -> Owner | None:
    """Who you are where tealeaves knows you already, or None. No other account becomes yours by its export then: it is
    asked about, whether the account information names it (said) or its one-to-one chats show it (#550)."""
    sure, stored = own_accounts.sure_ids(conn, c), own_accounts.handles(conn)
    if not sure and not stored:
        return None
    ids = sure | {uid for uid in stored if uid.startswith("user")}
    if said in ids:
        return Owner(said, own_accounts.SURE if said in sure else own_accounts.EXPORT)
    if (typed := own_accounts.typed_id(c)) is not None:
        me = typed
    else:  # ids also counts you as a member of a group where you didn't write
        me = min(ids & {m.sender_platform_id for ch in chats for m in ch.messages} or ids, default=None)
    asked = said
    if asked is None:
        found = one_to_one_owner([ch for ch in chats if not _with_you(ch, ids, set() if ids else own_accounts.names(conn, c))])
        asked = found[0] if found and found[0] not in ids else None
    return Owner(me, own_accounts.SURE if me in sure else None, ask=asked,
                 forgotten=me is None and said is not None and is_forgotten(conn, "telegram", said))


def _first_owner(conn, chats: list[ParsedChat], said: str | None) -> Owner:
    """Who you are where tealeaves knows nobody yet: the export's account, or else the sender its one-to-one chats show. A
    sender whom an earlier import stored as another person is left as they are: only an export or a setting that names you
    may join two people into one, and the page asks first where something you added hangs on that person. Someone you said isn't
    you isn't taken, and the import's page says so, nor is someone you forgot. Where the name is all that says it may be someone
    you forgot, as an HTML export has no ids, the page asks."""
    uid, chat = (said, None) if said is not None else one_to_one_owner(chats) or (None, None)
    if uid is None or own_accounts.refused(conn, uid):
        return Owner(ask=uid)
    if said is not None:
        if is_forgotten(conn, "telegram", said):
            return Owner(forgotten=True)
        return Owner(ask=said) if own_accounts.has_yours_on_it(conn, said) or _name_forgotten(conn, chats, said) or _name_refused(conn, chats, said) else Owner(said, own_accounts.EXPORT)
    taken = {r[0] for r in conn.execute(
        "SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND platform_user_id = ANY(%s)",
        ([uid, suppression_key("telegram", uid)],))}
    if taken:
        return Owner(apart=uid in taken)
    return Owner(ask=uid) if _name_forgotten(conn, chats, uid) or _name_refused(conn, chats, uid) else Owner(uid, own_accounts.GUESS, chat)


def _name_forgotten(conn, chats: list[ParsedChat], uid: str) -> bool:
    """Whether this sender has a name here that you forgot someone by, whom only HTML exports had."""
    return any(is_forgotten(conn, "telegram", f"name:{n}") for n in _called_there(chats, uid))


def _name_refused(conn, chats: list[ParsedChat], uid: str) -> bool:
    """Whether this sender has the name of someone you said isn't you, whom only HTML exports had."""
    return own_accounts.may_be_refused(conn, {*_called_there(chats, uid), own_names.of_account(conn, uid)})


def _called_there(chats: list[ParsedChat], uid: str) -> set[str]:
    return {" ".join(m.sender_name.split()) for ch in chats for m in ch.messages if m.sender_platform_id == uid and m.sender_name}


def parsed(path: Path, c: cfg.Config) -> list[ParsedChat]:
    """The chats of an export, with whose account each is from, for reading it again (who_sent.py)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    chats, _ = parse_export(data, cfg.tz(c), c.get("me.telegram_user_id"))
    _say_whose(chats, account_id(data), None)
    return chats


def import_file(conn, path: Path, c: cfg.Config) -> dict:
    id_key.check(conn)
    fh = file_sha256(path)
    dup = conn.execute(
        "SELECT id FROM imports WHERE file_hash = %s AND status = 'done' LIMIT 1", (fh,)
    ).fetchone()
    if dup:
        with open(path, "rb") as f:  # an import before 0.13.0 didn't keep your name (#548)
            own_names.keep_from_known_export(conn, account_information(f))
        conn.commit()
        if who_sent.any_unknown(conn) and (found := who_sent.read(conn, parsed(path, c))):
            log.info("this export was read again (import %s): it says who sent %d older messages of yours", dup[0], found)
            return {"import_id": dup[0], "status": "read again", "messages_new": 0}
        iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
        finish_import(conn, iid, None, "duplicate", f"same file as import {dup[0]}")
        conn.commit()
        log.info("this export was already imported (import %s); nothing to do", dup[0])
        return {"import_id": iid, "status": "duplicate", "messages_new": 0}

    iid = start_import(conn, "telegram", "desktop_json", path.name, fh)
    conn.commit()
    stats = ImportStats()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        said = account_id(data)
        chat_store.hold_people(conn)  # so that nobody is forgotten between the two
        id_key.check(conn)
        own_names.keep_from_export(conn, data.get("personal_information"), sure=said in own_accounts.sure_ids(conn, c))
        conn.commit()  # before write_chats, which waits for a Forget: that can wait for these names
        tz = cfg.tz(c)
        chats, counted = parse_export(data, tz, c.get("me.telegram_user_id"))
        you = _known_owner(conn, c, chats, said) or _first_owner(conn, chats, said)
        if counted is None and you.id:  # read again: a group's member count includes you
            chats, _ = parse_export(data, tz, you.id)
        if you.id is None:
            log.warning("no account owner id in the export and me.telegram_user_id not set: "
                        "your own messages cannot be told apart")
        info = data.get("personal_information") or {}
        _say_whose(chats, said, own_names.full_name(info.get("first_name"), info.get("last_name")))
        if told_by := you.told_by:  # kept with the import, so that its page can say who was taken as you
            name = next((m.sender_name for m in told_by.messages if m.sender_platform_id == you.id and m.sender_name), None)
            stats.owner_guess = {"id": you.id, "name": name, "chat": told_by.platform_chat_id, "kind": told_by.kind}
            keep_guess(conn, iid, stats.owner_guess)
        write_chats(conn, "telegram", "desktop_json", chats, you.id, iid, c, stats, you.how, you.ask)
        read = [ch for ch in chats if ch.platform_chat_id in stats.chats]
        if you.forgotten:
            stats.owner = "forgotten"
        elif you.apart and read:
            stats.owner = "apart"
        elif you.id is None and stats.asked is None and any(m.sender_platform_id not in (None, ch.counterpart_platform_id)
                                   for ch in read for m in ch.messages):
            stats.owner = "unknown"  # someone here may be you
        finish_import(conn, iid, stats, "done")
        queue_post_import(conn, iid, stats)
        conn.commit()
        who_sent.after_an_import(conn, chats)
        return {"import_id": iid, "status": "done", "messages_new": stats.messages_new,
                "messages_updated": stats.messages_updated, "messages_seen": stats.messages_seen,
                "chats_skipped": stats.chats_skipped}
    except Exception as e:  # record the failure, then re-raise
        fail_import(conn, iid, stats, e)
        raise
