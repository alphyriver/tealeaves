"""First-run and error states (#56): what each page says on a new install, and when something goes wrong.

- Status, People, Chats, Life events and Privacy on an empty install.
- The model server not answering: summaries pause instead of failing, Status says so, and they carry on.
- Telegram signing tealeaves out: the pull stops, the session is forgotten, pulls pause until you log in again.
- Telegram asking to wait: Status and Telegram say until when.
- An upload that isn't a Telegram export, a damaged zip, or one already imported: said at once.
- An export refused by the importer: listed with the imports, with why.
- The Claude budget used up: Privacy says what waits and until when, and the requests carry on when there is room.
Needs DATABASE_URL (see conftest.py).
"""
import asyncio
import hashlib
import html
import io
import os
import re
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(page):
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "pseudonym.key").write_text(Fernet.generate_key().decode())
    (d / "session.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(d))
    return d


# ---------------------------------------------------------------- a new install

def test_a_new_install_says_how_to_start(conn, secrets):
    c = _client()
    status = _flat(c.get("/").text)
    assert "Nothing has been read yet." in status and "Upload an export" in status
    assert "Connect Telegram" not in status  # no API access set up: the page says so and links to how
    assert "needs API access set up on the server first" in status
    assert '<a href="/import#telegram">Set up API access</a>' in c.get("/").text
    (secrets / "telegram_api_id").write_text("1")
    (secrets / "telegram_api_hash").write_text("x")
    assert 'href="/import#telegram">Connect Telegram' in c.get("/").text

    assert "No people yet. People appear here once a chat is imported." in _flat(c.get("/people").text)
    chats = _flat(c.get("/chats").text)
    assert "No chats yet. Every chat you pull from Telegram or upload as an export is listed here" in chats
    assert "0 chats" not in chats
    assert "No life events yet." in _flat(c.get("/events").text)
    assert "Nothing has been sent yet. When something is sent" in _flat(c.get("/requests").text)


# ---------------------------------------------------------------- the model server

def _llm(handler, outside=False):
    from tealeaves import config as cfg
    from tealeaves.llm import LLM
    llm = LLM(cfg.Config(cfg.DEFAULTS))
    llm.http = httpx.Client(base_url="http://gateway", transport=httpx.MockTransport(handler))
    llm._gateway = lambda direct: httpx.Client(base_url="http://gateway", transport=httpx.MockTransport(handler))
    return llm, (llm.outside_alias if outside else llm.local_alias)


@pytest.mark.parametrize("answer, down", [
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")), True),
    (lambda r: httpx.Response(502, text="bad gateway"), True),
    (lambda r: httpx.Response(500, text='{"error": "litellm.APIConnectionError: Connection refused"}'), True),
    (lambda r: httpx.Response(500, text='{"error": "context length exceeded"}'), False),
])
def test_which_failures_mean_the_model_server_is_down(monkeypatch, answer, down):
    from tealeaves import llm as llm_mod
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    llm, alias = _llm(answer)
    with pytest.raises(llm_mod.LLMError) as e:
        llm.chat(alias, [{"role": "user", "content": "hi"}], with_names=False)
    assert isinstance(e.value, llm_mod.ModelServerDown) is down


def test_a_outside_outage_is_not_the_model_server(monkeypatch):
    from tealeaves.privacy import outbound
    from tealeaves import llm as llm_mod
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    llm, alias = _llm(lambda r: httpx.Response(503, text="overloaded"), outside=True)
    with pytest.raises(llm_mod.LLMError) as e:
        llm.chat(alias, [{"role": "user", "content": "hi"}], with_names=False, gate=outbound.GATE)
    assert not isinstance(e.value, llm_mod.ModelServerDown)


def test_summaries_pause_while_the_model_server_is_down_and_carry_on(conn, secrets, monkeypatch):
    from tealeaves import health, jobs, worker
    from tealeaves.llm import ModelServerDown

    jid = jobs.enqueue(conn, "session_summary", {"session_id": 1})
    conn.commit()
    calls = []

    def down(*a, **k):
        calls.append(1)
        raise ModelServerDown("the model gateway isn't answering: ConnectError")

    monkeypatch.setattr(worker, "run_job", down)
    monkeypatch.setattr(worker, "start_run", lambda *a: None)
    monkeypatch.setattr(worker, "finish_run", lambda *a, **k: None)
    worker.loop("gpu", threading.Event(), once=True)
    status, attempts, after = conn.execute("SELECT status, attempts, run_after FROM jobs WHERE id = %s",
                                           (jid,)).fetchone()
    assert status == "pending" and attempts == 0 and after > datetime.now(timezone.utc)  # the try didn't count
    assert health.waiting(conn) and len(calls) == 1

    page = _flat(_client().get("/").text)
    assert "Summaries are paused: the model server isn't answering." in page
    assert "It hasn't answered since this server started." in page and "Check again now" in page
    r = _client().post("/model-server/check", follow_redirects=False)
    assert r.status_code == 303
    assert not health.waiting(conn)  # the worker may try at once

    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (jid,))
    conn.commit()

    def answers(_conn, _c, llm, *_a, **_k):
        llm.answered.add(llm.local_alias)
        return {"ok": True}

    monkeypatch.setattr(worker, "run_job", answers)
    worker.loop("gpu", threading.Event(), once=True)
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (jid,)).fetchone()[0] == "done"
    s = health.state(conn)
    assert s["down_since"] is None and s["last_ok"] is not None
    assert "Summaries are paused" not in _client().get("/").text


