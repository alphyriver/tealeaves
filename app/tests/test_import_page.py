"""The Import page (issue #36): uploads moved off Status, and the contents list in three groups.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _groups(page: str) -> list[list[str]]:
    nav = page.split('aria-label="Contents"')[1].split("</nav>")[0]
    return [re.findall(r"<span>([^<]+)</span>", ol) for ol in nav.split("<ol>")[1:]]


def test_contents_list_has_three_groups(conn):
    page = _client().get("/import").text
    assert _groups(page) == [["Status", "People", "You", "Ask", "Life events", "Checks", "Analysis log"],
                             ["Chats", "Telegram", "Import"],
                             ["Privacy", "Integrations", "Settings"]]
    assert re.search(r'href="/import" aria-current="page"', page)
    assert "People counts are" not in page  # the counts say what they count, beside each entry


def test_contents_counts_say_what_they_count(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO outbound_pending (job_type, destination, payload, replacements) VALUES ('person_labels', 'outside', '{}', '[]')")
    conn.commit()
    nav = _client().get("/import").text.split('aria-label="Contents"')[1].split("</nav>")[0]
    assert re.search(r'<span class="count">\d+ tracked</span>', nav)
    assert '<span class="count waiting">1 waiting</span>' in nav


def test_status_no_longer_holds_the_upload_form(conn):
    page = _client().get("/").text
    assert 'class="dropzone"' not in page
    assert '<a href="/import">Add an export</a>' in page
    assert 'id="imports"' in page


def test_upload_lands_in_the_inbox_and_returns_to_import(conn, tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    tmp_path = inbox
    c = _client()
    r = c.post("/import", files={"file": ("result.json", b'{"chats": {"list": []}}', "application/json")},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/import?uploaded=1"
    assert [p.name.endswith("-result.json") for p in tmp_path.iterdir()] == [True]
    r = c.post("/import", files={"file": ("notes.txt", b"x", "text/plain")}, follow_redirects=False)
    assert r.headers["location"] == "/import?upload_error=not_export"
    assert "Export saved." in c.get("/import?uploaded=1").text


def test_an_upload_whose_check_fails_leaves_nothing_behind(conn, tmp_path, monkeypatch):
    from tealeaves.importers import upload_check
    inbox = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))

    def broken(conn, path, suffix):
        raise OSError("disk trouble")
    monkeypatch.setattr(upload_check, "check", broken)
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    raw = TestClient(app, raise_server_exceptions=False)
    r = raw.post("/import", files={"file": ("result.json", b"{}", "application/json")}, follow_redirects=False)
    assert r.status_code == 500 and list(inbox.iterdir()) == []


def test_import_page_shows_the_pull_and_recent_uploads(conn, monkeypatch):
    from tealeaves import telegram_account as tg
    from test_reading_pages import _seed
    monkeypatch.setattr(tg, "api_credentials", lambda: (1, "hash"))
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    monkeypatch.setattr(tg.DbStore, "load", lambda self: {"phone_hint": "+65 •••• 4821",
                                                         "logged_in_at": datetime.now(timezone.utc)})
    _seed(conn)
    pull = conn.execute("INSERT INTO imports (platform, source) VALUES ('telegram', 'api') RETURNING id").fetchone()[0]
    conn.execute("UPDATE messages SET import_id = %s WHERE id IN (SELECT id FROM messages ORDER BY id LIMIT 12)",
                 (pull,))
    conn.execute("""INSERT INTO imports (platform, source, file_name, status, messages_new)
                    VALUES ('telegram', 'desktop_json', 'ChatExport.zip', 'done', 397)""")
    conn.commit()
    page = _client().get("/import").text
    assert "Connected as +65 •••• 4821" in page
    assert "A pull is running now: 12 new messages so far." in page
    assert re.search(r"<button class=\"primary\" disabled>Pull now</button>", page)
    uploads = page.split("<h2>Recent uploads</h2>")[1].split("</table>")[0]
    assert "ChatExport.zip" in uploads and "397" in uploads and "Telegram pull" not in uploads


def test_import_page_without_telegram_access(conn, monkeypatch):
    from tealeaves import telegram_account as tg
    monkeypatch.setattr(tg, "api_credentials", lambda: None)
    page = _client().get("/import").text
    assert "chats come in as uploaded exports only" in page
    assert "No exports uploaded yet." in page
