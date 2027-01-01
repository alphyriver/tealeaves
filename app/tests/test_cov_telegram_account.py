"""Telegram login and chat picking (telegram_account.py), beyond the happy path in test_telegram_account.py:
Telegram's refusals at each login step, a session key that no longer fits, logging out a session already
revoked, the stored login in the database, and the chat list behind the Chats page (switches, the "new
chat" answer, which chats count as new or pulled, refreshing the list from Telegram).

Login steps run against an in-memory store and a fake client; the chat list needs DATABASE_URL.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves import telegram_account as tg

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def secrets(tmp_path, monkeypatch):
    (tmp_path / "session.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    return tmp_path


class MemoryStore:
    def __init__(self, **row):
        self.row = {c: None for c in tg.DbStore.COLUMNS} | row

    def load(self):
        return dict(self.row)

    def save(self, **fields):
        self.row.update(fields)

    def keep_name(self):
        pass


def _error(name, **attrs):
    """An exception named like Telethon's: the flow matches them by class name."""
    return type(name, (Exception,), {})() if not attrs else type(name, (Exception,), attrs)()


class Client:
    """A Telethon-like client whose calls raise what the test asks for."""

    def __init__(self, session="", send_code=None, sign_in=None, log_out=None, dialogs=()):
        self.session_text = session or "fresh"
        self.session = SimpleNamespace(save=lambda: self.session_text)
        self.raise_send_code, self.raise_sign_in, self.raise_log_out = send_code, sign_in, log_out
        self.dialogs = dialogs
        self.calls = []

    async def connect(self):
        self.calls.append("connect")

    async def disconnect(self):
        self.calls.append("disconnect")

    async def send_code_request(self, phone):
        if self.raise_send_code:
            raise self.raise_send_code
        return SimpleNamespace(phone_code_hash="h")

    async def sign_in(self, **kw):
        self.calls.append(("sign_in", tuple(sorted(kw))))
        if self.raise_sign_in:
            raise self.raise_sign_in

    async def get_me(self):
        return SimpleNamespace(id=5, first_name=None, last_name=None, username=None)

    async def log_out(self):
        self.calls.append("log_out")
        if self.raise_log_out:
            raise self.raise_log_out

    async def iter_dialogs(self):
        for d in self.dialogs:
            yield d


def run(coro):
    return asyncio.run(coro)


def _pending(step="code", minutes_ago=1):
    return MemoryStore(pending_step=step, pending_session_enc=tg.encrypt("half"), pending_phone_enc=tg.encrypt("+6591234567"),
                       pending_hash_enc=tg.encrypt("h"), pending_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago))


# --- small pieces -----------------------------------------------------------------------------------

def test_decrypt_needs_the_key_it_was_made_with(secrets):
    assert tg.decrypt(None) is None
    token = tg.encrypt("session")
    assert tg.decrypt(memoryview(token)) == "session"  # as psycopg returns bytea
    (secrets / "session.key").write_text(Fernet.generate_key().decode())  # the key was replaced
    with pytest.raises(tg.LoginError, match="can't be read with the current session key"):
        tg.decrypt(token)


def test_api_credentials_need_both_files(secrets):
    assert tg.api_credentials() is None
    (secrets / "telegram_api_id").write_text(" 12345\n")
    assert tg.api_credentials() is None
    (secrets / "telegram_api_hash").write_text("abc \n")
    assert tg.api_credentials() == (12345, "abc")


def test_an_api_id_that_is_no_number_counts_as_not_set_up(secrets):
    """The hash pasted in its place (#401): the pages say so instead of failing."""
    (secrets / "telegram_api_id").write_text("abc")
    (secrets / "telegram_api_hash").write_text("abc")
    assert tg.api_credentials() is None
    assert tg.api_keys() == {"TELEGRAM_API_ID": "wrong", "TELEGRAM_API_HASH": "found"}


def test_keys_telegram_refuses_are_named():
    with pytest.raises(tg.LoginError, match="TELEGRAM_API_ID and TELEGRAM_API_HASH must come from the same app"):
        run(tg.start_login(MemoryStore(), lambda s: Client(send_code=_error("ApiIdInvalidError")), "+65 9123 4567"))


def test_telethon_client_needs_api_credentials(secrets):
    with pytest.raises(tg.LoginError, match="server: TELEGRAM_API_ID is missing and TELEGRAM_API_HASH is missing."):
        tg.telethon_client("")
    (secrets / "telegram_api_id").write_text("12345")
    with pytest.raises(tg.LoginError, match="server: TELEGRAM_API_HASH is missing."):
        tg.telethon_client("")
    (secrets / "telegram_api_hash").write_text("abc")
    client = tg.telethon_client("")  # built, not connected
    assert type(client).__name__ == "TelegramClient" and client.api_id == 12345


