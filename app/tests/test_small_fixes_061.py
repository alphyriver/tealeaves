"""0.6.1 small fixes (#97): counts read as English with one of a thing, the Import page links to the full import
list, and the Forget box is required. Needs DATABASE_URL (see conftest.py) except the template check."""
import os
import pathlib
from urllib.parse import unquote_plus

import pytest

from test_chat_delete import _chat, _import

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "templates"


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@needs_db
def test_one_chat_reads_as_one(conn):
    _import(conn, "api", [_chat("555", "Ben", "user555", "user555")])
    page = " ".join(_client().get("/chats").text.split())
    assert "All 1</a>" in page and "4<span class=\"narrow\"> messages." in page


@needs_db
def test_deleting_one_message_says_message(conn):
    _import(conn, "api", [_chat("555", "Ben", "user555", "user555", n=1)])
    chat_id = conn.execute("SELECT id FROM chats WHERE title = 'Ben'").fetchone()[0]
    res = _client().post(f"/chats/{chat_id}/delete", data={"confirm": "Ben", "keep_out": "1"},
                         follow_redirects=False)
    msg = unquote_plus(res.headers["location"])
    assert "Deleted 1 message and" in msg or "Deleted 1 message." in msg, msg


@needs_db
@pytest.mark.parametrize("n, says", [(1, "Its 1 message, from 1 conversation it forms"), (4, "Its 4 messages, from 1 conversation they form")])
def test_the_delete_page_counts_one_conversation(conn, n, says):
    """#587: it said "The 1 conversations they form"."""
    _import(conn, "api", [_chat("555", "Ben", "user555", "user555", n=n)])
    chat_id = conn.execute("SELECT id FROM chats WHERE title = 'Ben'").fetchone()[0]
    sid = conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count, gap_hours, content_hash)
                          SELECT chat_id, min(sent_at), max(sent_at), min(id), max(id), count(*), 3, 'x' FROM messages
                          WHERE chat_id = %s GROUP BY 1 RETURNING id""", (chat_id,)).fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, chat_id, session_id, payload)
                    VALUES ('summary', 'k', 'local', 'reader', '1', %s, %s, '{}')""", (chat_id, sid))
    conn.commit()
    page = _client().get(f"/chats/{chat_id}/delete").text
    messages, conversations = says.split(", from ")
    assert f"<li>{messages}" in page and f"<li>The {conversations}</li>" in page
    assert "The 1 summary or result made from them" in page


@needs_db
def test_refreshing_the_chat_list_counts_one_chat(conn, monkeypatch):
    from tealeaves import telegram_account as tg

    async def one(conn, client):
        return 1

    monkeypatch.setattr(tg, "refresh_dialogs", one)
    res = _client().post("/import/dialogs/refresh", follow_redirects=False)
    assert unquote_plus(res.headers["location"]) == "/chats?msg=Telegram lists 1 chat. Choose which to pull."


@needs_db
def test_import_links_to_past_uploads(conn):
    assert '<a href="/import/history?show=uploads">See past uploads</a>' in _client().get("/import").text


def test_the_forget_box_is_required_and_the_wording_matches_other_pages():
    page = (TEMPLATES / "person.html").read_text()
    assert 'id="confirm-forget" name="confirm" size="10" autocomplete="off" required' in page
    assert "cannot be undone" not in page
