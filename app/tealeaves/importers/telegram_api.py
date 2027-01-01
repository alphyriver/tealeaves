"""Optional nightly Telegram pull through the official API (Telethon). Off by default.

It needs a logged-in session for your own account, which is the most sensitive secret in the project.
You create it yourself, on the Import page of the web UI or with `python -m tealeaves telegram-login`.
The session is stored in the database as a Telethon StringSession encrypted with secrets/session.key
(telegram_account.py); a telegram.session.enc file from older versions is still read if there is none.

Which chats are fetched follows import.platforms.telegram.selection (all, only or all_except) and the
choices on the Chats page; every chat seen is recorded in telegram_dialogs so the page can list it.

Each run: list dialogs, skip channels, bots and groups above the size limit before fetching anything,
then fetch messages newer than the last stored id per chat (less a 7-day recheck window, so edits are
picked up), oldest first, 100 at a time,
sleeping through FloodWait. Each page is written in its own transaction.

Once the messages are in, the profile pictures of the people you track or analyse, and your own, are fetched over
the same connection (photos.py), each only when its Telegram photo id has changed or S3 has lost it.

A SIGTERM (docker stop, a redeploy) cancels the run cleanly: the page in hand is written, the import is closed
as stopped with what it kept, and its analysis is queued. Because every chat restarts from its last stored
message, the next pull carries on where this one stopped; the importer asks for one when it starts again.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

from .. import chat_accounts, chats as chat_store, config as cfg, db, own_accounts, who_sent
from .. import photos
from ..privacy import id_key
from .common import (WAITS, ImportStats, ParsedChat, ParsedMessage, finish_import, queue_post_import, said, start_import,
                     write_chats)
from .telegram_desktop import KIND_MAP  # noqa: F401

log = logging.getLogger(__name__)

SESSION_FILE = "telegram.session.enc"
# Imports closed early carry an error starting "interrupted" (see common.recover_interrupted); the Status page
# and resume_wanted() go by that prefix.
STOPPED = "interrupted: stopped for a restart; the next pull carries on from here"
SIGNED_OUT = "signed out: Telegram ended this session; log in again on the Import page"
# Telethon's names for a session that Telegram no longer accepts (ended from another device, or expired).
SIGNED_OUT_ERRORS = {"AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError", "AuthKeyInvalidError",
                     "AuthKeyDuplicatedError", "UserDeactivatedError", "UserDeactivatedBanError", "UnauthorizedError"}


class SignedOut(Exception):
    """Telegram no longer accepts the stored session."""


def signed_out_error(e: BaseException) -> bool:
    return isinstance(e, SignedOut) or type(e).__name__ in SIGNED_OUT_ERRORS


def set_flood_wait(conn, seconds: int | None) -> None:
    """While Telegram asks the pull to slow down: until when, so Telegram and Status can say so. None clears it."""
    from datetime import datetime, timedelta, timezone
    value = None
    if seconds:
        until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        value = {"until": until.isoformat(), "seconds": int(seconds)}
    cfg.set_state(conn, "telegram_flood_wait", value)
    conn.commit()


async def _wait_out_flood(conn, seconds: int) -> None:
    set_flood_wait(conn, seconds + 15)
    await asyncio.sleep(seconds + 15)
    set_flood_wait(conn, None)


def _fernet() -> Fernet:
    key = cfg.read_secret("session.key")
    return Fernet(key.encode())


def load_session(conn=None) -> str:
    if conn is not None:
        from ..telegram_account import logged_in_session
        if (session := logged_in_session(conn)):
            return session
    data = (cfg.secrets_dir() / SESSION_FILE).read_bytes()
    return _fernet().decrypt(data).decode()


def save_session(string_session: str, target_dir: Path) -> Path:
    p = target_dir / SESSION_FILE
    p.write_bytes(_fernet().encrypt(string_session.encode()))
    p.chmod(0o600)
    return p


async def interactive_login(out_dir: Path | None = None) -> None:
    """Run by you, in a terminal on the server. Never run by any automated job. The web UI's Import
    page does the same without a terminal."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    from .. import db
    from ..privacy import own_names
    from ..telegram_account import DbStore, encrypt, mask_phone

    api_id = int(cfg.read_secret("telegram_api_id"))
    api_hash = cfg.read_secret("telegram_api_hash")
    client = TelegramClient(StringSession(), api_id, api_hash)

    def connected(conn) -> tuple:
        account = DbStore(conn).load()
        return account["user_id"], account["display_name"], account["username"]

    with db.connect() as conn:
        DbStore(conn).keep_name()
        before = connected(conn)
    async with client:
        await client.start()  # prompts for phone, code and 2FA password in your terminal
        me = await client.get_me()
        session = client.session.save()
        if out_dir is not None:
            path = save_session(session, out_dir)
            print(f"Encrypted session written to {path}.")
        with db.tx() as conn:
            if connected(conn) != before:  # another account, or a new name, came from the page meanwhile
                own_names.keep_connected(conn)
            DbStore(conn).save(session_enc=encrypt(session), user_id=me.id,
                               display_name=" ".join(x for x in (me.first_name, me.last_name) if x) or None,
                               username=me.username, phone_hint=mask_phone(me.phone or ""),
                               logged_in_at=datetime.now(timezone.utc))
        print(f"Logged in as user id {me.id}; the encrypted session is stored in the database.")


