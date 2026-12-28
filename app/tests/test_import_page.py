"""Import (#223): Telegram's connection, Pull now and nightly pulls, then the export steps and the upload, with
Disconnect alone at the end; and which chats a pull fetches (#38). The old addresses redirect here.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime.now(timezone.utc)


@pytest.fixture()
def logged_in(monkeypatch):
    from tealeaves import telegram_account as tg
    monkeypatch.setattr(tg, "api_credentials", lambda: (1, "hash"))
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    monkeypatch.setattr(tg.DbStore, "load", lambda self: {"session_enc": "x", "phone_hint": "+65 •••• 4821",
                                                         "logged_in_at": NOW - timedelta(days=2)})
    return monkeypatch


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _dialog(conn, pid, kind="direct", title=None, members=None, last=NOW, include=False, exclude=False,
            first_seen=None):
    conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at,
                                                  include, exclude, first_seen_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                 (pid, kind, title or f"Chat {pid}", members, last, include, exclude, first_seen or NOW - timedelta(days=30)))


def _mode(conn, mode):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", mode)


def test_without_keys_the_page_says_where_each_goes_and_which_is_missing(conn, tmp_path, monkeypatch):
    """#401: the page alone gets someone with a new install to the phone number."""
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    page = _client().get("/import").text
    assert page.count('<span class="named-tag"><code>TELEGRAM_API_') == 2   # a name and its tag wrap together
    assert page.count("Not found</span></span>") == 2 and "docker compose up -d" in page and "session.key" not in page
    # with a #, a link to the address the page already has only jumps; without one, a browser loads the page again
    assert '<a href="/import">Load this page again.</a>' in page and 'name="phone"' not in page
    (tmp_path / "telegram_api_id").write_text("abc")
    (tmp_path / "telegram_api_hash").write_text("0a1b")
    page = _client().get("/import").text
    assert "<code>TELEGRAM_API_ID</code> <span class=\"tag\">Not a number</span>" in page
    assert "<code>TELEGRAM_API_HASH</code> <span class=\"tag agree\">Found</span>" in page and "0a1b" not in page
    (tmp_path / "telegram_api_id").write_text("12345")
    page = _client().get("/import").text
    assert 'name="phone"' in page and "TELEGRAM_API_ID" not in page


def test_the_page_and_the_guide_say_the_same_about_the_keys():
    """Both name the lines example.env has, the same command, and where the older install keeps them."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    template = (root / "app/tealeaves/api/templates/import.html").read_text()
    guide = (root / "docs/guides/importing.md").read_text()
    env = (root / "docker/example.env").read_text()
    for said in ("https://my.telegram.org/apps", "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "docker compose up -d",
                 "app/docker-compose.yml", "phone number"):
        assert said in template and said in guide, said
    assert "\n# TELEGRAM_API_ID=" in env and "\n# TELEGRAM_API_HASH=" in env  # so both say to remove the #
    from tealeaves import keys
    assert {"telegram_api_id", "telegram_api_hash"} <= set(keys.OUTSIDE)  # the files the page names


def test_the_page_and_the_docs_name_the_same_things_to_export():
    """#435: without its account information, an export doesn't say which messages are the owner's."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for name in ("app/tealeaves/api/templates/import.html", "docs/guides/importing.md", "docs/install/first-steps.md"):
        text = " ".join(re.sub(r"<[^>]+>|[*\"]", "", (root / name).read_text()).split())  # as read, on one line
        for said in ("Tick Account information, so the export says which messages are yours, and personal chats and "
                     "private groups.", "Machine-readable JSON"):
            assert said in text, (name, said)


def test_the_three_answers_and_the_switches(conn):
    from tealeaves import config as cfg
    from tealeaves import telegram_account as tg
    assert tg.wanted("ask", "1", {"1"}, set()) and not tg.wanted("ask", "2", set(), set())
    assert [tg.policy(m) for m in ("all", "all_except", "ask", "only")] == ["pull", "pull", "ask", "skip"]
    for pid in ("1", "2", "3"):
        _dialog(conn, pid)
    _mode(conn, "all")
    mode = tg.set_pull(conn, ["2"], False, "all")  # the old "pull everything" becomes all_except, 2 off
    assert mode == "all_except" == cfg.Config.load(conn).get("import.platforms.telegram.selection")
    assert tg.selection(conn) == (set(), {"2"})
    tg.set_pull(conn, ["2", "3"], True, mode)
    assert tg.selection(conn) == ({"2", "3"}, set())
    tg.set_policy(conn, "ask")
    assert cfg.Config.load(conn).get("import.platforms.telegram.selection") == "ask"
    assert cfg.get_state(conn, "telegram_ask_since")


