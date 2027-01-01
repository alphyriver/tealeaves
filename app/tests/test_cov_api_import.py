"""The Telegram API pull (importers/telegram_api.py) against a fake Telethon client: which chats are pulled and
which only listed, message kinds, FloodWait, a session Telegram ended, other failures, the encrypted session
file and the terminal login. Telethon's own types build the chats; nothing reaches the network.

Needs DATABASE_URL (see conftest.py) except where noted.
"""
import asyncio
import os
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves import telegram_account as tg
from tealeaves.importers import telegram_api as ta

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

START = datetime(2020, 1, 1, tzinfo=timezone.utc)


@pytest.fixture()
def secrets(tmp_path, monkeypatch):
    d = tmp_path / "secrets"
    d.mkdir()
    for name in ("session.key", "pseudonym.key"):
        (d / name).write_text(Fernet.generate_key().decode())
    (d / "telegram_api_id").write_text("12345\n")
    (d / "telegram_api_hash").write_text("abcdef\n")
    monkeypatch.setenv("SECRETS_DIR", str(d))
    return d


def _msg(i, sid=42, text=None, **kw):
    base = dict(id=i, date=START + timedelta(minutes=i), sender_id=sid, message=text if text is not None else f"m{i}",
                media=None, voice=None, sticker=None, photo=None, video=None, edit_date=None, reply_to=None,
                fwd_from=None, sender=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _entities():
    from telethon.tl.types import Channel, Chat, User
    return {
        "ana": User(id=42, first_name="Ana", last_name="Lee", is_self=False, bot=False),
        "me": User(id=1, first_name="Me", is_self=True),
        "bot": User(id=7, first_name="Weather", bot=True),
        "hikers": Chat(id=100, title="Hikers", photo=None, participants_count=5, date=None, version=1),
        "club": Channel(id=200, title="Club", photo=None, date=None, megagroup=True),
        "secret": Channel(id=201, title="Hidden members", photo=None, date=None, megagroup=True),
        "news": Channel(id=300, title="News", photo=None, date=None),
        "crowd": Chat(id=400, title="Crowd", photo=None, participants_count=80, date=None, version=1),
        "off": User(id=43, first_name="Switched", last_name="Off", is_self=False, bot=False),
        "gone": User(id=44, first_name="Deleted", is_self=False, bot=False),
        "forgot": User(id=45, first_name="Forgotten", is_self=False, bot=False),
    }


class FakeTelegram:
    """Plays Telegram for one pull: dialogs, histories by chat id, and optional trouble."""

    def __init__(self, dialogs, histories, authorised=True, flood_on=None, fail=None, hang=None):
        self.dialogs, self.histories, self.hang = dialogs, histories, hang
        self.authorised, self.flood_on, self.fail = authorised, flood_on, fail
        self.flooded = False
        self.me = SimpleNamespace(id=1)
        self.min_ids: list[tuple[int, int]] = []
        self.client_args = None

    def client_class(self):
        t = self

        class Client:
            def __init__(self, session, api_id, api_hash, **kw):
                t.client_args = (api_id, api_hash, kw)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def is_user_authorized(self):
                return t.authorised

            async def get_me(self):
                return t.me

            async def iter_dialogs(self):
                if t.fail:
                    raise t.fail
                for ent in t.dialogs:
                    yield SimpleNamespace(entity=ent, date=START)

            async def get_participants(self, ent, limit=0):
                if ent.id == 201:
                    raise RuntimeError("ChatAdminRequiredError")
                return SimpleNamespace(total=3)

            async def iter_messages(self, ent, min_id=0, **kw):
                from telethon.errors import FloodWaitError
                t.min_ids.append((ent.id, min_id))
                for m in t.histories.get(ent.id, []):
                    if m.id <= min_id:
                        continue
                    if ent.id == t.flood_on and not t.flooded and m.id > 2:
                        t.flooded = True
                        raise FloodWaitError(request=None, capture=5)
                    yield m
                if t.hang is not None:  # Telegram goes quiet mid-chat
                    t.hang.set()
                    await asyncio.sleep(3600)
        return Client


@pytest.fixture()
def telegram(monkeypatch, secrets):
    import telethon

    def use(fake: FakeTelegram):
        monkeypatch.setattr(telethon, "TelegramClient", fake.client_class())
        return fake
    monkeypatch.setattr(ta, "load_session", lambda conn=None: "")
    return use


def _run(conn, c=None, started_by=None):
    return asyncio.run(ta.pull(conn, c or cfg.Config.load(conn), started_by=started_by))


# --- small pieces, no database ----------------------------------------------------------------------

def test_message_kinds_and_senders():
    from telethon.tl.types import MessageActionChatCreate, MessageService, PeerUser
    assert ta._msg(_msg(1, voice=True, media=object())).media_type == "voice_message"
    assert ta._msg(_msg(2, sticker=True, media=object())).media_type == "sticker"
    assert ta._msg(_msg(3, photo=True, media=object())).media_type == "photo"
    assert ta._msg(_msg(4, video=True, media=object())).media_type == "video_file"
    assert ta._msg(_msg(5, media=object())).media_type == "file"
    plain = ta._msg(_msg(6, text="", sender=SimpleNamespace(first_name="Ana", last_name="Lee"),
                         reply_to=SimpleNamespace(reply_to_msg_id=3), fwd_from=object(),
                         edit_date=START + timedelta(days=1)))
    assert plain.media_type is None and plain.body is None  # an empty text keeps no body
    assert plain.sender_platform_id == "user42" and plain.sender_name == "Ana Lee"
    assert plain.reply_to == "3" and plain.forwarded and plain.edited_at == START + timedelta(days=1)
    channel_post = ta._msg(_msg(7, sid=-100200, sender=SimpleNamespace(title="Club")))
    assert channel_post.sender_platform_id == "-100200" and channel_post.sender_name == "Club"
    assert ta._msg(_msg(8, sid=None)).sender_platform_id is None
    svc = ta._msg(MessageService(id=9, peer_id=PeerUser(42), date=START, from_id=PeerUser(42),
                                 action=MessageActionChatCreate(title="x", users=[1])))
    assert svc.media_type == "service" and svc.body == "MessageActionChatCreate"


def test_chat_kinds_follow_the_telethon_type():
    e = _entities()
    assert [ta._kind(e[k]) for k in ("ana", "me", "bot", "hikers", "club", "news")] == \
        ["direct", "saved", "bot", "group", "group", "channel"]
    assert ta._kind(SimpleNamespace(id=1)) == "group"  # anything unknown is treated as a group
    assert ta._peer_id(e["club"]) == "200"


def test_signed_out_errors_are_told_apart_by_name():
    from telethon.errors import SessionRevokedError
    assert ta.signed_out_error(ta.SignedOut("x")) and ta.signed_out_error(SessionRevokedError(request=None))
    assert not ta.signed_out_error(ConnectionError("network"))


def test_the_session_file_is_encrypted_and_read_back(secrets):
    p = ta.save_session("1Aabc-session", secrets)
    assert p.read_bytes() != b"1Aabc-session" and oct(p.stat().st_mode & 0o777) == "0o600"
    assert ta.load_session() == "1Aabc-session"


# --- pulls, with a database -------------------------------------------------------------------------

@needs_db
def test_a_pull_keeps_what_your_account_is_called(conn, telegram):
    """#548, also a name it had before."""
    from tealeaves.privacy import own_names
    fake = telegram(FakeTelegram([], {}))
    for last, names in (("Quillfeather", None), ("Marl", [SimpleNamespace(username="zmarl")])):
        fake.me = SimpleNamespace(id=1, first_name="Zephyrine", last_name=last, username="zquill", usernames=names)
        assert _run(conn)["status"] == "done"
    assert own_names.known(conn) == (["Zephyrine Quillfeather", "Zephyrine Marl"], ["zquill", "zmarl"])


@needs_db
def test_a_pull_fetches_wanted_chats_and_only_lists_the_rest(conn, telegram):
    from tealeaves.privacy.forget import suppression_key
    e = _entities()
    # Switched Off is ticked off on the Chats page, Deleted is a chat you deleted, Forgotten a forgotten person
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, exclude) VALUES ('43', 'direct', 'x', true)")
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, deleted_at, skipped_reason) "
                 "VALUES ('telegram', '44', 'direct', now(), 'deleted')")
    pid = conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('F', now()) RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                 (pid, suppression_key("telegram", "user45")))
    conn.commit()
    histories = {
        42: [_msg(i, sid=42 if i % 2 else 1) for i in range(1, 121)],  # more than one page of 100
        100: [_msg(i, sid=50) for i in range(1, 4)],
        200: [_msg(1, sid=51)],
        201: [_msg(1, sid=52)],
        43: [_msg(1, sid=43)],
    }
    fake = telegram(FakeTelegram(list(e.values()), histories))
    res = _run(conn, started_by="pull_now")
    assert res["status"] == "done" and res["messages_new"] == 120 + 3 + 1 + 1
    assert fake.client_args == (12345, "abcdef", {"flood_sleep_threshold": 0, "receive_updates": False})

    iid = res["import_id"]
    row = conn.execute("SELECT status, source, started_by, chats_total, chats_done, current_chat, chats_skipped "
                       "FROM imports WHERE id = %s", (iid,)).fetchone()
    # wanted: Ana, me, bot, Hikers, Club, Hidden members, News, Crowd (8); not Switched Off, Deleted or Forgotten
    assert row == ("done", "api", "pull_now", 8, 8, None, 4)
    fetched = {cid for cid, _ in fake.min_ids}
    assert fetched == {42, 100, 200, 201}  # saved, bot, channel and the 80-person group are never fetched
    # every chat seen is listed on the Chats page, a deleted chat without its title, but not a forgotten person's (#584)
    dialogs = dict(conn.execute("SELECT platform_chat_id, title FROM telegram_dialogs").fetchall())
    assert set(dialogs) == {"42", "1", "7", "100", "200", "201", "300", "400", "43", "44"}
    assert dialogs["42"] == "Ana Lee" and dialogs["44"] is None
    counts = dict(conn.execute("SELECT platform_chat_id, member_count FROM telegram_dialogs").fetchall())
    assert counts["200"] == 3 and counts["201"] is None and counts["400"] == 80
    reasons = dict(conn.execute("SELECT platform_chat_id, skipped_reason FROM chats").fetchall())
    assert reasons["300"] == "channel" and reasons["400"] == "group_size>50" and reasons["7"] == "bot"
    assert reasons["1"] == "saved_messages" and reasons["42"] is None
    assert conn.execute("SELECT member_count_source FROM chats WHERE platform_chat_id = '100'").fetchone()[0] == "api"
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me").fetchone()[0] == 60
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0] == 1


