"""Telegram login from the web UI, and the list of chats the API pull may fetch.

The login is Telegram's own three steps: phone number, the code Telegram sends to your app, then your
two-step verification password if you set one. Each step is a separate web request, so the half-made
session, the phone number and Telegram's phone_code_hash are kept in telegram_account between steps,
encrypted with secrets/session.key like the finished session. The password goes straight to Telegram
and is never stored or logged.

The flow functions take a Store and a client factory instead of a database and Telethon, so tests can
run them with an in-memory store and a fake client. Telethon's errors are matched by class name for
the same reason: the test environment doesn't install Telethon.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg

SELECTION_MODES = ("all", "only", "all_except")
PENDING_MINUTES = 15


class LoginError(Exception):
    """A step failed in a way the person can fix: shown on the page as is."""


def fernet() -> Fernet:
    return Fernet(cfg.read_secret("session.key").encode())


def encrypt(value: str) -> bytes:
    return fernet().encrypt(value.encode())


def decrypt(token: bytes | memoryview | None) -> str | None:
    if token is None:
        return None
    try:
        return fernet().decrypt(bytes(token)).decode()
    except InvalidToken as e:
        raise LoginError("the stored Telegram login can't be read with the current session key; "
                         "log in again") from e


def api_credentials() -> tuple[int, str] | None:
    api_id = cfg.read_secret("telegram_api_id", required=False)
    api_hash = cfg.read_secret("telegram_api_hash", required=False)
    if not api_id or not api_hash:
        return None
    return int(api_id.strip()), api_hash.strip()


def mask_phone(phone: str) -> str:
    """+65 ••••4567: enough to recognise the number, not enough to use it."""
    d = re.sub(r"\D", "", phone)
    if len(d) < 8:
        return "•" * max(len(d) - 2, 0) + d[-2:]
    return f"+{d[:2]} {'•' * (len(d) - 6)}{d[-4:]}"


def normalise_phone(phone: str) -> str:
    p = re.sub(r"[\s().-]", "", phone or "")
    if not re.fullmatch(r"\+?\d{6,15}", p):
        raise LoginError("enter the phone number with its country code, for example +65 9123 4567")
    return p if p.startswith("+") else "+" + p


def wanted(mode: str, pid: str, include: set[str], exclude: set[str]) -> bool:
    """Whether the API pull fetches the chat pid under the chosen selection mode."""
    if mode == "only":
        return pid in include
    if mode == "all_except":
        return pid not in exclude
    return True


class Store(Protocol):
    def load(self) -> dict[str, Any]: ...
    def save(self, **fields: Any) -> None: ...


class DbStore:
    COLUMNS = ("session_enc", "user_id", "display_name", "username", "phone_hint", "logged_in_at",
               "pending_step", "pending_session_enc", "pending_phone_enc", "pending_hash_enc", "pending_at")

    def __init__(self, conn):
        self.conn = conn

    def load(self) -> dict[str, Any]:
        row = self.conn.execute(f"SELECT {', '.join(self.COLUMNS)} FROM telegram_account WHERE id = 1").fetchone()
        return dict(zip(self.COLUMNS, row)) if row else {c: None for c in self.COLUMNS}

    def save(self, **fields: Any) -> None:
        cols = list(fields)
        self.conn.execute(
            f"INSERT INTO telegram_account (id, {', '.join(cols)}) VALUES (1, {', '.join(['%s'] * len(cols))}) "
            f"ON CONFLICT (id) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in cols)}",
            [fields[c] for c in cols])


CLEAR_PENDING = {"pending_step": None, "pending_session_enc": None, "pending_phone_enc": None,
                 "pending_hash_enc": None, "pending_at": None}
CLEAR_ACCOUNT = {"session_enc": None, "user_id": None, "display_name": None, "username": None,
                 "phone_hint": None, "logged_in_at": None}

ClientFactory = Callable[[str], Any]  # StringSession text ("" for a new one) -> Telethon-like client


def telethon_client(session: str):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    creds = api_credentials()
    if creds is None:
        raise LoginError("telegram_api_id and telegram_api_hash are not set (see the README)")
    return TelegramClient(StringSession(session), creds[0], creds[1])


def _name(err: BaseException) -> str:
    return type(err).__name__


def state(store: Store) -> str:
    """logged_in, code, password or logged_out. A pending login older than PENDING_MINUTES has lapsed."""
    s = store.load()
    if s.get("session_enc"):
        return "logged_in"
    if s.get("pending_step") and s.get("pending_at"):
        age = datetime.now(timezone.utc) - s["pending_at"]
        if age.total_seconds() < PENDING_MINUTES * 60:
            return s["pending_step"]
    return "logged_out"


async def start_login(store: Store, client_factory: ClientFactory, phone: str) -> str:
    phone = normalise_phone(phone)
    client = client_factory("")
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
    except Exception as e:
        if _name(e) in ("PhoneNumberInvalidError", "PhoneNumberBannedError", "PhoneNumberUnoccupiedError"):
            raise LoginError("Telegram didn't accept that phone number") from e
        if _name(e) == "FloodWaitError":
            raise LoginError(f"Telegram asks to wait {getattr(e, 'seconds', '?')} seconds before trying again") from e
        raise
    finally:
        session = client.session.save()
        await client.disconnect()
    store.save(pending_step="code", pending_session_enc=encrypt(session), pending_phone_enc=encrypt(phone),
               pending_hash_enc=encrypt(sent.phone_code_hash), pending_at=datetime.now(timezone.utc))
    return "code"


async def _finish(store: Store, client, phone: str) -> str:
    me = await client.get_me()
    name = " ".join(x for x in (getattr(me, "first_name", None), getattr(me, "last_name", None)) if x)
    store.save(session_enc=encrypt(client.session.save()), user_id=me.id, display_name=name or None,
               username=getattr(me, "username", None), phone_hint=mask_phone(phone),
               logged_in_at=datetime.now(timezone.utc), **CLEAR_PENDING)
    return "logged_in"


async def submit_code(store: Store, client_factory: ClientFactory, code: str) -> str:
    if state(store) != "code":
        raise LoginError("that login has lapsed; start again with your phone number")
    s = store.load()
    phone = decrypt(s["pending_phone_enc"])
    client = client_factory(decrypt(s["pending_session_enc"]))
    await client.connect()
    try:
        try:
            await client.sign_in(phone=phone, code=re.sub(r"\D", "", code or ""),
                                 phone_code_hash=decrypt(s["pending_hash_enc"]))
        except Exception as e:
            if _name(e) == "SessionPasswordNeededError":
                store.save(pending_step="password", pending_session_enc=encrypt(client.session.save()),
                           pending_at=datetime.now(timezone.utc))
                return "password"
            if _name(e) == "PhoneCodeInvalidError":
                raise LoginError("that code isn't right; check the latest message from Telegram") from e
            if _name(e) == "PhoneCodeExpiredError":
                store.save(**CLEAR_PENDING)
                raise LoginError("that code has expired; start again with your phone number") from e
            raise
        return await _finish(store, client, phone)
    finally:
        await client.disconnect()


async def submit_password(store: Store, client_factory: ClientFactory, password: str) -> str:
    if state(store) != "password":
        raise LoginError("that login has lapsed; start again with your phone number")
    s = store.load()
    phone = decrypt(s["pending_phone_enc"])
    client = client_factory(decrypt(s["pending_session_enc"]))
    await client.connect()
    try:
        try:
            await client.sign_in(password=password)
        except Exception as e:
            if _name(e) == "PasswordHashInvalidError":
                raise LoginError("that password isn't right") from e
            raise
        return await _finish(store, client, phone)
    finally:
        await client.disconnect()


def cancel(store: Store) -> None:
    store.save(**CLEAR_PENDING)


async def logout(store: Store, client_factory: ClientFactory) -> None:
    """Ends the session on Telegram's side too (it disappears from Settings > Devices), then forgets it."""
    s = store.load()
    if s.get("session_enc"):
        client = client_factory(decrypt(s["session_enc"]))
        await client.connect()
        try:
            await client.log_out()
        except Exception:  # already revoked from the phone: forgetting it is all that's left
            pass
        finally:
            await client.disconnect()
    store.save(**CLEAR_ACCOUNT, **CLEAR_PENDING)


