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

import asyncio
import re
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from cryptography.fernet import Fernet, InvalidToken

from . import chat_accounts, chats, config as cfg
from .privacy import id_key
from .privacy.forget import is_forgotten

# How the API pull picks chats. Each chat can be switched on (include) or off (exclude) on the Chats page;
# a chat with neither is undecided, and the mode says what happens to it: all_except pulls it, only and ask
# leave it out, and ask also lists it on the Chats page when it appeared after asking began.
# "all" (pull every chat, switches ignored) is from before 0.6.0 and is kept so existing configs still work.
# The modes are config.SELECTION_MODES. Any other value stops every import (#647), and is read as ask here.
# The Chats page's three answers to "When a new chat appears", and the mode each one sets.
NEW_CHAT_POLICIES = {"pull": "all_except", "ask": "ask", "skip": "only"}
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
        raise LoginError("The stored Telegram login can't be read with the current session key. "
                         "Log in again.") from e


def api_credentials() -> tuple[int, str] | None:
    if set(api_keys().values()) != {"found"}:
        return None
    return int(cfg.read_secret("telegram_api_id")), cfg.read_secret("telegram_api_hash")


def api_keys() -> dict[str, str]:
    """What the server has of the Telegram app's two keys (#401), by their names in .env: found, missing, or wrong for
    an api_id that isn't a number."""
    api_id = cfg.read_secret("telegram_api_id", required=False)
    api_hash = cfg.read_secret("telegram_api_hash", required=False)
    return {"TELEGRAM_API_ID": "missing" if not api_id else "found" if re.fullmatch("[0-9]+", api_id) else "wrong",
            "TELEGRAM_API_HASH": "found" if api_hash else "missing"}


def mask_phone(phone: str) -> str:
    """+65 ••••4567: enough to recognise the number, not enough to use it."""
    d = re.sub(r"\D", "", phone)
    if len(d) < 8:
        return "•" * max(len(d) - 2, 0) + d[-2:]
    return f"+{d[:2]} {'•' * (len(d) - 6)}{d[-4:]}"


def normalise_phone(phone: str) -> str:
    p = re.sub(r"[\s().-]", "", phone or "")
    if not re.fullmatch(r"\+?\d{6,15}", p):
        raise LoginError("Enter the phone number with its country code, for example +65 9123 4567.")
    return p if p.startswith("+") else "+" + p


def wanted(mode: str, pid: str, include: set[str], exclude: set[str]) -> bool:
    """Whether the API pull fetches the chat pid under the chosen selection mode."""
    if mode == "all":
        return True
    if mode == "all_except":
        return pid not in exclude
    return pid in include


def pullable(kind: str, member_count: int | None, group_limit: int) -> bool:
    """Whether the pull can fetch a chat at all: one-to-one chats, and groups within the size limit."""
    return kind == "direct" or (kind == "group" and (member_count is None or member_count <= group_limit))


class Store(Protocol):
    def load(self) -> dict[str, Any]: ...
    def save(self, **fields: Any) -> None: ...
    def keep_name(self) -> None: ...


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

    def keep_name(self) -> None:
        """Store for good what the connected account is called, as your messages still have that name once it is disconnected
        (#548). To be called before Telegram is asked to end or make a session: this can wait for an import, and raises
        LoginError after a page's wait, and what save() stores after Telegram's answer then waits for nobody."""
        from .privacy import own_names
        try:
            own_names.keep_connected(self.conn, wait_s=chats.PAGE_WAITS_S)
        except chats.Busy as e:
            self.conn.rollback()
            raise LoginError(BUSY) from e
        self.conn.commit()


BUSY = "An import is storing a long chat right now, so nothing was changed. Try again in a few minutes."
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
        lacking = " and ".join(f"{name} {'is not a number' if is_ == 'wrong' else 'is missing'}"
                               for name, is_ in api_keys().items() if is_ != "found")
        raise LoginError(f"Telegram API access isn't set up on the server: {lacking}.")
    return TelegramClient(StringSession(session), creds[0], creds[1], receive_updates=False)  # nothing here reads them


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
            raise LoginError("Telegram didn't accept that phone number.") from e
        if _name(e) == "ApiIdInvalidError":
            raise LoginError("Telegram didn't accept this server's two keys. TELEGRAM_API_ID and TELEGRAM_API_HASH must "
                             "come from the same app on my.telegram.org.") from e
        if _name(e) == "FloodWaitError":
            raise LoginError(f"Telegram asks to wait {getattr(e, 'seconds', '?')} seconds before trying again.") from e
        raise
    finally:
        session = client.session.save()
        await client.disconnect()
    await asyncio.to_thread(store.save, pending_step="code", pending_session_enc=encrypt(session), pending_phone_enc=encrypt(phone),
                            pending_hash_enc=encrypt(sent.phone_code_hash), pending_at=datetime.now(timezone.utc))
    return "code"