@needs_db
def test_a_second_pull_starts_after_the_recheck_window(conn, telegram):
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    cfg.set_ui_setting(conn, "import.edit_recheck_days", 0)
    conn.commit()
    histories = {42: [_msg(i) for i in range(1, 6)]}
    telegram(FakeTelegram([e["ana"]], histories))
    _run(conn)
    histories[42].append(_msg(6))
    fake = telegram(FakeTelegram([e["ana"]], histories))
    res = _run(conn)
    assert fake.min_ids == [(42, 5)] and res["messages_new"] == 1


@needs_db
def test_floodwait_keeps_the_page_in_hand_waits_and_carries_on(conn, telegram, monkeypatch):
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    waits = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds, *a, **kw):
        if seconds >= 1:
            waits.append((seconds, cfg.get_state(conn, "telegram_flood_wait")["seconds"],
                          conn.execute("SELECT count(*) FROM messages").fetchone()[0]))
            return
        await real_sleep(seconds, *a, **kw)
    monkeypatch.setattr(ta.asyncio, "sleep", fake_sleep)
    fake = telegram(FakeTelegram([e["hikers"]], {100: [_msg(i, sid=50) for i in range(1, 6)]}, flood_on=100))
    res = _run(conn)
    assert res["status"] == "done" and res["messages_new"] == 5
    # the two messages fetched before the FloodWait were stored, then the pull slept and went on from there
    assert waits == [(20, 20, 2)] and fake.min_ids == [(100, 0), (100, 2)]
    assert cfg.get_state(conn, "telegram_flood_wait") is None


