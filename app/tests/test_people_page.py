"""The People page with many people: tracked people first (the 4 that changed most), then everyone else in a table you can
search, filter, sort and page, counting group messages too; and the fairer "Quieter than usual".
Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime.now(timezone.utc)


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _msgs(senders, n, end=NOW, every=timedelta(hours=1)):
    from tealeaves.importers.common import ParsedMessage
    return [ParsedMessage(platform_message_id=str(i + 1), sent_at=end - every * (n - i),
                          sender_platform_id=senders[i % len(senders)][0], sender_name=senders[i % len(senders)][1],
                          body="hi") for i in range(n)]


def _import(conn, chats):
    from tealeaves import config as cfg
    from tealeaves.importers.common import finish_import, start_import, write_chats
    iid = start_import(conn, "telegram", "api", None, None)
    stats = write_chats(conn, "telegram", "api", chats, "user1", iid, cfg.Config.load(conn))
    finish_import(conn, iid, stats, "done", None)
    conn.commit()


def _direct(pid, name, n, **kw):
    from tealeaves.importers.common import ParsedChat
    return ParsedChat(platform_chat_id=pid, kind="direct", title=name, member_count=2, member_count_source="api",
                      counterpart_platform_id=f"u{pid}", counterpart_name=name,
                      messages=_msgs([("user1", "Me"), (f"u{pid}", name)], n, **kw))


def _group(pid, title, members, n):
    from tealeaves.importers.common import ParsedChat
    return ParsedChat(platform_chat_id=pid, kind="group", title=title, member_count=len(members) + 1,
                      member_count_source="api", messages=_msgs([("user1", "Me")] + members, n))


def _person(conn, name):
    return conn.execute("SELECT id FROM persons WHERE display_name = %s", (name,)).fetchone()[0]


def _rows(page):
    """The Everyone else table, one line of text per row, without the checkbox."""
    table = re.sub(r'<td class="pick">.*?</td>', "", page.split('class="register everyone-table')[1].split("</table>")[0])
    return [" ".join(re.sub(r"<[^>]+>", " ", tr).split()) for tr in table.split("<tr>")[2:]]


def test_everyone_else_counts_group_messages_and_filters(conn):
    _import(conn, [_direct("10", "Ana", 40), _group("20", "Climbing", [("u30", "Joanne"), ("u31", "Ken")], 90),
                   _group("21", "Book club", [("u30", "Joanne")], 26)])
    page = _client().get("/people").text
    assert "You track 0 people, out of 3 you have messages with." in " ".join(page.split())
    rows = _rows(page)
    # Joanne: 30 in Climbing + 13 in Book club, all hers; Ana: 20 hers + 20 yours one to one; Ken 30.
    assert rows[0].startswith("Joanne Book club, Climbing 43") and rows[0].endswith(" 2")
    assert rows[1].startswith("Ana One to one 40")
    assert rows[2].startswith("Ken Climbing 30")
    assert 'who=groups#everyone">Only in groups 2</a>' in page
    client = _client()
    assert [r.split()[0] for r in _rows(client.get("/people?who=groups").text)] == ["Joanne", "Ken"]
    assert [r.split()[0] for r in _rows(client.get("/people?who=direct").text)] == ["Ana"]
    assert [r.split()[0] for r in _rows(client.get("/people?sort=name").text)] == ["Ana", "Joanne", "Ken"]
    assert [r.split()[0] for r in _rows(client.get("/people?q=jo").text)] == ["Joanne"]
    assert 'Nobody matches "zz"' in client.get("/people?q=zz").text
    # Ana's bar is half yours, half hers; Joanne's is all hers.
    ana = page.split(">Ana</a>")[1].split("</tr>")[0]
    assert 'class="mine" style="width:46.5%"' in ana and 'class="theirs" style="width:46.5%"' in ana


def test_excluded_people_leave_the_table_until_you_pick_kept_out(conn):
    _import(conn, [_direct("10", "Ana", 40), _direct("11", "Ben", 10)])
    conn.execute("UPDATE persons SET excluded = true WHERE display_name = 'Ben'")
    conn.commit()
    client = _client()
    page = client.get("/people").text
    assert [r.split()[0] for r in _rows(page)] == ["Ana"]
    assert "You track 0 people, out of 1 you have messages with." in " ".join(page.split())
    rows = _rows(client.get("/people?who=excluded").text)
    assert len(rows) == 1 and rows[0].startswith("Ben")
    assert 'who=excluded#everyone">Kept out 1</a>' in page


def test_tracked_shows_four_then_links_to_all(conn):
    _import(conn, [_direct(str(10 + i), f"Person {i}", 20, end=NOW - timedelta(days=i)) for i in range(8)])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name LIKE 'Person %'")
    conn.commit()
    client = _client()
    page = client.get("/people").text
    tracked = page.split('id="tracked"')[1].split('id="everyone"')[0]
    assert tracked.count('<td class="name">') == 4 and "See all 8 tracked people" in tracked
    assert "The 4 that changed most in the last 7 days." in tracked
    page = client.get("/people?tracked=all").text
    assert page.split('id="tracked"')[1].count('class="who"') == 8 and 'id="everyone"' not in page


def test_a_search_finds_the_people_you_track_too(conn, monkeypatch):
    """#587: they aren't among everyone else, so searching for one said that nobody matches."""
    from tealeaves.api.pages import people
    _import(conn, [_direct(str(10 + i), name, 20) for i, name in enumerate(("Ana", "Anton", "Anselm", "Ben"))]
            + [_group("20", "Climbing", [("u30", "Annika")], 9)])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name <> 'Ben'")
    conn.commit()
    client = _client()

    def found(url):
        page = client.get(url).text.split('id="everyone"')[1]
        return " ".join(re.sub(r"<[^>]+>", "", page.split("<p>You track ")[1].split("</p>")[0]).split()) if "<p>You track" in page else None
    page = client.get("/people?q=ana").text
    assert f'<p>You track <a href="/people/{_person(conn, "Ana")}">Ana</a>.</p>' in page and 'Nobody else matches "ana"' in page
    assert found("/people?q=an") == "Ana, Annika, Anselm and Anton."
    assert found("/people?q=an&who=groups") == "Annika." and found("/people?q=ant&who=direct") == "Anton."
    monkeypatch.setattr(people, "TRACKED_FOUND_ROWS", 2)
    assert found("/people?q=an") == "Ana, Annika and 2 more."
    assert found("/people?q=an&who=excluded") is None and found("/people") is None
    page = client.get("/people?q=ben").text
    assert found("/people?q=ben") is None and [r.split()[0] for r in _rows(page)] == ["Ben"]
    assert 'Nobody matches "zz"' in client.get("/people?q=zz").text


