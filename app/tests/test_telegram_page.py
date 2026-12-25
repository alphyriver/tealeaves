"""The Telegram page (#38): a switch per chat, three answers for new chats, chats grouped with the most recent
8 first, search and Show, and the question about new chats when the answer is Ask me.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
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


def test_the_page_groups_chats_and_lists_the_latest_eight(conn, logged_in):
    for i in range(12):
        _dialog(conn, f"d{i}", title=f"Person {i:02}", last=NOW - timedelta(days=i))
    _dialog(conn, "g1", kind="group", title="Climbing group", members=9)
    _dialog(conn, "g2", kind="group", title="Everyone", members=400)
    _dialog(conn, "c1", kind="channel", title="News")
    _mode(conn, "only")
    conn.execute("UPDATE telegram_dialogs SET include = true WHERE platform_chat_id IN ('d0', 'g1')")
    conn.commit()
    page = _client().get("/telegram").text
    direct = page.split('id="g-direct"')[1].split("</section>")[0]
    assert direct.count('name="pid"') == 8 and "Person 00" in direct and "Person 08" not in direct
    assert "1 pulled of 12" in direct and 'href="/telegram?open=direct#g-direct">See all 12 one-to-one chats</a>' in direct
    groups = page.split('id="g-group"')[1].split("</section>")[0]
    assert "Over 50 members" in groups and "Too big to pull" in groups and "1 pulled of 2" in groups
    other = page.split('id="g-other"')[1].split("</section>")[0]
    assert "News" not in other and "Show the 1 chat in this group" in other
    assert re.search(r'value="skip" checked', page)  # only = Leave it out

    full = _client().get("/telegram?open=direct").text.split('id="g-direct"')[1].split("</section>")[0]
    assert full.count('name="pid"') == 12 and "See all" not in full and "1–12 of 12" in full
    assert 'href="/telegram#g-direct">Show the most recent 8 again</a>' in full
    found = _client().get("/telegram?q=person 1").text
    assert found.count('name="pid"') == 2 and "Pull all shown" in found  # Person 10 and 11
    pulled = _client().get("/telegram?show=pulled").text
    assert pulled.count('name="pid"') == 2 and "Pulled (2)" in pulled


def test_pulled_says_how_far_each_chat_got(conn, logged_in):
    from test_reading_pages import _seed
    _seed(conn)
    pid = conn.execute("SELECT platform_chat_id FROM chats LIMIT 1").fetchone()[0]
    last = conn.execute("SELECT max(sent_at) FROM messages").fetchone()[0]
    conn.execute("DELETE FROM telegram_dialogs")
    _dialog(conn, pid, title="Mei", last=last, include=True)
    _dialog(conn, "new1", title="Not yet", include=True)
    _dialog(conn, "off1", title="Off")
    _mode(conn, "ask")
    conn.commit()
    page = _client().get("/telegram?open=direct").text
    row = lambda name: page.split(f"{name}<")[1].split("</tr>")[0]  # noqa: E731
    assert "Up to date" in row("Mei") and "Waits for the next pull" in row("Not yet") and "Not pulled" in row("Off")
    conn.execute("UPDATE telegram_dialogs SET last_message_at = %s WHERE platform_chat_id = %s",
                 (last + timedelta(days=40), pid))
    conn.commit()
    page = _client().get("/telegram?open=direct").text
    assert f"Pulled up to {last:%-d %b %Y}" in row("Mei")
    conn.execute("UPDATE telegram_dialogs SET include = false, exclude = true WHERE platform_chat_id = %s", (pid,))
    conn.commit()
    page = _client().get("/telegram?open=direct").text
    assert "Kept, no longer pulled" in row("Mei")


def test_switching_and_answering_from_the_page(conn, logged_in):
    from tealeaves import config as cfg
    from tealeaves import telegram_account as tg
    _dialog(conn, "1", title="Old friend")
    _dialog(conn, "2", title="Hana Sato", first_seen=NOW - timedelta(hours=1))
    _dialog(conn, "3", kind="group", title="Book club", members=14, first_seen=NOW - timedelta(hours=1))
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    _mode(conn, "ask")
    conn.commit()
    c = _client()
    page = " ".join(c.get("/telegram").text.split())
    assert "2 new chats aren't pulled yet: Hana Sato and Book club. Pull them from now on?" in page
    assert ">Pull both</button>" in page and 'href="#chats">Choose below</a>' in page

    r = c.post("/telegram/chats/pull", data={"which": "waiting", "on": "1"}, follow_redirects=False)
    assert "2+chats+will+be+pulled" in r.headers["location"]
    assert tg.selection(conn)[0] == {"2", "3"} and "Pull both" not in c.get("/telegram").text

    r = c.post("/telegram/chats/pull", data={"pid": "1", "on": "1", "q": "old"}, follow_redirects=False)
    assert r.headers["location"] == "/telegram?q=old#chats"
    assert "1" in tg.selection(conn)[0]
    c.post("/telegram/chats/pull", data={"which": "shown", "on": "0", "q": "hana"})
    assert tg.selection(conn) == ({"1", "3"}, {"2"})

    c.post("/telegram/new-chats", data={"answer": "pull"})
    assert cfg.Config.load(conn).get("import.platforms.telegram.selection") == "all_except"
    assert "Pick one of the three" in c.post("/telegram/new-chats", data={"answer": "maybe"}).text
    c.post("/telegram/nightly", data={"on": "1"})
    page = c.get("/telegram").text
    assert "Stop pulling every night" in page and "<dt>Next pull</dt>" in page


def test_import_counts_the_chats_a_pull_fetches_in_every_mode(conn, logged_in):
    from tealeaves import telegram_account as tg
    for pid, inc, exc in (("1", True, False), ("2", False, True), ("3", False, False)):
        _dialog(conn, pid, include=inc, exclude=exc)
    _dialog(conn, "9", kind="channel")
    assert [tg.pulled_count(conn, m, 50) for m in ("all", "all_except", "only", "ask")] == [3, 2, 1, 1]


def test_an_open_group_and_a_search_page_through_the_chats(conn, logged_in, monkeypatch):
    """#269: See all pages through a group instead of opening it whole, and each group keeps its own page."""
    from tealeaves.api import app as web
    monkeypatch.setattr(web, "LIST_PAGE", 5)
    for i in range(12):
        _dialog(conn, f"d{i}", title=f"Person {i:02}", last=NOW - timedelta(days=i))
    for i in range(7):
        _dialog(conn, f"g{i}", kind="group", title=f"Group {i:02}", members=5, last=NOW - timedelta(days=i))
    conn.commit()
    section = lambda page, key: page.split(f'id="g-{key}"')[1].split("</section>")[0]  # noqa: E731
    first = section(_client().get("/telegram?open=direct").text, "direct")
    assert first.count('name="pid"') == 5 and "1–5 of 12" in first and "Person 04" in first
    assert 'href="/telegram?open=direct&amp;page_direct=2#g-direct" rel="next"' in first
    last = section(_client().get("/telegram?open=direct&page_direct=3").text, "direct")
    assert last.count('name="pid"') == 2 and "11–12 of 12" in last and "Person 11" in last
    assert section(_client().get("/telegram?open=direct&page_direct=99").text, "direct") == last  # past the end
    # a search pages each group on its own, and each group's pager keeps the other's page
    found = _client().get("/telegram?q=0&page_group=2").text
    assert "1–5 of 11" in section(found, "direct")  # Person 00 to 10 have a 0; 11 hasn't
    groups = section(found, "group")
    assert "6–7 of 7" in groups and 'href="/telegram?page_direct' not in groups
    # switching one chat comes back to its group, page and search
    res = _client().post("/telegram/chats/pull", data={"pid": "g6", "on": "1", "q": "0", "page_group": "2", "at": "group"},
                         follow_redirects=False)
    assert res.headers["location"] == "/telegram?q=0&page_group=2#g-group"
