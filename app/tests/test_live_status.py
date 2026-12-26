"""The Status page keeps itself current (static/live.js): what the server gives it to work with.

The script itself is checked in a browser during development; here: the polling pace follows whether the
worker is busy, a running import reports what it has stored so far, and the blocks carry the keys the
script matches on. Needs DATABASE_URL (see conftest.py).
"""
import os
import re

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _status():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get("/status").text


def _every(page: str) -> str:
    return re.search(r'class="key live-note"[^>]*data-live-every="(\d+)"', page).group(1)


@needs_db
def test_polls_slowly_when_idle_and_quickly_when_busy(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    page = _status()
    assert _every(page) == "60"
    assert 'src="/static/live.js?v=' in page
    for key in ("lede", "steps", "queue", "live-say"):
        assert f'data-key="{key}"' in page, key
    assert 'class="dropzone"' not in page  # uploading is on the Import page (#36)
    assert 'data-key="imports"' not in page  # the imports table moved to Chats (#222)

    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('cpu', 'classify', 'test')")
    conn.commit()
    assert _every(_status()) == "10"


@needs_db
def test_a_running_import_shows_what_it_has_stored(conn):
    from test_reading_pages import _seed
    _seed(conn)
    iid = conn.execute("INSERT INTO imports (platform, source) VALUES ('telegram', 'api') RETURNING id").fetchone()[0]
    conn.execute("UPDATE messages SET import_id = %s WHERE id IN (SELECT id FROM messages ORDER BY id LIMIT 25)", (iid,))
    conn.commit()
    page = _status()
    assert "A Telegram pull is running: 25 new messages so far." in page
    assert "Pulling from Telegram: 25 new so far" in page
    assert _every(page) == "10"
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    chats = TestClient(app).get("/chats").text  # the table is on Chats, and asks for itself while the pull runs
    row = chats.split(f'data-import="{iid}"')[1].split("</tr>")[0]
    assert 'data-status="running"' in chats and "Running" in row and ">25</td>" in row
    assert 'hx-get="/chats/imports" hx-trigger="every 10s"' in chats
    part = TestClient(app).get("/chats/imports").text
    assert f'data-import="{iid}"' in part and "<main>" not in part  # the section alone
    conn.execute("UPDATE imports SET status = 'done', finished_at = now() WHERE id = %s", (iid,))
    conn.commit()
    assert "hx-trigger" not in TestClient(app).get("/chats/imports").text  # nothing runs: it stops asking


def test_live_script_is_served():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    res = TestClient(app).get("/static/live.js")
    assert res.status_code == 200 and "visibilitychange" in res.text
