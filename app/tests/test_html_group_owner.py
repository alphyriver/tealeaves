"""Who you are in an HTML export of a group, which has names only (#541). Invented names only.
Needs DATABASE_URL (see conftest.py).
"""
import json
import os

import pytest

from tealeaves import config as cfg
from tealeaves import own_accounts
from tealeaves.importers import telegram_desktop, telegram_html

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _page(title, senders):
    messages = "".join(
        f'<div class="message default" id="message{i}"><div class="body"><div class="date details" '
        f'title="01.12.2026 09:{i:02d}:00">09:{i:02d}</div><div class="from_name">{name}</div>'
        f'<div class="text">hello</div></div></div>' for i, name in enumerate(senders, 1))
    return f'<div class="page_header"><div class="text bold">{title}</div></div><div class="history">{messages}</div>'


@pytest.fixture()
def load(conn, tmp_path):
    def load(senders, title="Book club", names=()):
        folder = tmp_path / f"export{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        (folder / "messages.html").write_text(_page(title, senders))
        c = cfg.Config.load(conn)
        c.data["me"]["names"] = list(names)
        res = telegram_html.import_dir(conn, folder, c)
        conn.commit()
        return res
    return load


def _one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    conn.commit()
    return row and row[0]


def _owner(conn, res):
    return _one(conn, "SELECT report->>'owner' FROM imports WHERE id = %s", res["import_id"])


def _mine(conn):
    return _one(conn, "SELECT count(*) FROM messages WHERE is_me")


GROUP = ["Sam Orlo", "Kai Moreau", "Robin Vale"]


def test_a_group_by_itself_says_it_cannot_tell_also_where_a_json_export_named_you(conn, load, tmp_path):
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"personal_information": {"user_id": 11}, "chats": {"list": [
        {"name": "Kai Moreau", "type": "personal_chat", "id": 22, "messages": [
            {"id": 1, "type": "message", "date": "2026-12-01T09:00:00", "from": "Sam Orlo", "from_id": "user11",
             "text": "hi"}]}]}}))
    telegram_desktop.import_file(conn, path, cfg.Config.load(conn))
    conn.commit()
    res = load(GROUP)
    # a name alone is no proof: nobody is taken for you, and nobody is joined
    assert _owner(conn, res) == "unknown" and _mine(conn) == 1
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Sam Orlo'") == 1


@pytest.mark.parametrize("names", [["Sam Orlo"], []])
def test_no_notice_where_a_name_of_yours_is_there(conn, load, names):
    if not names:  # not set now, but a one-to-one chat showed it before
        load(["Sam Orlo", "Kai Moreau"], title="Kai Moreau")
    res = load(GROUP, names=names)
    assert _owner(conn, res) is None and _mine(conn) >= 1


def test_no_notice_where_nobody_there_can_be_you(conn, load):
    res = load(["Kai Moreau", "Kai Moreau"], title="Kai Moreau")
    assert _owner(conn, res) is None and _mine(conn) == 0


def test_the_page_says_what_to_do_and_doing_it_works(conn, load):
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    res = load(GROUP)
    page = TestClient(app).get(f"/import/history/{res['import_id']}").text.replace("&#39;", "'")
    assert "An HTML export has names only" in page and "Account information" not in page
    res = load(GROUP + ["Kai Moreau"], names=["Sam Orlo"])  # a newer export of the chat
    # A contact can have your name, so its page asks (#550), and a yes makes the earlier messages yours too
    assert _owner(conn, res) is None and _mine(conn) == 0
    asked, = own_accounts.open_questions(conn)
    own_accounts.say_yes(conn, cfg.Config.load(conn), asked["id"], asked["shown"])
    conn.commit()
    assert asked["name"] == "Sam Orlo" and _mine(conn) == 1
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Sam Orlo'") == 0
