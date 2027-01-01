"""Telegram login flow from the web UI, run against an in-memory store and a fake Telethon client."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import telegram_account as tg
from tealeaves.api.guard import same_origin


@pytest.fixture(autouse=True)
def session_key(tmp_path, monkeypatch):
    (tmp_path / "session_key").write_text(Fernet.generate_key().decode())  # underscore spelling, as some secret stores write it
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


class MemoryStore:
    def __init__(self):
        self.row = {c: None for c in tg.DbStore.COLUMNS}

    def load(self):
        return dict(self.row)

    def save(self, **fields):
        self.row.update(fields)

    def keep_name(self):
        pass


# Telethon's errors are matched by class name, so the fakes only need the right names.
class SessionPasswordNeededError(Exception):
    pass


class PhoneCodeInvalidError(Exception):
    pass


class PhoneCodeExpiredError(Exception):
    pass


class PasswordHashInvalidError(Exception):
    pass




class FakeTelegram:
    """Plays Telegram: code 12345, and a 2FA password if one is set."""

    def __init__(self, password=None):
        self.password = password
        self.calls = []

    def factory(self, session: str):
        return FakeClient(self, session)


class FakeClient:
    def __init__(self, tg_: FakeTelegram, session: str):
        self.t, self.state = tg_, session or "fresh"
        self.session = SimpleNamespace(save=lambda: self.state)

    async def connect(self): self.t.calls.append("connect")
    async def disconnect(self): self.t.calls.append("disconnect")

    async def send_code_request(self, phone):
        self.t.calls.append(("send_code", phone))
        self.state = "awaiting-code"
        return SimpleNamespace(phone_code_hash="hash-1")

    async def sign_in(self, phone=None, code=None, phone_code_hash=None, password=None):
        if password is not None:
            if self.state != "awaiting-password":
                raise RuntimeError("password step out of order")
            if password != self.t.password:
                raise PasswordHashInvalidError()
            self.state = "authorised"
            return
        assert self.state == "awaiting-code" and phone_code_hash == "hash-1"
        if code == "00000":
            raise PhoneCodeExpiredError()
        if code != "12345":
            raise PhoneCodeInvalidError()
        if self.t.password:
            self.state = "awaiting-password"
            raise SessionPasswordNeededError()
        self.state = "authorised"

    async def get_me(self):
        return SimpleNamespace(id=777, first_name="Bob", last_name="Lim", username="boblim")

    async def log_out(self):
        self.t.calls.append(("log_out", self.state))


def run(coro):
    return asyncio.run(coro)


def test_login_without_2fa():
    store, t = MemoryStore(), FakeTelegram()
    assert run(tg.start_login(store, t.factory, "+65 9123-4567")) == "code"
    assert ("send_code", "+6591234567") in t.calls
    assert tg.state(store) == "code"
    assert b"6591234567" not in store.row["pending_phone_enc"]  # kept encrypted between steps
    assert run(tg.submit_code(store, t.factory, " 12 345 ")) == "logged_in"
    row = store.load()
    assert tg.state(store) == "logged_in" and row["user_id"] == 777 and row["display_name"] == "Bob Lim"
    assert row["phone_hint"] == "+65 ••••4567"
    assert tg.decrypt(row["session_enc"]) == "authorised"
    assert row["pending_step"] is None and row["pending_session_enc"] is None


def test_login_with_2fa_and_a_wrong_password():
    store, t = MemoryStore(), FakeTelegram(password="s3cret")
    run(tg.start_login(store, t.factory, "+6591234567"))
    assert run(tg.submit_code(store, t.factory, "12345")) == "password"
    with pytest.raises(tg.LoginError, match="password isn't right"):
        run(tg.submit_password(store, t.factory, "nope"))
    assert tg.state(store) == "password"
    assert run(tg.submit_password(store, t.factory, "s3cret")) == "logged_in"
    assert "s3cret" not in repr(store.row)


def test_wrong_and_expired_codes():
    store, t = MemoryStore(), FakeTelegram()
    run(tg.start_login(store, t.factory, "+6591234567"))
    with pytest.raises(tg.LoginError, match="isn't right"):
        run(tg.submit_code(store, t.factory, "11111"))
    assert tg.state(store) == "code"  # can try again
    with pytest.raises(tg.LoginError, match="expired"):
        run(tg.submit_code(store, t.factory, "00000"))
    assert tg.state(store) == "logged_out"


def test_pending_login_lapses():
    store, t = MemoryStore(), FakeTelegram()
    run(tg.start_login(store, t.factory, "+6591234567"))
    store.row["pending_at"] = datetime.now(timezone.utc) - timedelta(minutes=tg.PENDING_MINUTES + 1)
    assert tg.state(store) == "logged_out"
    with pytest.raises(tg.LoginError, match="lapsed"):
        run(tg.submit_code(store, t.factory, "12345"))


def test_logout_ends_the_session_on_telegram():
    store, t = MemoryStore(), FakeTelegram()
    run(tg.start_login(store, t.factory, "+6591234567"))
    run(tg.submit_code(store, t.factory, "12345"))
    run(tg.logout(store, t.factory))
    assert ("log_out", "authorised") in t.calls
    assert tg.state(store) == "logged_out" and store.row["session_enc"] is None and store.row["user_id"] is None


def test_bad_phone_numbers():
    for bad in ("", "12", "call me", "+65 9123 4567 ext 2"):
        with pytest.raises(tg.LoginError, match="country code"):
            tg.normalise_phone(bad)
    assert tg.normalise_phone("6591234567") == "+6591234567"


def test_selection_modes():
    inc, exc = {"1"}, {"2"}
    assert [tg.wanted("all", p, inc, exc) for p in "123"] == [True, True, True]
    assert [tg.wanted("only", p, inc, exc) for p in "123"] == [True, False, False]
    assert [tg.wanted("all_except", p, inc, exc) for p in "123"] == [True, False, True]


def test_same_origin_posts():
    h = {b"host": b"tealeaves.example.com"}
    assert same_origin(h)  # no Origin or Referer: a script, not another site's page
    assert same_origin({**h, b"origin": b"https://tealeaves.example.com"})
    assert not same_origin({**h, b"origin": b"https://evil.example.net"})
    assert not same_origin({**h, b"origin": b"null"})
    assert same_origin({**h, b"referer": b"https://tealeaves.example.com/import"})
    assert not same_origin({**h, b"referer": b"https://evil.example.net/page"})
    assert same_origin({b"host": b"10.0.0.5:8080", b"x-forwarded-host": b"tealeaves.example.com",
                        b"origin": b"https://tealeaves.example.com"})