def test_short_numbers_are_masked_too():
    assert tg.mask_phone("12345") == "•••45"
    assert tg.mask_phone("1") == "1" and tg.mask_phone("") == ""
    assert tg.mask_phone("+1 (415) 555-0100") == "+14 •••••0100"


def test_policy_answers_for_each_mode():
    assert [tg.policy(m) for m in ("all", "all_except", "only", "ask")] == ["pull", "pull", "skip", "ask"]
    assert tg.wanted("ask", "1", {"1"}, set()) and not tg.wanted("ask", "2", {"1"}, set())


# --- login steps Telegram refuses -------------------------------------------------------------------

@pytest.mark.parametrize("name", ["PhoneNumberInvalidError", "PhoneNumberBannedError", "PhoneNumberUnoccupiedError"])
def test_a_phone_number_telegram_refuses(name):
    store, client = MemoryStore(), Client(send_code=_error(name))
    with pytest.raises(tg.LoginError, match="didn't accept that phone number"):
        run(tg.start_login(store, lambda s: client, "+6591234567"))
    assert client.calls == ["connect", "disconnect"] and tg.state(store) == "logged_out"


def test_the_phone_step_keeps_the_half_made_login_encrypted():
    store, client = MemoryStore(), Client()
    assert run(tg.start_login(store, lambda s: client, "65 9123 4567")) == "code"
    row = store.load()
    assert tg.state(store) == "code" and tg.decrypt(row["pending_phone_enc"]) == "+6591234567"
    assert tg.decrypt(row["pending_hash_enc"]) == "h" and b"6591234567" not in row["pending_phone_enc"]


def test_a_wrong_password_keeps_the_password_step():
    store = _pending("password")
    with pytest.raises(tg.LoginError, match="password isn't right"):
        run(tg.submit_password(store, lambda s: Client(sign_in=_error("PasswordHashInvalidError")), "nope"))
    assert tg.state(store) == "password"


def test_too_many_tries_says_how_long_to_wait():
    err = _error("FloodWaitError", seconds=300)
    with pytest.raises(tg.LoginError, match="wait 300 seconds"):
        run(tg.start_login(MemoryStore(), lambda s: Client(send_code=err), "+6591234567"))


def test_an_unexpected_error_at_the_phone_step_is_not_hidden():
    client = Client(send_code=ConnectionError("offline"))
    with pytest.raises(ConnectionError):
        run(tg.start_login(MemoryStore(), lambda s: client, "+6591234567"))
    assert client.calls[-1] == "disconnect"


def test_an_unexpected_error_at_the_code_step_disconnects_and_keeps_the_login_pending():
    store = _pending("code")
    client = Client(sign_in=ConnectionError("offline"))
    with pytest.raises(ConnectionError):
        run(tg.submit_code(store, lambda s: client, "12345"))
    assert client.calls[-1] == "disconnect" and tg.state(store) == "code"


@pytest.mark.parametrize("raised, answer, still", [
    (None, "logged_in", "logged_in"),
    (_error("SessionPasswordNeededError"), "password", "password"),
    (_error("PhoneCodeInvalidError"), "isn't right", "code"),
    (_error("PhoneCodeExpiredError"), "expired", "logged_out"),
])
def test_each_answer_telegram_gives_to_a_code(raised, answer, still):
    store = _pending("code")
    client = Client(session="half", sign_in=raised)
    if still in ("logged_in", "password"):
        assert run(tg.submit_code(store, lambda s: client, " 12-345 ")) == answer
    else:
        with pytest.raises(tg.LoginError, match=answer):
            run(tg.submit_code(store, lambda s: client, "12345"))
    assert tg.state(store) == still and client.calls[-1] == "disconnect"
    assert client.calls[1] == ("sign_in", ("code", "phone", "phone_code_hash"))


def test_phone_numbers_are_tidied_or_refused():
    assert tg.normalise_phone("+65 (9123) 45.67") == "+6591234567"
    with pytest.raises(tg.LoginError, match="country code"):
        tg.normalise_phone("not a number")
    assert [tg.wanted(m, "2", {"1"}, {"2"}) for m in ("all", "all_except", "only")] == [True, False, False]