async def _finish(store: Store, client, phone: str) -> str:
    me = await client.get_me()
    name = " ".join(x for x in (getattr(me, "first_name", None), getattr(me, "last_name", None)) if x)
    await asyncio.to_thread(store.save, session_enc=encrypt(client.session.save()), user_id=me.id, display_name=name or None,
                            username=getattr(me, "username", None), phone_hint=mask_phone(phone),
                            logged_in_at=datetime.now(timezone.utc), **CLEAR_PENDING)
    return "logged_in"


async def submit_code(store: Store, client_factory: ClientFactory, code: str) -> str:
    if state(store) != "code":
        raise LoginError("That login has lapsed. Start again with your phone number.")
    await asyncio.to_thread(store.keep_name)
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
                await asyncio.to_thread(store.save, pending_step="password", pending_session_enc=encrypt(client.session.save()),
                                        pending_at=datetime.now(timezone.utc))
                return "password"
            if _name(e) == "PhoneCodeInvalidError":
                raise LoginError("That code isn't right. Check the latest message from Telegram.") from e
            if _name(e) == "PhoneCodeExpiredError":
                await asyncio.to_thread(store.save, **CLEAR_PENDING)
                raise LoginError("That code has expired. Start again with your phone number.") from e
            raise
        return await _finish(store, client, phone)
    finally:
        await client.disconnect()


async def submit_password(store: Store, client_factory: ClientFactory, password: str) -> str:
    if state(store) != "password":
        raise LoginError("That login has lapsed. Start again with your phone number.")
    await asyncio.to_thread(store.keep_name)
    s = store.load()
    phone = decrypt(s["pending_phone_enc"])
    client = client_factory(decrypt(s["pending_session_enc"]))
    await client.connect()
    try:
        try:
            await client.sign_in(password=password)
        except Exception as e:
            if _name(e) == "PasswordHashInvalidError":
                raise LoginError("That password isn't right.") from e
            raise
        return await _finish(store, client, phone)
    finally:
        await client.disconnect()


def cancel(store: Store) -> None:
    store.save(**CLEAR_PENDING)


async def logout(store: Store, client_factory: ClientFactory) -> None:
    """Ends the session on Telegram's side too (it disappears from Settings > Devices), then forgets it. Nothing
    is ended when its name can't be kept now."""
    await asyncio.to_thread(store.keep_name)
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
    await asyncio.to_thread(store.save, **CLEAR_ACCOUNT, **CLEAR_PENDING)


def mark_signed_out(conn, why: str) -> None:
    """Telegram ended the session (from another device, or it expired): forget it, so the page offers a login,
    and note when, so Telegram and Status can say why. Pulls pause until you log in again. To be called before any row is
    locked, as it can wait for a Forget."""
    from .privacy import own_names
    own_names.keep_connected(conn)
    DbStore(conn).save(**CLEAR_ACCOUNT, **CLEAR_PENDING)
    cfg.set_state(conn, "telegram_signed_out", {"at": datetime.now(timezone.utc).isoformat(), "why": why})


def signed_out_at(conn) -> datetime | None:
    s = cfg.get_state(conn, "telegram_signed_out")
    try:
        return datetime.fromisoformat(s["at"]) if s else None
    except (KeyError, TypeError, ValueError):
        return None


def logged_in_session(conn) -> str | None:
    s = DbStore(conn).load()
    return decrypt(s["session_enc"]) if s.get("session_enc") else None


@id_key.one_key()
def record_dialog(conn, pid: str, kind: str, title: str | None, member_count: int | None,
                  last_message_at: datetime | None, account: int | None = None) -> None:
    """account: whose list it is (handles.id), where that is known. Someone else can be signed in by now."""
    # A chat you deleted is listed without its title, and one with a forgotten person isn't listed: its id is theirs.
    chats.hold_people(conn)
    id_key.check(conn)
    if kind in ("direct", "bot") and is_forgotten(conn, "telegram", f"user{pid}"):
        conn.execute("DELETE FROM telegram_dialogs WHERE platform_chat_id = %s AND kind IN ('direct', 'bot')", (pid,))
        return
    conn.execute(
        """INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at)
           VALUES (%(pid)s, %(kind)s,
                   CASE WHEN EXISTS (SELECT 1 FROM chats WHERE id = telegram_listed_chat(%(pid)s, %(account)s) AND deleted_at IS NOT NULL) THEN NULL ELSE %(title)s END,
                   %(count)s, %(last)s)
           ON CONFLICT (platform_chat_id) DO UPDATE SET kind = EXCLUDED.kind, title = EXCLUDED.title,
               member_count = COALESCE(EXCLUDED.member_count, telegram_dialogs.member_count),
               last_message_at = EXCLUDED.last_message_at, seen_at = now()""",
        {"pid": pid, "kind": kind, "title": title, "count": member_count, "last": last_message_at, "account": account})


