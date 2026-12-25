"""The Chats page: where each chat came from, how far it is imported, exclude with Undo, delete by typing the
chat's name, and the chats kept out of imports. Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import timedelta

import pytest

from test_chat_delete import T0, _chat, _import

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _row(page, title):
    """The table row that starts with this chat's name, tags stripped and spaces collapsed."""
    for tr in page.split("<tr>"):
        text = " ".join(re.sub(r"<[^>]+>", " ", tr).split())
        if text.startswith(title + " "):
            return text
    raise AssertionError(f"no row for {title}")


def _seed(conn):
    _import(conn, "desktop_html", [_chat("h-1", "Ana", "name:Ana", "name:Ana")], "hash-a")
    _import(conn, "api", [_chat("555", "Ben", "user555", "user555"), _chat("556", "Cleo", "user556", "user556")])
    _import(conn, "api", [_chat("h-1", "Ana", "name:Ana", "name:Ana", n=6)])
    ids = {t: conn.execute("SELECT id FROM chats WHERE title = %s", (t,)).fetchone()[0] for t in ("Ana", "Ben", "Cleo")}
    # Telegram knows of newer messages in Ben's chat than are stored, and the pull fetches it.
    conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, last_message_at, include)
                    VALUES ('555', 'direct', 'Ben', %s, true), ('556', 'direct', 'Cleo', %s, true)""",
                 (T0 + timedelta(days=3), T0 + timedelta(minutes=3)))
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "only")
    conn.commit()
    return ids


def test_each_chat_says_where_it_came_from_and_how_far_it_is(conn):
    _seed(conn)
    page = _client().get("/chats").text
    lede = " ".join(page.split())
    assert "3 chats, 14 messages." in lede
    assert "3 have messages from Telegram pulls and 1 from exports you uploaded." in lede
    ana = _row(page, "Ana")
    assert re.search(r"Export, \d+ \w+, and Telegram 6 Imported", ana), ana
    assert "Telegram 4 Partly imported Pulled up to 1 Dec 2026; the rest comes with the next pull." in _row(page, "Ben")
    assert "Telegram 4 Imported" in _row(page, "Cleo")
    assert "Kept out of imports" not in page


def test_the_filter_and_search_narrow_the_table(conn):
    _seed(conn)
    client = _client()
    page = client.get("/chats?show=partly").text.split("</nav>", 1)[1]  # the page, not the contents list
    assert "Ben" in page and "Cleo" not in page and "Ana" not in page
    assert '<option value="partly" selected>Partly imported (1)</option>' in page
    page = client.get("/chats?q=cle").text
    assert "Cleo" in page and "Ben" not in page
    assert "No chats match." in client.get("/chats?q=nobody").text


def test_exclude_acts_at_once_and_undo_brings_it_back(conn):
    ids = _seed(conn)
    client = _client()
    res = client.post(f"/chats/{ids['Ben']}/exclude", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == f"/chats?excluded={ids['Ben']}"
    assert conn.execute("SELECT excluded, skipped_reason FROM chats WHERE id = %s", (ids["Ben"],)).fetchone() == (True, "excluded")
    page = " ".join(client.get(res.headers["location"]).text.split())
    assert "Excluded Ben. Its 4 messages stay stored but are left out of analysis." in page
    assert f'action="/chats/{ids["Ben"]}/allow"' in page
    kept = page.split("Kept out of imports")[1]
    assert "Ben" in kept and "Its 4 messages stay stored" in kept and f"/chats/{ids['Ben']}/delete" in kept
    assert "2 chats, 10 messages." in page  # the excluded chat leaves the main table
    # Excluding again (a second click) stays excluded instead of toggling back.
    client.post(f"/chats/{ids['Ben']}/exclude")
    assert conn.execute("SELECT excluded FROM chats WHERE id = %s", (ids["Ben"],)).fetchone()[0] is True
    res = client.post(f"/chats/{ids['Ben']}/allow", follow_redirects=False)
    assert "Allowed+Ben+again" in res.headers["location"]
    assert conn.execute("SELECT excluded, skipped_reason FROM chats WHERE id = %s", (ids["Ben"],)).fetchone() == (False, None)
    assert "isn%27t+excluded" in client.post(f"/chats/{ids['Ben']}/allow", follow_redirects=False).headers["location"]


def test_excluding_or_allowing_a_direct_chat_works_its_person_out_again(conn):
    """#237: the person's summaries, open loops, topics and labels are queued, so they follow the chats that count."""
    ids = _seed(conn)
    ben = conn.execute("SELECT counterpart_person_id FROM chats WHERE id = %s", (ids["Ben"],)).fetchone()[0]
    client = _client()
    for action in ("exclude", "allow"):
        conn.execute("DELETE FROM jobs")
        conn.commit()
        client.post(f"/chats/{ids['Ben']}/{action}")
        queued = {(t, s.get("person_id")) for t, s in conn.execute("SELECT type, scope FROM jobs")}
        assert {("track_changed", ben), ("open_loops", ben), ("topics", ben), ("person_labels", ben),
                ("rollups", None), ("self_profile", None)} == queued, action