@needs_db
def test_a_cancelled_pull_keeps_the_page_in_hand_and_closes_as_stopped(conn, telegram):
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    c = cfg.Config.load(conn)

    async def cancel_partway():
        reached = asyncio.Event()
        telegram(FakeTelegram([e["hikers"], e["ana"]], {100: [_msg(1, sid=50)], 42: [_msg(i) for i in (1, 2, 3)]},
                              hang=reached))
        task = asyncio.create_task(ta.pull(conn, c))
        await reached.wait()  # hangs after the first chat (Hikers), with its one message still in hand
        task.cancel()
        return await task
    res = asyncio.run(cancel_partway())
    assert res["status"] == "stopped" and res["messages_new"] == 1
    row = conn.execute("SELECT status, error, chats_total, chats_done, current_chat FROM imports").fetchone()
    assert row == ("failed", ta.STOPPED, 2, 0, None)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0] == 1


@needs_db
def test_a_session_telegram_ended_pauses_pulls(conn, telegram):
    tg.DbStore(conn).save(session_enc=tg.encrypt("old"), user_id=1)
    conn.commit()
    telegram(FakeTelegram([], {}, authorised=False))
    res = _run(conn)
    assert res["status"] == "signed_out" and res["messages_new"] == 0
    status, error = conn.execute("SELECT status, error FROM imports WHERE id = %s", (res["import_id"],)).fetchone()
    assert status == "failed" and error == ta.SIGNED_OUT
    assert tg.logged_in_session(conn) is None and tg.signed_out_at(conn) is not None
    assert cfg.get_state(conn, "telegram_signed_out")["why"] == "SignedOut"

    from telethon.errors import SessionRevokedError
    telegram(FakeTelegram([], {}, fail=SessionRevokedError(request=None)))
    assert _run(conn)["status"] == "signed_out"
    assert cfg.get_state(conn, "telegram_signed_out")["why"] == "SessionRevokedError"