# ---------------------------------------------------------------- Telegram

def _telegram_client(authorised=True, fail_with=None):
    from telethon.tl.types import User

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def is_user_authorized(self):
            return authorised

        async def get_me(self):
            if fail_with:
                raise fail_with
            return SimpleNamespace(id=1)

        async def iter_dialogs(self):
            yield SimpleNamespace(entity=User(id=42, first_name="Ana", is_self=False, bot=False),
                                  date=datetime(2020, 1, 1, tzinfo=timezone.utc))

        async def iter_messages(self, entity, min_id=0, **kwargs):
            if False:
                yield None

    return Client


class AuthKeyUnregisteredError(Exception):
    """Named like Telethon's: the session was ended from another device."""


@pytest.mark.parametrize("client", [
    _telegram_client(authorised=False),
    _telegram_client(fail_with=AuthKeyUnregisteredError("gone")),
])
def test_telegram_signing_tealeaves_out_pauses_pulls(conn, secrets, monkeypatch, client):
    import telethon
    from tealeaves import config as cfg
    from tealeaves import importer_service
    from tealeaves import telegram_account as tg
    from tealeaves.importers import telegram_api

    (secrets / "telegram_api_id").write_text("1")
    (secrets / "telegram_api_hash").write_text("x")
    tg.DbStore(conn).save(session_enc=tg.encrypt("session"), display_name="Owner",
                          logged_in_at=datetime.now(timezone.utc))
    conn.commit()
    monkeypatch.setattr(telethon, "TelegramClient", client)
    monkeypatch.setattr(telegram_api, "load_session", lambda conn=None: "")
    res = asyncio.run(telegram_api.pull(conn, cfg.Config.load(conn)))
    assert res["status"] == "signed_out"
    status, error = conn.execute("SELECT status, error FROM imports ORDER BY id DESC LIMIT 1").fetchone()
    assert status == "failed" and error.startswith("signed out")
    assert tg.state(tg.DbStore(conn)) == "logged_out" and tg.signed_out_at(conn)
    assert importer_service.run_api_pull(cfg.Config.load(conn))["status"] == "paused"

    c = _client()
    assert "Telegram signed tealeaves out. Pulls are paused." in _flat(c.get("/").text)
    assert 'href="/import#telegram">Log in again' in c.get("/").text
    tele = _flat(c.get("/import").text)
    assert "Telegram signed tealeaves out." in tele and "Log in below to carry on." in tele
    assert "Log in to Telegram" in tele

    tg.DbStore(conn).save(session_enc=tg.encrypt("new"), logged_in_at=datetime.now(timezone.utc))
    conn.commit()
    assert "signed tealeaves out" not in c.get("/").text  # logged in again: nothing to say


def test_telegram_asking_to_wait_is_said_with_when_it_carries_on(conn, secrets):
    from tealeaves import config as cfg
    from tealeaves.importers import telegram_api

    telegram_api.set_flood_wait(conn, 4 * 60)
    page = _flat(_client().get("/").text)
    assert re.search(r"Waiting [45] minutes, as Telegram asked\. Telegram limits how fast chats can be read\. "
                     r"The pull carries on by itself at (\d+ \w{3}, )?\d\d:\d\d\.", page)   # dated after midnight
    telegram_api.set_flood_wait(conn, None)
    assert cfg.get_state(conn, "telegram_flood_wait") is None
    assert "as Telegram asked" not in _client().get("/").text


# ---------------------------------------------------------------- uploads

@pytest.fixture
def inbox(tmp_path, monkeypatch, secrets):
    d = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {d}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return d


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


def _post(c, name, body):
    return c.post("/import", files={"file": (name, body, "application/octet-stream")}, follow_redirects=False)