def _kind(entity) -> str:
    from telethon.tl.types import Channel, Chat, User

    if isinstance(entity, User):
        if entity.is_self:
            return "saved"
        return "bot" if entity.bot else "direct"
    if isinstance(entity, Chat):
        return "group"
    if isinstance(entity, Channel):
        return "group" if entity.megagroup else "channel"
    return "group"


def _shared_numbers(entity) -> bool:
    """Whether the messages of a chat have one number for everyone in it: in large groups and channels (#668)."""
    from telethon.tl.types import Channel

    return isinstance(entity, Channel)


def _peer_id(entity) -> str:
    # Desktop exports use the bare id for every chat type, so the API route does the same,
    # which makes an export and an API pull of the same chat dedupe against each other.
    return str(entity.id)


# What Telethon finds in a message's media, the more exact first (a GIF is a video too), as a Desktop export names it.
MEDIA_PARTS = (("voice", "voice_message"), ("sticker", "sticker"), ("photo", "photo"), ("video_note", "video_message"),
               ("gif", "animation"), ("video", "video_file"), ("audio", "audio_file"), ("poll", "poll"),
               ("geo", "location"), ("contact", "contact"))


def _msg(m) -> ParsedMessage:
    from telethon.tl.types import MessageMediaWebPage, MessageService

    sender = f"user{m.sender_id}" if m.sender_id and m.sender_id > 0 else (str(m.sender_id) if m.sender_id else None)
    media = None
    if isinstance(m, MessageService):
        media = "service"
    elif m.media is not None and not isinstance(m.media, MessageMediaWebPage):  # a link's preview comes with plain text
        media = next((kind for part, kind in MEDIA_PARTS if getattr(m, part, None)), "file")
    sender_name = None
    if getattr(m, "sender", None) is not None:
        s = m.sender
        sender_name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x) or getattr(s, "title", None)
    return ParsedMessage(
        platform_message_id=str(m.id),
        sent_at=m.date,
        sender_platform_id=sender,
        sender_name=sender_name,
        body=(m.message or None) if media != "service" else type(m.action).__name__,
        edited_at=m.edit_date,
        reply_to=str(m.reply_to.reply_to_msg_id) if getattr(m, "reply_to", None) and m.reply_to.reply_to_msg_id else None,
        forwarded=m.fwd_from is not None,
        media_type=media,
    )


