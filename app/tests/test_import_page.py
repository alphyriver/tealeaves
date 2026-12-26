"""Uploading an export on Add chats (#36, #223), and the contents list in five labelled groups (#221).

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _groups(page: str) -> list[tuple[str, list[str]]]:
    """(label, entries) for each labelled group of the contents (#221)."""
    nav = page.split('aria-label="Contents"')[1].split("</nav>")[0]
    out = []
    for part in nav.split('<div class="group" role="group"')[1:]:
        key = re.search(r'aria-labelledby="(contents-[a-z]+)"', part).group(1)
        label = re.search(rf'<p class="group-label" id="{key}">([^<]+)</p>', part).group(1)
        out.append((label, re.findall(r"<span>([^<]+)</span>", part.split("</ol>")[0])))
    return out


def test_contents_list_has_five_labelled_groups(conn):
    page = _client().get("/add-chats").text
    assert _groups(page) == [("Reading", ["Overview", "People", "You", "Ask", "Life events"]),
                             ("Your chats", ["Chats", "Add chats"]),
                             ("Sharing", ["Waiting and sent", "Connected apps"]),
                             ("Quality", ["Checks", "Analysis log"]),
                             ("System", ["Status", "Settings"])]
    assert re.search(r'href="/add-chats" aria-current="page"', page)
    assert "People counts are" not in page  # the counts say what they count, beside each entry


def test_overview_and_status_are_each_current_on_their_own_address(conn):
    home, status = _client().get("/").text, _client().get("/status").text
    assert re.search(r'href="/" aria-current="page">\s*<span>Overview', home)
    assert 'href="/status" aria-current' not in home
    assert re.search(r'href="/status" aria-current="page">\s*<span>Status', status)
    assert 'href="/" aria-current' not in status


def test_moved_addresses_redirect_for_good(conn):
    client = _client()
    r = client.get("/integrations", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "/apps"
    r = client.get("/integrations/calls?page=2", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "/apps/calls?page=2"
    r = client.post("/integrations/tokens/5/revoke", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "/apps/tokens/5/revoke"  # a POST stays a POST
    assert client.get("/integrationsx", follow_redirects=False).status_code == 404
    assert "Connected apps" in client.get("/integrations").text


def test_contents_counts_say_what_they_count(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO outbound_pending (job_type, destination, payload, replacements) VALUES ('person_labels', 'outside', '{}', '[]')")
    conn.commit()
    nav = _client().get("/add-chats").text.split('aria-label="Contents"')[1].split("</nav>")[0]
    assert re.search(r'<span class="count">\d+ tracked</span>', nav)
    assert '<span class="count waiting">1<span class="visually-hidden"> waiting</span></span>' in nav


def test_status_holds_neither_the_upload_form_nor_the_imports(conn):
    page = _client().get("/status").text
    assert 'type="file"' not in page and 'id="imports"' not in page and 'id="runs"' not in page
    chats = _client().get("/chats").text  # the imports moved to Chats (#222)
    assert 'id="imports"' in chats and '<a class="button-link" href="/add-chats">Add chats</a>' in chats


def test_upload_lands_in_the_inbox_and_returns_to_add_chats(conn, tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    tmp_path = inbox
    c = _client()
    r = c.post("/add-chats", files={"file": ("result.json", b'{"chats": {"list": []}}', "application/json")},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/add-chats?uploaded=1#upload"
    assert [p.name.endswith("-result.json") for p in tmp_path.iterdir()] == [True]
    r = c.post("/add-chats", files={"file": ("notes.txt", b"x", "text/plain")}, follow_redirects=False)
    assert r.headers["location"] == "/add-chats?upload_error=not_export#upload"
    assert "Export saved." in c.get("/add-chats?uploaded=1").text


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
    r = raw.post("/add-chats", files={"file": ("result.json", b"{}", "application/json")}, follow_redirects=False)
    assert r.status_code == 500 and list(inbox.iterdir()) == []


def test_add_chats_without_telegram_access(conn, monkeypatch):
    from tealeaves import telegram_account as tg
    monkeypatch.setattr(tg, "api_credentials", lambda: None)
    page = _client().get("/add-chats").text
    assert "chats come in as uploaded exports only" in page
    assert 'id="upload"' in page and 'id="disconnect"' not in page
