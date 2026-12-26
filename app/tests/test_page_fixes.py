"""Small page fixes: the kept-out chats list, the Life events count, a running pull's count on the Import
page and its "new" marks. Needs DATABASE_URL (see conftest.py)."""
import os
import re

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@needs_db
def test_a_deleted_chat_offers_allow_again_and_cannot_be_deleted_twice(conn):
    from tealeaves import chats as chat_store
    from test_reading_pages import _seed
    _seed(conn)
    chat_id = conn.execute("SELECT id FROM chats LIMIT 1").fetchone()[0]
    chat_store.delete(conn, chat_id, keep_out=True)
    conn.commit()
    client = _client()
    page = client.get("/chats?show=out").text
    kept = page.split('id="chatlist"')[1].split("</table>")[0]
    assert f'action="/chats/{chat_id}/include-again"' in kept and "Include again" in kept
    assert f"/chats/{chat_id}/delete" not in kept and "Remove" not in kept
    res = client.get(f"/chats/{chat_id}/delete", follow_redirects=False)
    assert res.status_code == 303 and "already+deleted" in res.headers["location"]


@needs_db
def test_life_events_count_leaves_out_import_notes(conn):
    conn.execute("INSERT INTO annotations (at, kind, text) VALUES (now(), 'import', 'a'), (now(), 'import', 'b'), "
                 "(now(), 'life_event', 'moved house')")
    conn.commit()
    page = _client().get("/").text
    assert re.search(r'<span>Life events</span><span class="count">1</span>', page)


@needs_db
def test_telegram_page_counts_a_running_pull_and_marks_only_later_chats_new(conn, monkeypatch):
    from tealeaves import telegram_account as tg
    from test_reading_pages import _seed
    monkeypatch.setattr(tg, "api_credentials", lambda: (1, "hash"))
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    from datetime import datetime, timezone
    monkeypatch.setattr(tg.DbStore, "load", lambda self: {"session_enc": "x", "phone": "+6500000000", "name": "Me",
                                                         "username": "me", "logged_in_at": datetime.now(timezone.utc)})
    _seed(conn)
    iid = conn.execute("INSERT INTO imports (platform, source) VALUES ('telegram', 'api') RETURNING id").fetchone()[0]
    conn.execute("UPDATE messages SET import_id = %s WHERE id IN (SELECT id FROM messages ORDER BY id LIMIT 40)", (iid,))
    conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, first_seen_at) VALUES
                    ('1', 'direct', 'First listing', now() - interval '3 hours'),
                    ('2', 'direct', 'Also first listing', now() - interval '3 hours'),
                    ('3', 'direct', 'Started later', now())""")
    conn.commit()
    page = _client().get("/import").text
    now = page.split('id="pulls"')[1].split('</div>')[0]  # the running pull counts what it has stored (#38)
    assert "Pulling the chat list" in now and "40 new messages" in now
    assert '<a href="/import/history?show=pulls">See past pulls</a>' in page
    page = _client().get("/chats").text
    assert re.search(r"Started later\s*<span class=\"n\">new</span>", page)
    assert not re.search(r"First listing\s*<span class=\"n\">new</span>", page)