async def pull(conn, c: cfg.Config, started_by: str | None = None) -> dict:
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError
    from telethon.sessions import StringSession

    cfg.may_import(c)
    id_key.check(conn)
    api_id = int(cfg.read_secret("telegram_api_id"))
    api_hash = cfg.read_secret("telegram_api_hash")
    iid = start_import(conn, "telegram", "api", None, None)
    conn.execute("UPDATE imports SET started_by = %s WHERE id = %s", (started_by, iid))
    conn.commit()
    done = 0
    total = ImportStats()
    limit = int(c.get("filters.group_size_limit") or 50)
    # 0 = never look for edits: start after the newest stored message
    recheck = c.get("import.edit_recheck_days")
    recheck_days = 7 if recheck is None else max(0, int(recheck))
    page: list[ParsedMessage] = []
    base: ParsedChat | None = None
    restore = _cancel_on_sigterm()
    try:
        from ..privacy import own_names
        from ..privacy.forget import chat_key, suppression_key
        from ..telegram_account import pullable, record_dialog, selection, wanted

        mode = c.get("import.platforms.telegram.selection") or "ask"
        include, exclude = selection(conn)
        by_setting = {str(x) for x in c.get("filters.exclude.chats") or []}  # also those no import has met yet
        suppressed = {r[0] for r in conn.execute(
            "SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND platform_user_id LIKE 'forgotten:%'")}
        async with TelegramClient(StringSession(load_session(conn)), api_id, api_hash,
                                  flood_sleep_threshold=0, receive_updates=False) as client:
            if not await client.is_user_authorized():
                raise SignedOut("the stored session is not logged in")
            me = await client.get_me()
            me_id = f"user{me.id}"
            own_names.keep(conn, me.id, own_names.full_name(getattr(me, "first_name", None), getattr(me, "last_name", None)),
                           [getattr(me, "username", None), *(getattr(u, "username", None) for u in getattr(me, "usernames", None) or ())])
            conn.commit()
            write_chats(conn, "telegram", "api", [], me_id, iid, c)  # first, so that the account and its chats are yours
            account = own_accounts.handle(conn, me_id)
            chat_accounts.pulls_as(conn, account)
            conn.commit()
            # Deleted chats, and direct chats with someone you forgot, are not fetched at all.
            deleted, kept_out = chat_accounts.left_out(conn, account)
            kept_out |= by_setting

            def _wanted(ent) -> bool:
                return _left_alone(ent) is None

            def _left_alone(ent) -> str | None:
                """Why this pull doesn't ask for a chat: deleted, forgotten, or not chosen (off)."""
                pid = _peer_id(ent)
                if (_kind(ent) in ("direct", "bot") and suppression_key("telegram", f"user{ent.id}") in suppressed
                        or _kind(ent) in ("direct", "bot") and chat_key("telegram", pid) in deleted):
                    return "forgotten"  # first: Forget deletes the chat too
                if pid in deleted:
                    return "deleted"
                return None if wanted(mode, pid, include, exclude) else "off"

            # The whole chat list first, so Status can say how many chats this pull covers.
            dialogs = [d async for d in client.iter_dialogs()]
            seen = {me_id: me}  # the accounts this pull met, for their pictures
            seen.update((f"user{d.entity.id}", d.entity) for d in dialogs if _kind(d.entity) == "direct")
            conn.execute("UPDATE imports SET chats_total = %s WHERE id = %s",
                         (sum(1 for d in dialogs if _wanted(d.entity)), iid))
            conn.commit()
            ask_who = who_sent.state(conn).get("pull")
            for dialog in dialogs:
                ent = dialog.entity
                kind = _kind(ent)
                pid = _peer_id(ent)
                want = _wanted(ent)
                count = getattr(ent, "participants_count", None)
                if kind == "group" and count is None and want:  # an API call: only for chats being pulled
                    try:
                        count = (await client.get_participants(ent, limit=0)).total
                    except Exception:  # some groups hide their member list
                        count = None
                title = getattr(ent, "title", None) or " ".join(
                    x for x in [getattr(ent, "first_name", None), getattr(ent, "last_name", None)] if x)
                record_dialog(conn, pid, kind, title or None, count, getattr(dialog, "date", None), account)
                conn.commit()
                if not want:
                    why = _left_alone(ent)
                    if count is None:  # Telegram leaves it out of the list for some groups: go by an earlier pull's
                        row = conn.execute("SELECT member_count FROM telegram_dialogs WHERE platform_chat_id = %s",
                                           (pid,)).fetchone()
                        count = row[0] if row else None  # a forgotten person's chat isn't listed
                    if why == "off" and (pid in kept_out or not pullable(kind, count, limit)):
                        total.skip(pid, _never_pulled(kind, pid in kept_out, limit))  # no switch would bring it in
                    else:
                        total.not_pulled[why] += 1
                    continue
                conn.execute("UPDATE imports SET current_chat = %s, chats_done = %s WHERE id = %s", (pid, done, iid))
                conn.commit()
                done += 1  # counted as done from the next chat on, or when the pull ends
                base = ParsedChat(platform_chat_id=pid, kind=kind, title=title,
                                  member_count=count, member_count_source="api",
                                  counterpart_platform_id=f"user{ent.id}" if kind == "direct" else None,
                                  counterpart_name=title, account=me_id, account_name=own_names.full_name(
                                      getattr(me, "first_name", None), getattr(me, "last_name", None)),
                                  shared_numbers=_shared_numbers(ent))
                # Record skipped chats without fetching any messages.
                if (kind in ("channel", "bot", "saved") or pid in kept_out
                        or (kind == "group" and count is not None and count > limit)):
                    write_chats(conn, "telegram", "api", [base], me_id, iid, c)
                    total.skip(pid, _never_pulled(kind, pid in kept_out, limit))
                    continue
                place = await _place(client, conn, ent, base, account)
                if place.reason == chat_accounts.SECOND and place.chat_id is None:
                    total.skip(pid, place.reason)
                    continue
                base.apart = place.chat_id is None
                if place.beside:
                    total.beside.add(pid)
                # Start from the newest message older than the recheck window, so edits made in the
                # last few days are fetched again and update the stored copy.
                row = conn.execute(
                    """SELECT max(platform_message_id::bigint) FROM messages
                       WHERE chat_id = %s AND sent_at < now() - make_interval(days => %s)
                         AND (%s::bigint IS NULL OR platform_message_id::bigint <= %s)""",
                    (place.chat_id, recheck_days, place.since, place.since)).fetchone()
                min_id = int(row[0] or 0)
                page = []
                while True:
                    try:
                        async for m in client.iter_messages(ent, min_id=min_id, reverse=True, limit=None,
                                                            wait_time=1):
                            got = _msg(m)
                            if len(page) >= 100 and got.sent_at != page[-1].sent_at:
                                _write_page(conn, base, page, me_id, iid, c, total)
                                min_id = int(page[-1].platform_message_id)
                                page = []
                            page.append(got)
                            if page[-1].sender_platform_id and getattr(m, "sender", None) is not None:
                                seen.setdefault(page[-1].sender_platform_id, m.sender)
                            if len(page) >= 100 and not _can_cut(conn, base):
                                _write_page(conn, base, page, me_id, iid, c, total)
                                min_id = int(page[-1].platform_message_id)
                                page = []
                        break
                    except FloodWaitError as e:
                        log.warning("FloodWait %ss on a chat (%s); sleeping", e.seconds, kind)
                        if page := _in_hand(conn, base, page):
                            _write_page(conn, base, page, me_id, iid, c, total)
                            min_id = int(page[-1].platform_message_id)
                            page = []
                        await _wait_out_flood(conn, e.seconds)
                if page:
                    _write_page(conn, base, page, me_id, iid, c, total)
                    min_id = int(page[-1].platform_message_id)
                    page = []
                chat_accounts.read_to(conn, "telegram", pid, account, max(min_id, place.since or 0))
                conn.commit()
                if ask_who:
                    await _who_sent(client, conn, ent, base)
                total.chats[pid] = kind  # read to its end, whether or not there was anything new in it
            _progress_end(conn, iid, done)
            if ask_who:
                who_sent.note(conn, pull=False)
                conn.commit()
            finish_import(conn, iid, total, "done")
            queue_post_import(conn, iid, total)
            conn.commit()
            # Last, so pictures never hold up messages or their analysis.
            await _pull_photos(client, conn, seen)
        return {"import_id": iid, "status": "done", "messages_new": total.messages_new}
    except asyncio.CancelledError:
        log.warning("Telegram pull stopped for a restart; keeping what it fetched")
        conn.rollback()
        if base is not None and (page := _in_hand(conn, base, page)):
            _write_page(conn, base, page, me_id, iid, c, total)
        _progress_end(conn, iid, max(done - 1, 0))
        finish_import(conn, iid, total, "failed", STOPPED)
        queue_post_import(conn, iid, total)
        conn.commit()
        return {"import_id": iid, "status": "stopped", "messages_new": total.messages_new}
    except Exception as e:
        conn.rollback()
        _progress_end(conn, iid, max(done - 1, 0))
        if signed_out_error(e):
            from ..telegram_account import mark_signed_out
            mark_signed_out(conn, type(e).__name__)
            finish_import(conn, iid, total, "failed", SIGNED_OUT)
            queue_post_import(conn, iid, total)
            conn.commit()
            log.warning("Telegram signed tealeaves out (%s); pulls pause until you log in again", type(e).__name__)
            return {"import_id": iid, "status": "signed_out", "messages_new": total.messages_new}
        finish_import(conn, iid, total, "failed", WAITS if isinstance(e, id_key.CantTell) else repr(e)[:2000])
        queue_post_import(conn, iid, total)
        conn.commit()
        raise
    finally:
        try:
            if cfg.get_state(conn, "telegram_flood_wait"):
                set_flood_wait(conn, None)
        except Exception:  # never let clearing a note hide the pull's own outcome
            conn.rollback()
        restore()