def test_an_upload_that_is_not_an_export_is_said_at_once(conn, inbox):
    c = _client()
    for name, body, verdict in [
        ("notes.txt", b"x", "not_export"),
        ("result.json", b'{"tasks": []}', "not_export"),
        ("photos.zip", _zip({"photo.jpg": b"x"}), "not_export"),
        ("export.zip", b"PK\x03\x04 cut short", "bad_zip"),
        ("page.html", b"<html><body>hello</body></html>", "not_export"),
    ]:
        r = _post(c, name, body)
        assert r.headers["location"] == f"/import?upload_error={verdict}#upload", name
    assert [p for p in inbox.iterdir() if not p.name.startswith(".")] == []
    page = _flat(c.get("/import?upload_error=not_export").text)
    assert "That file isn't a Telegram export. Upload the result.json from a Telegram Desktop export" in page
    assert "Choose another file" in page
    assert "That zip can't be opened." in _flat(c.get("/import?upload_error=bad_zip").text)


def test_an_export_already_imported_is_said_with_its_date(conn, inbox):
    body = b'{"chats": {"list": []}}'
    conn.execute("""INSERT INTO imports (platform, source, file_name, file_hash, status, finished_at)
                    VALUES ('telegram', 'desktop_json', 'result.json', %s, 'done', '2026-12-17 10:00+08')""",
                 (hashlib.sha256(body).hexdigest(),))
    conn.commit()
    c = _client()
    for name, data in [("result.json", body), ("export.zip", _zip({"ChatExport/result.json": body}))]:
        r = _post(c, name, data)
        assert r.headers["location"] == "/import?duplicate=17+Dec+2026#upload", name
    page = _flat(c.get(r.headers["location"]).text)
    assert "This export was already imported on 17 Dec 2026. Nothing new was found in it." in page
    assert _post(c, "result.json", b'{"chats": {"list": [], "about": "other"}}').headers["location"] == "/import?uploaded=1#upload"


def test_one_messages_html_is_saved_as_an_export_folder(conn, inbox):
    page = b'<html><head><title>Exported Data</title></head><body><div class="history"></div></body></html>'
    r = _post(_client(), "messages.html", page)
    assert r.headers["location"] == "/import?uploaded=1#upload"
    (folder,) = [p for p in inbox.iterdir() if not p.name.startswith(".")]
    assert folder.is_dir() and (folder / "messages.html").read_bytes() == page
    from tealeaves.importer_service import _candidates
    assert _candidates(inbox) == [folder]


def test_an_export_the_importer_refuses_is_listed_with_why(conn, inbox, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves import importer_service
    monkeypatch.setattr(importer_service.time, "sleep", lambda s: None)
    inbox.mkdir()
    (inbox / "locked.zip").write_bytes(_zip({"photo.jpg": b"x"}))
    importer_service.scan_inbox(cfg.Config.load(conn))
    status, error, name = conn.execute("SELECT status, error, file_name FROM imports").fetchone()
    assert (status, name) == ("failed", "locked.zip")
    assert error == "not a Telegram export: no result.json or messages.html in it"
    assert "not a Telegram export" in _flat(_client().get("/chats").text)


# ---------------------------------------------------------------- the Claude budget

def test_a_used_up_budget_says_what_waits_and_until_when(conn, secrets):
    from tealeaves import config as cfg
    from tealeaves.privacy import outbound
    for i in range(2):
        conn.execute("""INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES
                        ('gpu', 'person_labels', '{}', %s, 'waiting_budget')""", (f"k{i}",))
    conn.execute("INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens) "
                 "VALUES ('outside', 'outside-reader', 'person_labels', 900, 200)")
    cfg.set_ui_setting(conn, "analysis.outside.monthly_token_budget", 1000)
    cfg.set_ui_setting(conn, "analysis.routes.person_labels", "outside")
    conn.commit()
    page = _flat(_client().get("/requests").text)
    first = (datetime.now(timezone.utc).replace(day=1) + timedelta(days=32)).replace(day=1)
    assert ("This month's outside model budget is used up. How someone comes across (2 requests) wait until the budget "
            f"resets on {first:%-d %b}.") in page
    assert "Raise the budget" in page

    c = cfg.Config.load(conn)
    assert outbound.release_budget_waits(conn, c) == 0  # still no room
    cfg.set_ui_setting(conn, "analysis.outside.monthly_token_budget", 5000)
    assert outbound.release_budget_waits(conn, cfg.Config.load(conn)) == 2
    assert conn.execute("SELECT count(*) FROM jobs WHERE status = 'pending'").fetchone()[0] == 2
    conn.commit()
    assert "budget is used up" not in _client().get("/requests").text