def test_the_password_step_after_the_login_lapsed():
    store = _pending("password", minutes_ago=tg.PENDING_MINUTES + 1)
    with pytest.raises(tg.LoginError, match="lapsed"):
        run(tg.submit_password(store, lambda s: Client(), "pw"))
    with pytest.raises(tg.LoginError, match="lapsed"):  # and a code is not taken at the password step
        run(tg.submit_code(_pending("password"), lambda s: Client(), "12345"))


def test_the_password_step_finishes_the_login_or_reports_other_errors():
    store = _pending("password")
    client = Client(session="half")
    assert run(tg.submit_password(store, lambda s: client, "pw")) == "logged_in"
    row = store.load()
    assert row["user_id"] == 5 and row["display_name"] is None and row["pending_step"] is None
    assert tg.decrypt(row["session_enc"]) == "half"

    store = _pending("password")
    client = Client(sign_in=ConnectionError("offline"))
    with pytest.raises(ConnectionError):
        run(tg.submit_password(store, lambda s: client, "pw"))
    assert client.calls[-1] == "disconnect" and tg.state(store) == "password"


def test_cancel_forgets_the_half_made_login():
    store = _pending("code")
    tg.cancel(store)
    assert tg.state(store) == "logged_out" and store.row["pending_session_enc"] is None


def test_logout_of_a_session_already_revoked_still_forgets_it():
    store = MemoryStore(session_enc=tg.encrypt("s"), user_id=5, display_name="Bo")
    client = Client(log_out=_error("AuthKeyUnregisteredError"))
    run(tg.logout(store, lambda s: client))
    assert client.calls == ["connect", "log_out", "disconnect"]
    assert store.row["session_enc"] is None and store.row["user_id"] is None

    made = []
    run(tg.logout(MemoryStore(), lambda s: made.append(s)))  # nobody logged in: Telegram is not contacted
    assert made == []


# --- the stored login and the chat list, with a database --------------------------------------------

@needs_db
def test_the_stored_login_round_trips_through_the_database(conn):
    store = tg.DbStore(conn)
    assert store.load() == {c: None for c in tg.DbStore.COLUMNS}  # no row yet
    assert tg.logged_in_session(conn) is None
    store.save(session_enc=tg.encrypt("s1"), user_id=9, display_name="Bo Tan", logged_in_at=NOW)
    store.save(username="bo")  # a second save updates the same row
    row = store.load()
    assert (row["user_id"], row["display_name"], row["username"], row["logged_in_at"]) == (9, "Bo Tan", "bo", NOW)
    assert tg.logged_in_session(conn) == "s1" and tg.state(store) == "logged_in"


@needs_db
def test_signed_out_clears_the_login_and_notes_when(conn):
    tg.DbStore(conn).save(session_enc=tg.encrypt("s1"), user_id=9, pending_step="code", pending_at=NOW)
    assert tg.signed_out_at(conn) is None
    tg.mark_signed_out(conn, "SessionRevokedError")
    assert tg.logged_in_session(conn) is None and tg.DbStore(conn).load()["pending_step"] is None
    when = tg.signed_out_at(conn)
    assert abs(datetime.now(timezone.utc) - when) < timedelta(minutes=1)
    cfg.set_state(conn, "telegram_signed_out", {"why": "no time"})  # a note without a usable time
    assert tg.signed_out_at(conn) is None
    cfg.set_state(conn, "telegram_signed_out", {"at": "not a date"})
    assert tg.signed_out_at(conn) is None


def _dialog(conn, pid, kind="direct", title="T", members=None, include=False, exclude=False, first_seen=NOW):
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, include, exclude, "
                 "first_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                 (pid, kind, title, members, include, exclude, first_seen))


def _mode(conn):
    return cfg.Config.load(conn).get("import.platforms.telegram.selection")


@needs_db
def test_record_dialog_updates_and_keeps_a_known_member_count(conn):
    tg.record_dialog(conn, "100", "group", "Hikers", 12, NOW)
    tg.record_dialog(conn, "100", "group", "Hikers 2026", None, NOW + timedelta(days=1))
    assert conn.execute("SELECT title, member_count, last_message_at FROM telegram_dialogs").fetchone() == \
        ("Hikers 2026", 12, NOW + timedelta(days=1))
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, deleted_at) VALUES ('telegram', '100', 'group', now())")
    tg.record_dialog(conn, "100", "group", "Hikers 2027", 13, NOW)
    assert conn.execute("SELECT title, member_count FROM telegram_dialogs").fetchone() == (None, 13)


