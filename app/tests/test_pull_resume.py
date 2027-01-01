"""A Telegram pull stopped by a restart keeps what it fetched, and the next one carries on from there.

Drives importers.telegram_api.pull against a fake Telethon client: one direct chat whose history is served
oldest first. The first run is cancelled partway (what a SIGTERM does), the second resumes from the last
stored message. Needs DATABASE_URL (see conftest.py).
"""
import asyncio
import os
import signal
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

START = datetime(2020, 1, 1, tzinfo=timezone.utc)


def _message(i: int) -> SimpleNamespace:
    return SimpleNamespace(id=i, date=START + timedelta(minutes=i), sender_id=42 if i % 2 else 1, message=f"m{i}",
                           media=None, edit_date=None, reply_to=None, fwd_from=None, sender=None)


def _client(history: int, hang: asyncio.Event | None = None):
    """A stand-in for telethon.TelegramClient serving messages 1..history; with hang set, it stops after
    them and waits, as a pull does while Telegram is slow or a FloodWait runs."""
    from telethon.tl.types import User

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def is_user_authorized(self):
            return True

        async def get_me(self):
            return SimpleNamespace(id=1)

        async def iter_dialogs(self):
            yield SimpleNamespace(entity=User(id=42, first_name="Ana", is_self=False, bot=False), date=START)

        async def iter_messages(self, entity, min_id=0, **kwargs):
            for i in range(min_id + 1, history + 1):
                yield _message(i)
            if hang is not None:
                hang.set()
                await asyncio.sleep(3600)

    return Client


@pytest.fixture()
def telegram(monkeypatch):
    from tealeaves import config as cfg
    from tealeaves import telegram_account
    from tealeaves.importers import telegram_api

    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "1")
    monkeypatch.setattr(telegram_api, "load_session", lambda conn=None: "")
    monkeypatch.setattr(telegram_account, "logged_in_session", lambda conn: "session")
    return monkeypatch


@needs_db
def test_a_stopped_pull_keeps_its_messages_and_the_next_carries_on(conn, telegram):
    import telethon
    from tealeaves import config as cfg
    from tealeaves import importer_service
    from tealeaves.importers import telegram_api

    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")  # new chats are pulled
    c = cfg.Config.load(conn)
    reached = asyncio.Event()

    async def stop_partway():
        reached.clear()
        task = asyncio.create_task(telegram_api.pull(conn, c))
        # Wait for the stop point, but not for ever: a pull that fails first would never reach it, and the test
        # used to hang there instead of failing.
        waiting = asyncio.ensure_future(reached.wait())
        await asyncio.wait({task, waiting}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()  # left pending when the pull ends first: cancelled, so teardown has nothing to destroy (#123)
        assert reached.is_set(), f"the pull ended or stalled before the stop point: {task.done() and task.exception()}"
        os.kill(os.getpid(), signal.SIGTERM)  # docker stop
        return await task

    telegram.setattr(telethon, "TelegramClient", _client(150, reached))
    before = signal.getsignal(signal.SIGTERM)
    first = asyncio.run(stop_partway())
    assert first["status"] == "stopped" and first["messages_new"] == 150
    assert signal.getsignal(signal.SIGTERM) == before  # the importer's own handler is back

    status, error, kept = conn.execute(
        "SELECT status, error, messages_new FROM imports WHERE id = %s", (first["import_id"],)).fetchone()
    assert status == "failed" and error == telegram_api.STOPPED and kept == 150
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0] == 1
    assert importer_service.resume_wanted(conn)
    # Status: the one chat was not finished, and no chat is in hand any more (#37).
    assert conn.execute("SELECT chats_total, chats_done, current_chat FROM imports WHERE id = %s",
                        (first["import_id"],)).fetchone() == (1, 0, None)

    telegram.setattr(telethon, "TelegramClient", _client(200))
    second = asyncio.run(telegram_api.pull(conn, c, started_by="resume"))
    assert second["status"] == "done" and second["messages_new"] == 50  # 151..200, nothing fetched twice
    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 200
    assert not importer_service.resume_wanted(conn)
    assert conn.execute("SELECT started_by, chats_total, chats_done, current_chat FROM imports WHERE id = %s",
                        (second["import_id"],)).fetchone() == ("resume", 1, 1, None)


@needs_db
def test_resume_only_after_a_pull_that_kept_something(conn, telegram):
    from tealeaves import importer_service

    def pull(status, error, new):
        conn.execute("INSERT INTO imports (platform, source, status, error, messages_new) "
                     "VALUES ('telegram', 'api', %s, %s, %s)", (status, error, new))

    assert not importer_service.resume_wanted(conn)  # never pulled
    pull("failed", "interrupted: the importer stopped before this import finished", 0)
    assert not importer_service.resume_wanted(conn)  # stopped without progress: may be what kills the importer
    pull("failed", "interrupted: the importer stopped before this import finished", 12)
    assert importer_service.resume_wanted(conn)
    pull("failed", "ConnectionError()", 3)
    assert not importer_service.resume_wanted(conn)  # a real failure waits for the schedule

    telegram.setattr("tealeaves.telegram_account.logged_in_session", lambda conn: None)
    pull("failed", "interrupted: the importer stopped before this import finished", 12)
    assert not importer_service.resume_wanted(conn)  # logged out: nothing to resume with


@needs_db
def test_status_offers_to_resume_the_last_stopped_pull(conn):
    from fastapi.testclient import TestClient
    from tealeaves import config as cfg
    from tealeaves.api.app import app

    for new in (5, 7):
        conn.execute("INSERT INTO imports (platform, source, status, error, messages_new) VALUES "
                     "('telegram', 'api', 'failed', 'interrupted: stopped for a restart', %s)", (new,))
    conn.commit()
    page = TestClient(app).get("/chats").text
    assert page.count("Stopped for a restart") == 2
    assert page.count("Carried on by the next pull.") == 1  # the older one: a later pull picked it up
    assert page.count('action="/import/resume"') == 1  # only the latest pull can be resumed

    cfg.set_state(conn, "telegram_pull_requested_at", "2026-12-19T20:00:00")
    conn.commit()
    page = TestClient(app).get("/chats").text
    assert "Resuming now." in page and 'action="/import/resume"' not in page