def test_all_tracked_people_page_fifty_at_a_time(conn, monkeypatch):
    """#269: See all pages through the tracked people instead of listing them all at once."""
    from tealeaves.api.pages import shared
    monkeypatch.setattr(shared, "LIST_PAGE", 3)
    _import(conn, [_direct(str(10 + i), f"Person {i}", 20, end=NOW - timedelta(days=i)) for i in range(8)])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name LIKE 'Person %'")
    conn.commit()
    client = _client()
    tracked = lambda url: client.get(url).text.split('id="tracked"')[1]  # noqa: E731
    first = tracked("/people?tracked=all")
    assert first.count('class="who"') == 3 and "1–3 of 8" in first and "Person 0" in first
    assert 'href="/people?tracked=all&amp;tracked_page=2#tracked" rel="next"' in first
    last = tracked("/people?tracked=all&tracked_page=3")
    assert last.count('class="who"') == 2 and "7–8 of 8" in last and "Person 7" in last
    assert tracked("/people?tracked=all&tracked_page=40") == last  # a page past the end shows the last
    assert '<a href="/people">Show everyone again</a>' in last


def test_quieter_with_everyone_is_said_once():
    from tealeaves.api import figures
    usual = [30] * 50
    assert figures._quiet(usual + [2, 1]) == (3, 60)
    assert figures._quiet(usual + [30, 28]) is None