def test_an_excluded_chat_stays_out_of_later_imports(conn):
    ids = _seed(conn)
    _client().post(f"/chats/{ids['Cleo']}/exclude")
    _, stats = _import(conn, "api", [_chat("556", "Cleo", "user556", "user556", n=8)])
    assert stats.chats_skipped == 1
    assert conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (ids["Cleo"],)).fetchone()[0] == 4


def test_delete_asks_for_the_chat_name(conn):
    ids = _seed(conn)
    client = _client()
    page = client.get(f"/chats/{ids['Cleo']}/delete").text
    assert "Delete Cleo?</h1>" in page and "Type <b>Cleo</b> to confirm." in page
    assert "from Telegram pulls" in page and "0 conversations" not in page
    res = client.post(f"/chats/{ids['Cleo']}/delete", data={"confirm": "delete", "keep_out": "1"}, follow_redirects=False)
    assert "Type+the+chat%27s+name" in res.headers["location"]
    assert conn.execute("SELECT deleted_at FROM chats WHERE id = %s", (ids["Cleo"],)).fetchone()[0] is None
    res = client.post(f"/chats/{ids['Cleo']}/delete", data={"confirm": " cleo ", "keep_out": "1"}, follow_redirects=False)
    assert "Deleted+4+messages" in res.headers["location"]
    kept = client.get("/chats").text.split("Kept out of imports")[1]
    assert "Deleted chat" in kept and "Cleo" not in kept and re.search(r"Deleted on \d+ \w+ \d{4}", kept)


def test_the_kept_out_list_shows_eight_then_links_to_all(conn):
    from tealeaves.importers.common import ParsedChat
    _import(conn, "api", [ParsedChat(platform_chat_id=f"x{i}", kind="direct", title=f"Chat {i:02}", member_count=2,
                                     member_count_source="api", counterpart_platform_id=f"u{i}",
                                     counterpart_name=f"Chat {i:02}", messages=[]) for i in range(10)])
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded'")
    conn.commit()
    client = _client()
    kept = client.get("/chats").text.split("Kept out of imports")[1]
    assert kept.count('/allow"') == 8 and "See all 10 chats kept out" in kept
    assert client.get("/chats?kept=all").text.split("Kept out of imports")[1].count('/allow"') == 10


def test_all_chats_kept_out_page_and_keep_the_chat_list(conn, monkeypatch):
    """#269: See all pages through the chats kept out, and the two tables keep each other's page and filters."""
    from tealeaves.api import app as web
    from tealeaves.importers.common import ParsedChat
    monkeypatch.setattr(web, "LIST_PAGE", 4)
    _import(conn, "api", [ParsedChat(platform_chat_id=f"x{i}", kind="direct", title=f"Chat {i:02}", member_count=2,
                                     member_count_source="api", counterpart_platform_id=f"u{i}",
                                     counterpart_name=f"Chat {i:02}", messages=[]) for i in range(10)])
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded'")
    conn.commit()
    client = _client()
    kept = lambda url: client.get(url).text.split("Kept out of imports")[1]  # noqa: E731
    first = kept("/chats?kept=all&q=a+b")
    assert first.count('/allow"') == 4 and "1–4 of 10" in first
    assert 'href="/chats?kept=all&amp;q=a+b&amp;kept_page=2#kept" rel="next"' in first
    last = kept("/chats?kept=all&kept_page=3")
    assert last.count('/allow"') == 2 and "9–10 of 10" in last
    assert kept("/chats?kept=all&kept_page=0") == kept("/chats?kept=all")  # before the start shows the first
    assert '<a href="/chats#kept">Show the first 8 again</a>' in last
    assert 'href="/chats?q=a+b#kept">Show the first 8 again</a>' in first