@needs_db
def test_the_first_switch_under_the_old_all_mode_turns_it_into_all_except(conn):
    _dialog(conn, "1", include=True)
    _dialog(conn, "2", exclude=True)
    _dialog(conn, "3")
    mode = tg.set_pull(conn, ["3"], False, "all")
    assert mode == "all_except" and _mode(conn) == "all_except"
    # the old switches did nothing under "all", so they are cleared: only chat 3 is now off
    assert tg.selection(conn) == (set(), {"3"})
    assert tg.set_pull(conn, ["1", "2"], True, "all_except") == "all_except"
    assert tg.selection(conn) == ({"1", "2"}, {"3"})
    assert tg.set_pull(conn, [], True, "only") == "only"  # nothing to switch: nothing changes
    assert tg.selection(conn) == ({"1", "2"}, {"3"})


@needs_db
def test_answering_ask_starts_the_clock_once(conn):
    tg.set_policy(conn, "skip")
    assert _mode(conn) == "only" and cfg.get_state(conn, "telegram_ask_since") is None
    tg.set_policy(conn, "ask")
    since = cfg.get_state(conn, "telegram_ask_since")
    assert _mode(conn) == "ask" and since
    tg.set_policy(conn, "ask")  # asked again: the clock keeps its start
    assert cfg.get_state(conn, "telegram_ask_since") == since
    tg.set_policy(conn, "pull")
    assert _mode(conn) == "all_except"
    with pytest.raises(KeyError):
        tg.set_policy(conn, "maybe")


@needs_db
def test_new_chats_waiting_for_an_answer(conn):
    first_pull = NOW - timedelta(days=10)
    _dialog(conn, "old", first_seen=NOW - timedelta(days=20))
    _dialog(conn, "new-direct", title="Ana Lee", first_seen=NOW - timedelta(days=1))
    _dialog(conn, "newer-group", kind="group", title="Club", members=8, first_seen=NOW)
    _dialog(conn, "big-group", kind="group", title="Crowd", members=200, first_seen=NOW)
    _dialog(conn, "channel", kind="channel", title="News", first_seen=NOW)
    _dialog(conn, "decided", title="Bo", include=True, first_seen=NOW)
    _dialog(conn, "untitled", title=None, first_seen=NOW)
    assert tg.waiting_new_chats(conn, 50) == []  # before the first pull nothing counts as new
    conn.execute("INSERT INTO imports (platform, source, started_at) VALUES ('telegram', 'api', %s)", (first_pull,))
    assert tg.waiting_new_chats(conn, 50) == [("newer-group", "Club"), ("new-direct", "Ana Lee")]
    cfg.set_state(conn, "telegram_ask_since", (NOW - timedelta(hours=1)).isoformat())
    assert tg.waiting_new_chats(conn, 50) == [("newer-group", "Club")]


@needs_db
def test_pulled_count_in_each_mode(conn):
    _dialog(conn, "1", include=True)
    _dialog(conn, "2", exclude=True)
    _dialog(conn, "3")
    _dialog(conn, "4", kind="group", members=500)  # too big: never pulled
    _dialog(conn, "5", kind="saved")
    _dialog(conn, "6", include=True)
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, deleted_at) VALUES ('telegram', '6', 'direct', now())")
    assert tg.pulled_count(conn, "all", 50) == 3
    assert tg.pulled_count(conn, "all_except", 50) == 2
    assert tg.pulled_count(conn, "only", 50) == 1 and tg.pulled_count(conn, "ask", 50) == 1


@needs_db
def test_refreshing_the_chat_list_from_telegram(conn):
    from telethon.tl.types import Channel, User
    with pytest.raises(tg.LoginError, match="Log in to Telegram first"):
        run(tg.refresh_dialogs(conn, lambda s: Client()))

    tg.DbStore(conn).save(session_enc=tg.encrypt("live"))
    dialogs = [SimpleNamespace(entity=User(id=42, first_name="Ana", last_name="Lee", is_self=False, bot=False), date=NOW),
               SimpleNamespace(entity=Channel(id=200, title="Club", photo=None, date=None, megagroup=True,
                                              participants_count=9), date=NOW),
               SimpleNamespace(entity=User(id=43, is_self=False, bot=False), date=None)]
    sessions = []

    def factory(session):
        sessions.append(session)
        return Client(session, dialogs=dialogs)
    assert run(tg.refresh_dialogs(conn, factory)) == 3
    assert sessions == ["live"]
    rows = conn.execute("SELECT platform_chat_id, kind, title, member_count FROM telegram_dialogs "
                        "ORDER BY platform_chat_id").fetchall()
    assert rows == [("200", "group", "Club", 9), ("42", "direct", "Ana Lee", None), ("43", "direct", None, None)]