@pytest.mark.parametrize("how", ["excluded = true", "skipped_reason = 'size'"], ids=["kept out", "skipped"])
def test_quieter_with_everyone_leaves_out_chats_that_dont_count(conn, how):
    """#309: a chat still busy, but kept out or skipped after some of it was stored, doesn't hide that you went quiet."""
    from tealeaves.api import figures
    # The last Sunday: weeks start on Monday, so early in a week the last two hold little more than one.
    end = NOW - timedelta(days=(NOW.weekday() + 1) % 7)
    _import(conn, [_direct("10", "Ana", 680, end=end - timedelta(days=21), every=timedelta(hours=12)),
                   _direct("11", "Ben", 680, end=end, every=timedelta(hours=12))])
    today = end.date()
    assert figures.everyone_quieter(conn, today, "UTC") is None
    conn.execute(f"UPDATE chats SET {how} WHERE platform_chat_id = '11'")
    assert figures.everyone_quieter(conn, today, "UTC").startswith("You have been quieter with everyone: 0 messages")
    conn.execute("UPDATE chats SET excluded = false, skipped_reason = NULL")
    assert figures.everyone_quieter(conn, today, "UTC") is None


def test_quieter_with_everyone_note_replaces_the_per_person_flags(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.stats import rebuild_rollups
    from tealeaves.api import figures
    # A year of daily messages with two people that stopped three weeks ago: you went quiet with everyone.
    _import(conn, [_direct("10", "Ana", 680, end=NOW - timedelta(days=21), every=timedelta(hours=12)),
                   _direct("11", "Ben", 680, end=NOW - timedelta(days=21), every=timedelta(hours=12))])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name IN ('Ana', 'Ben')")
    rebuild_rollups(conn, cfg.Config.load(conn), db.me_person_id(conn))
    conn.commit()
    today = NOW.date()
    assert figures.everyone_quieter(conn, today, "UTC").startswith("You have been quieter with everyone: 0 messages")
    assert figures.strips(conn, [_person(conn, "Ana")], today)[_person(conn, "Ana")]["drift"]  # on its own it would flag
    page = " ".join(_client().get("/people").text.split())
    assert "You have been quieter with everyone" in page and "Quieter than usual:" not in page


def test_a_skipped_group_is_not_counted_but_its_people_stay_on_the_list(conn):
    """#312: a group that grew past the size limit after some of its messages were stored."""
    _import(conn, [_direct("10", "Ana", 40), _group("20", "Climbing", [("u30", "Joanne"), ("u10", "Ana"), ("u32", "Lena")], 120),
                   _group("21", "Book club", [("u31", "Ken")], 26)])
    before = _rows(_client().get("/people").text)
    conn.execute("UPDATE chats SET skipped_reason = 'group_size>30' WHERE title = 'Climbing'")
    conn.commit()
    conn.execute("UPDATE persons SET tracked = true WHERE display_name = 'Lena'")
    conn.commit()
    after = _rows(_client().get("/people").text)
    assert "Only in chats that aren&#39;t analysed." in _client().get("/people?tracked=all").text  # Lena, tracked

    def row(rows, name):
        [r] = [r for r in rows if name in r]
        return r
    assert " 70 " in row(before, "Ana") and " 40 " in row(after, "Ana")
    assert " 30 " in row(before, "Joanne") and "not analysed" not in row(before, "Joanne")
    assert "Climbing (not analysed) 0" in row(after, "Joanne")
    assert "One to one, Climbing (not analysed) 40" in row(after, "Ana") and row(after, "Ana").endswith(" 1")
    assert row(after, "Ken") == row(before, "Ken")