@needs_db
def test_any_other_failure_is_recorded_and_raised(conn, telegram):
    telegram(FakeTelegram([], {}, fail=ConnectionError("network down")))
    with pytest.raises(ConnectionError):
        _run(conn)
    status, error, done = conn.execute("SELECT status, error, chats_done FROM imports").fetchone()
    assert status == "failed" and "network down" in error and done == 0


@needs_db
def test_a_stale_floodwait_note_is_cleared_and_a_failure_to_clear_it_is_harmless(conn, telegram, monkeypatch):
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    ta.set_flood_wait(conn, 30)  # left behind by a pull that crashed while waiting
    assert cfg.get_state(conn, "telegram_flood_wait")["seconds"] == 30
    telegram(FakeTelegram([e["ana"]], {42: [_msg(1)]}))
    assert _run(conn)["status"] == "done"
    assert cfg.get_state(conn, "telegram_flood_wait") is None

    ta.set_flood_wait(conn, 30)

    def cannot_clear(conn_, seconds):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(ta, "set_flood_wait", cannot_clear)
    res = _run(conn)
    assert res["status"] == "done"  # the pull's own outcome stands


@needs_db
def test_a_pull_off_the_main_thread_runs_without_a_signal_handler(conn, telegram):
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    telegram(FakeTelegram([e["ana"]], {42: [_msg(1), _msg(2)]}))
    c = cfg.Config.load(conn)
    out = {}
    th = threading.Thread(target=lambda: out.update(asyncio.run(ta.pull(conn, c))))
    th.start()
    th.join(30)
    assert out["status"] == "done" and out["messages_new"] == 2


@needs_db
def test_the_session_comes_from_the_database_before_the_old_file(conn, secrets):
    ta.save_session("from-file", secrets)
    assert ta.load_session(conn) == "from-file"  # nobody logged in on the Import page yet
    tg.DbStore(conn).save(session_enc=tg.encrypt("from-db"))
    assert ta.load_session(conn) == "from-db"


@needs_db
def test_the_terminal_login_stores_the_session_in_the_database_and_a_file(conn, secrets, monkeypatch, capsys):
    import telethon

    class Client:
        def __init__(self, session, api_id, api_hash):
            self.args = (api_id, api_hash)
            self.session = SimpleNamespace(save=lambda: "1Anew-session")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def start(self):
            assert self.args == (12345, "abcdef")

        async def get_me(self):
            return SimpleNamespace(id=777, first_name="Bob", last_name=None, username="bob", phone="6591234567")
    monkeypatch.setattr(telethon, "TelegramClient", Client)
    out = secrets / "out"
    out.mkdir()
    asyncio.run(ta.interactive_login(out))
    assert "Logged in as user id 777" in capsys.readouterr().out
    row = tg.DbStore(conn).load()
    assert tg.decrypt(row["session_enc"]) == "1Anew-session"
    assert (row["user_id"], row["display_name"], row["username"], row["phone_hint"]) == \
        (777, "Bob", "bob", "+65 ••••4567")
    assert tg.decrypt((out / ta.SESSION_FILE).read_bytes()) == "1Anew-session"