def test_new_chats_are_asked_about_only_after_the_first_pull(conn):
    from tealeaves import telegram_account as tg
    _dialog(conn, "1", first_seen=NOW - timedelta(days=30))
    _dialog(conn, "2", title="Hana", first_seen=NOW - timedelta(hours=2))
    _dialog(conn, "3", kind="group", title="Book club", members=14, first_seen=NOW - timedelta(hours=1))
    _dialog(conn, "4", kind="group", title="Huge", members=900, first_seen=NOW - timedelta(hours=1))
    _dialog(conn, "5", title="Said no", exclude=True, first_seen=NOW - timedelta(hours=1))
    _dialog(conn, "6", kind="channel", title="News", first_seen=NOW - timedelta(hours=1))
    assert tg.waiting_new_chats(conn, 50) == []  # never pulled: everything is new, picked from the list
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    assert tg.waiting_new_chats(conn, 50) == [("3", "Book club"), ("2", "Hana")]


def test_import_counts_the_chats_a_pull_fetches_in_every_mode(conn, logged_in):
    from tealeaves import telegram_account as tg
    for pid, inc, exc in (("1", True, False), ("2", False, True), ("3", False, False)):
        _dialog(conn, pid, include=inc, exclude=exc)
    _dialog(conn, "9", kind="channel")
    assert [tg.pulled_count(conn, m, 50) for m in ("all", "all_except", "only", "ask")] == [3, 2, 1, 1]


def test_the_connection_comes_first_and_disconnect_last(conn, logged_in):
    page = " ".join(_client().get("/import").text.split())
    order = [page.index(x) for x in ('id="telegram"', ">Get my chat list</button>", 'id="upload"', 'id="export-file"', "Export chat history",
                                     'id="disconnect"', '<button class="danger">Disconnect Telegram</button>')]
    assert order == sorted(order) and page.count('class="danger"') == 1
    assert "connected as +65 •••• 4821 since" in page and "None has finished yet." in page and "Pulls run only when you ask." in page
    assert ">Pull now</button>" not in page  # Telegram's list hasn't been read yet
    _dialog(conn, "1")
    _dialog(conn, "2")
    _mode(conn, "only")
    conn.commit()
    assert "No chat is chosen yet" in _client().get("/import").text
    conn.execute("UPDATE telegram_dialogs SET include = true WHERE platform_chat_id = '1'")
    conn.commit()
    page = _client().get("/import").text
    assert "Get my chat list" not in page and "A pull brings in only what you chose: 1 chat." in page and ">Pull now</button>" in page


def test_nightly_pulls_are_switched_here(conn, logged_in):
    from tealeaves import config as cfg
    c = _client()
    page = c.post("/import/nightly", data={"on": "1"}).text
    assert "Nightly pulls are on." in page and ">Stop nightly pulls</button>" in page and "Pulls run every day at 03:00, UTC time." in page
    assert cfg.Config.load(conn).get("import.platforms.telegram.api_pull") is True
    assert "Nightly pulls are off." in c.post("/import/nightly", data={"on": "0"}).text


def test_the_page_says_what_a_pull_is_doing(conn, logged_in):
    from tealeaves import config as cfg
    conn.execute("""INSERT INTO imports (platform, source, status, started_at, finished_at, messages_new)
                    VALUES ('telegram', 'api', 'done', now() - interval '40 days', now() - interval '40 days', 1)""")
    conn.execute("""INSERT INTO imports (platform, source, status, chats_total, chats_done)
                    VALUES ('telegram', 'api', 'running', 9, 2)""")
    conn.commit()
    page = " ".join(_client().get("/import").text.split())
    assert "Pulling the chat list" in page and "2 of 9 chats done. 0 new messages so far." in page and "Pull now" not in page
    assert 'href="/chats#imports">Follow the pull</a>' in page and 'href="/import/history?show=pulls">See past pulls</a>' in page
    conn.execute("UPDATE imports SET status = 'done', finished_at = now()")
    conn.commit()
    _client().post("/import/pull")
    page = _client().get("/import").text
    assert "A pull is starting." in page and "Pull now" not in page
    conn.execute("""INSERT INTO imports (platform, source, status, started_at, finished_at, messages_new, chats_total)
                    VALUES ('telegram', 'api', 'done', now(), now(), 214, 12)""")
    cfg.set_state(conn, "telegram_pull_started_for", cfg.get_state(conn, "telegram_pull_requested_at"))
    conn.commit()
    assert "brought 214 messages from 12 chats." in _client().get("/import").text


def test_new_chats_waiting_link_to_the_decision(conn, logged_in):
    _dialog(conn, "1", include=True, first_seen=NOW - timedelta(days=30))
    _dialog(conn, "2", title="Hana Sato", first_seen=NOW - timedelta(hours=1))
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    _mode(conn, "ask")
    conn.commit()
    page = " ".join(_client().get("/import").text.split())
    assert '1 new chat is waiting for a decision.</p> <a class="button-link" href="/chats#new">Decide on it</a>' in page