def policy(mode: str) -> str:
    """The Chats page's answer for a selection mode: pull, ask or skip."""
    return {"only": "skip", "all_except": "pull", "all": "pull"}.get(mode, "ask")


def set_pull(conn, pids, on: bool, mode: str) -> str:
    """Switch the given chats on or off for the API pull, and return the mode in force afterwards.
    Under the old "all" mode the switches did nothing, so the first switch turns it into all_except
    with every other chat still on."""
    pids = list(pids)
    if mode == "all":
        conn.execute("UPDATE telegram_dialogs SET include = false, exclude = false")
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
        mode = "all_except"
    if pids:
        conn.execute("UPDATE telegram_dialogs SET include = %s, exclude = %s WHERE platform_chat_id = ANY(%s)",
                     (on, not on, pids))
    return mode


def set_policy(conn, answer: str) -> None:
    """Save the answer to "When a new chat appears". Choosing ask starts the clock for what counts as new."""
    mode = NEW_CHAT_POLICIES[answer]
    if mode == "ask" and cfg.Config.load(conn).get("import.platforms.telegram.selection") != "ask":
        cfg.set_state(conn, "telegram_ask_since", datetime.now(timezone.utc).isoformat())
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", mode)


def waiting_new_chats(conn, group_limit: int) -> list[tuple[str, str]]:
    """Chats that appeared since asking began and are neither on nor off: (id, title), newest first.
    Only chats that can be pulled at all (one-to-one, and groups within the size limit) are asked about.
    Before the first pull nothing counts as new: the whole list is new then, and is picked below it."""
    since = cfg.get_state(conn, "telegram_ask_since")
    first_pull = conn.execute("SELECT min(started_at) FROM imports WHERE source = 'api'").fetchone()[0]
    if first_pull is None:
        return []
    return [(r[0], r[1]) for r in conn.execute(
        """SELECT platform_chat_id, title FROM telegram_dialogs
           WHERE NOT include AND NOT exclude AND title IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM chats c WHERE c.excluded AND c.id = telegram_listed_chat(telegram_dialogs.platform_chat_id))
             AND first_seen_at > greatest(%s::timestamptz, coalesce(%s::timestamptz, %s::timestamptz))
             AND (kind = 'direct' OR (kind = 'group' AND (member_count IS NULL OR member_count <= %s)))
           ORDER BY first_seen_at DESC""", (first_pull, since, first_pull, group_limit)).fetchall()]


PULLABLE = "(d.kind = 'direct' OR (d.kind = 'group' AND (d.member_count IS NULL OR d.member_count <= %(limit)s)))"


def pulled_count(conn, mode: str, group_limit: int) -> int:
    """How many listed chats the next pull fetches (channels, bots, Saved Messages, big groups and chats kept out or
    deleted never are)."""
    on = {"all": "true", "all_except": "NOT d.exclude"}.get(mode, "d.include")
    return conn.execute(f"""SELECT count(*) FROM telegram_dialogs d WHERE {PULLABLE} AND {on}
                             AND NOT EXISTS (SELECT 1 FROM chats c WHERE c.id = telegram_listed_chat(d.platform_chat_id)
                                             AND (c.deleted_at IS NOT NULL OR c.excluded))""",
                        {"limit": group_limit}).fetchone()[0]


def selection(conn) -> tuple[set[str], set[str]]:
    rows = conn.execute("SELECT platform_chat_id, include, exclude FROM telegram_dialogs").fetchall()
    return {r[0] for r in rows if r[1]}, {r[0] for r in rows if r[2]}


CANT_LIST = "The list can't be read now, because tealeaves can't tell who you forgot. The notice above says what to do."


async def refresh_dialogs(conn, client_factory: ClientFactory) -> int:
    """Lists your chats from Telegram into telegram_dialogs. Messages are not fetched here."""
    from .importers import telegram_api

    session = logged_in_session(conn)
    if not session:
        raise LoginError("Log in to Telegram first.")
    if id_key.trouble(conn) is not None:  # the list would have those you forgot
        raise LoginError(CANT_LIST)
    account = chat_accounts.signed_in(conn)
    client = client_factory(session)
    await client.connect()
    n = 0
    try:
        async for dialog in client.iter_dialogs():
            ent = dialog.entity
            title = getattr(ent, "title", None) or " ".join(
                x for x in (getattr(ent, "first_name", None), getattr(ent, "last_name", None)) if x) or None
            # In a thread, as it can wait for a Forget, and the page's other requests go on. Committed one by one, so that
            # a Forget never waits for the rest of the list.
            await asyncio.to_thread(record_dialog, conn, telegram_api._peer_id(ent), telegram_api._kind(ent), title,
                                    getattr(ent, "participants_count", None), getattr(dialog, "date", None), account)
            conn.commit()
            n += 1
    except id_key.CantTell as e:  # since this began
        conn.rollback()
        raise LoginError(CANT_LIST) from e
    finally:
        await client.disconnect()
    return n