PEEK = 60  # messages of a chat that a pull looks up, once, to see whether it is this account's


async def _place(client, conn, ent, base: ParsedChat, account: int | None) -> chat_accounts.Place:
    """The stored chat that this one goes on in. Where nothing says yet whether that has this account's messages alone, it asks Telegram
    for the messages with some of its numbers: another account's are others there (#668)."""
    from telethon.errors import FloodWaitError

    pid, whose = base.platform_chat_id, chat_accounts.Whose(account, True, True)
    unsure = None if base.shared_numbers else chat_accounts.to_look_up(conn, "telegram", pid, account)
    numbers = [] if unsure is None else [r[0] for r in conn.execute(
        """SELECT n FROM (SELECT platform_message_id::int AS n, row_number() OVER (ORDER BY platform_message_id::int DESC) AS nth,
                                 count(*) OVER () AS every
                          FROM messages WHERE chat_id = %s) m
           WHERE nth <= %s OR nth %% greatest(every / %s, 1) = 0 ORDER BY n""", (unsure, PEEK // 3, PEEK // 3))][-100:]
    conn.commit()  # nothing is held while Telegram answers
    found: list[ParsedMessage] = []
    while numbers:
        try:
            found = [_msg(m) for m in await client.get_messages(ent, ids=numbers) if m]
            break
        except FloodWaitError as e:
            await _wait_out_flood(conn, e.seconds)
    place = _decide(conn, base, whose, found, [str(n) for n in numbers])
    conn.commit()
    return place


async def _who_sent(client, conn, ent, base: ParsedChat) -> None:
    """Ask Telegram for the messages of yours in this chat from before 0.14.0 that nothing says the account of (who_sent.py)."""
    from telethon.errors import FloodWaitError

    numbers, reading = who_sent.missing(conn, base.platform_chat_id), who_sent.Reading(conn)
    conn.commit()
    while numbers:
        try:
            found = [_msg(m) for m in await client.get_messages(ent, ids=numbers[:100]) if m]
        except FloodWaitError as e:
            await _wait_out_flood(conn, e.seconds)
            continue
        reading.read(replace(base, messages=found))
        numbers = numbers[100:]


def _decide(conn, base: ParsedChat, whose: chat_accounts.Whose, found: list[ParsedMessage],
            asked: list[str] | None = None) -> chat_accounts.Place:
    """What an import does as it stores a chat (common.write_chats), before there is a message to store."""
    pid, me = base.platform_chat_id, db.me_person_id(conn)
    chat_store.hold_people(conn)
    chat_store.hold(conn, "telegram", pid)
    chat_store.hold_rows(conn, chat_accounts.with_id(conn, "telegram", pid))
    chat_store.hold_words(conn)  # what doesn't count any more leaves the index of words
    sent = said(found, dict(conn.execute("SELECT platform_user_id, person_id FROM handles WHERE platform = 'telegram' AND platform_user_id = ANY(%s)",
                                         ([m.sender_platform_id for m in found],)).fetchall()).get)
    place = chat_accounts.place(conn, "telegram", pid, base.kind, base.shared_numbers, whose, me, sent, asked=asked)
    if place.chat_id is not None:
        place.since = chat_accounts.pull_from(conn, "telegram", pid, whose, me, sent)
    if place.changed:
        chat_store.requeue(conn, place.changed, classify=True)
        chat_store.group_again(conn, place.changed)
    return place


async def _pull_photos(client, conn, seen: dict) -> None:
    """Delete the stored pictures of people no longer wanted (photos.wanted) and those kept anywhere but where
    storage.photos says (photos.housekeep), then fetch the ones that changed or went for the wanted people among seen
    ({Telegram user id: account}), and delete those Telegram no longer shows. The messages are in by now, so nothing
    here fails the pull: a picture that can't be fetched or stored is tried again by the next one, and a restart just
    ends it."""
    from telethon.errors import FloodWaitError

    try:
        c = cfg.Config.load(conn)  # as set now: the pull may have started hours ago
        photos.housekeep(conn, c)
        wanted = photos.wanted(conn, c)
        photos.keep_only(conn, wanted.values())
        if photos.place(c)[0] is None:  # storage.photos can't be used now: Status says why, and nothing is fetched
            conn.commit()
            return
        accounts: dict[int, list] = {}
        for uid, pid in wanted.items():
            if uid in seen:
                accounts.setdefault(pid, []).append(seen[uid])
        have = photos.stored(conn)
        conn.commit()
        for pid, entities in accounts.items():
            current = {i: e for e in entities if (i := _photo_id(e)) is not None}
            if have.get(pid) in current:  # someone with two accounts keeps the picture they have
                continue
            if not current:
                # Telegram sends some group members as a short record ("min") that can leave the picture out.
                if pid in have and not any(getattr(e, "min", False) for e in entities):
                    photos.delete(conn, pid)
                    conn.commit()
                continue
            photo_id, entity = next(iter(current.items()))
            while True:
                try:
                    data = await client.download_profile_photo(entity, file=bytes, download_big=False)
                    now = cfg.Config.load(conn)
                    if not photos.on(now):  # switched off meanwhile: saving the setting deleted them
                        conn.commit()
                        return
                    if data and not photos.save(conn, pid, photo_id, data, now):
                        log.warning("a profile picture was left out: over the size limit, or not a JPEG or PNG")
                    conn.commit()
                    break
                except FloodWaitError as e:
                    log.warning("FloodWait %ss on profile pictures; sleeping", e.seconds)
                    await _wait_out_flood(conn, e.seconds)
                except Exception as e:
                    conn.rollback()
                    if signed_out_error(e):
                        raise
                    log.warning("a profile picture could not be fetched or stored (%s)", type(e).__name__)
                    break
    except asyncio.CancelledError:
        log.warning("stopped for a restart while fetching profile pictures; the next pull fetches the rest")
        conn.rollback()
    except Exception as e:
        log.warning("profile pictures stopped early (%s); the next pull tries again", type(e).__name__)
        conn.rollback()


def _photo_id(entity) -> int | None:
    """Telegram's id for an account's current picture; None without one."""
    return getattr(getattr(entity, "photo", None), "photo_id", None)


def _never_pulled(kind: str, kept_out: bool, limit: int) -> str:
    """Why a pull fetches nothing from a chat it can't read, or that you keep out: a reason as chats.skipped_reason has."""
    return "excluded" if kept_out else {"saved": "saved_messages", "group": f"group_size>{limit}"}.get(kind, kind)


def _progress_end(conn, iid: int, done: int) -> None:
    """A pull that ended: how many of its chats it finished, and no chat in hand. Always followed by finish_import."""
    chat_store.hold_people(conn)  # as there, before the import's row
    conn.execute("UPDATE imports SET chats_done = %s, current_chat = NULL WHERE id = %s", (done, iid))


def _cancel_on_sigterm():
    """Turn a SIGTERM during the pull into a cancellation of it, and return a function that puts the
    previous handler back. Only the main thread can take signals; elsewhere (tests) this does nothing."""
    loop, task = asyncio.get_running_loop(), asyncio.current_task()
    previous = signal.getsignal(signal.SIGTERM)
    try:
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
    except (NotImplementedError, RuntimeError, ValueError):
        return lambda: None

    def restore():
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, previous if previous is not None else signal.SIG_DFL)
    return restore


def _can_cut(conn, base: ParsedChat) -> bool:
    """Whether a page mustn't end inside an album: beside a small group from before, all of a second has to be seen at once
    (chat_accounts._copies)."""
    return base.kind == "group" and chat_accounts.has_left(conn, "telegram", base.platform_chat_id)


def _in_hand(conn, base: ParsedChat, page: list[ParsedMessage]) -> list[ParsedMessage]:
    """What is stored of a page that ends early: without its last second where that can be cut, which is read again."""
    if not _can_cut(conn, base):
        return page
    return [m for m in page if m.sent_at != page[-1].sent_at]


def _write_page(conn, base: ParsedChat, page, me_id, iid, c, total: ImportStats) -> None:
    pc = ParsedChat(**{**base.__dict__, "messages": page})
    stats = write_chats(conn, "telegram", "api", [pc], me_id, iid, c)
    stats.chats.clear()  # a page isn't the whole chat: the pull counts one as read once it is through it
    total.add(stats)
    # So that one that is stopped goes on from here
    chat_accounts.read_to(conn, "telegram", base.platform_chat_id, own_accounts.handle(conn, me_id), int(page[-1].platform_message_id))
    conn.commit()