def logged_in_session(conn) -> str | None:
    s = DbStore(conn).load()
    return decrypt(s["session_enc"]) if s.get("session_enc") else None


def record_dialog(conn, pid: str, kind: str, title: str | None, member_count: int | None,
                  last_message_at: datetime | None) -> None:
    # A chat you deleted (or one with a forgotten person) is listed without its title.
    conn.execute(
        """INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at)
           VALUES (%(pid)s, %(kind)s,
                   CASE WHEN EXISTS (SELECT 1 FROM chats WHERE platform = 'telegram' AND platform_chat_id = %(pid)s
                                     AND deleted_at IS NOT NULL) THEN NULL ELSE %(title)s END,
                   %(count)s, %(last)s)
           ON CONFLICT (platform_chat_id) DO UPDATE SET kind = EXCLUDED.kind, title = EXCLUDED.title,
               member_count = COALESCE(EXCLUDED.member_count, telegram_dialogs.member_count),
               last_message_at = EXCLUDED.last_message_at, seen_at = now()""",
        {"pid": pid, "kind": kind, "title": title, "count": member_count, "last": last_message_at})


def selection(conn) -> tuple[set[str], set[str]]:
    rows = conn.execute("SELECT platform_chat_id, include, exclude FROM telegram_dialogs").fetchall()
    return {r[0] for r in rows if r[1]}, {r[0] for r in rows if r[2]}


async def refresh_dialogs(conn, client_factory: ClientFactory) -> int:
    """Lists your chats from Telegram into telegram_dialogs. Messages are not fetched here."""
    from .importers import telegram_api

    session = logged_in_session(conn)
    if not session:
        raise LoginError("log in to Telegram first")
    client = client_factory(session)
    await client.connect()
    n = 0
    try:
        async for dialog in client.iter_dialogs():
            ent = dialog.entity
            title = getattr(ent, "title", None) or " ".join(
                x for x in (getattr(ent, "first_name", None), getattr(ent, "last_name", None)) if x) or None
            record_dialog(conn, telegram_api._peer_id(ent), telegram_api._kind(ent), title,
                          getattr(ent, "participants_count", None), getattr(dialog, "date", None))
            n += 1
    finally:
        await client.disconnect()
    return n
