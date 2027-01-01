"""The page with the next few follow-ups (#593): three at most, in which order, and what never shows there. The
conversations are made up."""
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_follow_ups import NOW, _chat, _client, _flat, _model, _run, _today, _undo

from tealeaves import follow_ups

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

HEADINGS = r'<h2 id="next-\w+">([^<]+)</h2>|<li class="\w*"><b>([^<]+)</b>'


@pytest.fixture()
def write(conn):
    """A kept follow-up from a message of its own: (what, days until it is due or None, whose step it is, how many days ago
    the message was sent)."""
    n = [100]

    def one(text, due=None, owner="me", ago=5, name="Ana"):
        n[0] += 1
        chat, _ = _chat(conn, n[0], name, [(ago, [f"about: {text}", "fine"])])
        [mid] = conn.execute("SELECT min(id) FROM messages WHERE chat_id = %s", (chat,)).fetchone()
        fid = follow_ups.write(conn, mid, text, owner, "promise", None if due is None else _today(conn) + timedelta(days=due))
        conn.execute("UPDATE follow_ups SET created_at = created_at - interval '40 days', changed_at = created_at - interval '40 days' WHERE id = %s", (fid,))
        conn.commit()
        return fid
    return one


def _page(path="/follow-ups/next"):
    """What the page lists, its headings in capitals."""
    return [heading.upper() or text for heading, text in re.findall(HEADINGS, _client().get(path).text)]


def _decide(fid, state, until="", back="/follow-ups/next"):
    return _client().post("/follow-ups/decide", data={"saved": fid, "state": state, "until": until, "back": back})


def test_three_at_most_however_many_there_are(conn, write):
    for i in range(30):
        write(f"Thing {i}", due=i - 31)  # after a month away
    assert _page() == ["OVERDUE", "Thing 0", "Thing 1", "Thing 2"]
    flat = _flat(_client().get("/follow-ups/next").text)
    assert "Three things to follow up" in flat and "27 more are kept" in flat


def test_the_groups_and_their_order(conn, write):
    for args in (("No date, newer", None, "me", 3), ("No date, older", None, "me", 50), ("Theirs, late", -3, "them"), ("Theirs, not late", 2, "them"),
                 ("Theirs, no date", None, "them"), ("In a week", 7), ("In eight days", 8), ("Today", 0), ("Late", -1), ("Later still", -9)):
        write(*args)
    seen = []
    while page := _page(f"/follow-ups/next?after={len(seen)}&on={_today(conn)}"):
        seen.append(page)
        _decide(conn.execute("SELECT id FROM follow_ups WHERE text = %s", (page[1],)).fetchone()[0], "done")
    assert seen[0] == ["OVERDUE", "Later still", "Late", "DUE SOON", "Today"]
    assert [p[:2] for p in seen] == [["OVERDUE", "Later still"], ["OVERDUE", "Late"], ["DUE SOON", "Today"], ["DUE SOON", "In a week"],
                                     ["WAITING FOR SOMEONE", "Theirs, late"], ["WITHOUT A DATE", "No date, older"], ["WITHOUT A DATE", "No date, newer"]]
    flat = _flat(_client().get("/follow-ups/next").text)
    assert "That's all for today. 3 are kept" in flat and "See what else" not in flat


def test_once_three_are_dealt_with_its_done_for_today(conn, write):
    ids = [write(f"Thing {i}", due=-9 + i) for i in range(5)]
    tomorrow = _today(conn) + timedelta(days=1)
    _decide(ids[0], "done")
    assert _page() == ["OVERDUE", "Thing 1", "Thing 2"]
    page = _decide(ids[1], "snoozed", tomorrow).text
    assert f"“Thing 1” is snoozed until {tomorrow:%-d %b %Y}." in _flat(page) and _page() == ["OVERDUE", "Thing 2"]
    last = _decide(ids[2], "dismissed").text
    on = f"/follow-ups/next?after=3&on={_today(conn)}"
    assert "That's all for today." in _flat(last) and f'href="{on.replace("&", "&amp;")}">See what else there is' in last
    assert _page(on) == ["OVERDUE", "Thing 3", "Thing 4"]
    assert _page(f"/follow-ups/next?after=3&on={tomorrow}") == _page("/follow-ups/next?after=3") == []  # one for another day
    page = _decide(ids[3], "done", back=on)
    assert page.url.params["after"] == "3" and "Thing 4" in page.text  # it goes on with those
    _client().post("/follow-ups/undo", data=_undo(last))
    assert _page() == []  # three are decided all the same: 0, 1 and 3
    _client().post("/follow-ups/undo", data=_undo(page.text))
    assert _page() == ["OVERDUE", "Thing 2"]


def test_one_put_off_comes_back_on_its_day(conn, write):
    mine, theirs, dated = write("Mine"), write("Theirs", owner="them"), write("Mine with a date", due=-4)
    for days, page in ((1, []), (0, ["OVERDUE", "Mine with a date", "BACK FROM A SNOOZE", "Mine", "WAITING FOR SOMEONE", "Theirs"])):
        conn.execute("UPDATE follow_ups SET state = 'snoozed', snoozed_until = %s WHERE id = ANY(%s)", (_today(conn) + timedelta(days=days), [mine, theirs, dated]))
        conn.commit()
        assert _page() == page


def test_three_a_day_also_of_those_that_come_back(conn, write):
    """Once one is closed or put off again, nothing of the snooze is left that says it was one of the three."""
    for i in range(5):
        write(f"Theirs {i}", owner="them")
        write(f"Far off {i}", due=30)
    conn.execute("UPDATE follow_ups SET state = 'snoozed', snoozed_until = %s", (_today(conn),))
    conn.commit()
    for state in ("done", "snoozed", "dismissed"):
        [fid] = conn.execute("SELECT id FROM follow_ups WHERE text = %s", (_page()[1],)).fetchone()
        _decide(fid, state, _today(conn) + timedelta(days=1))
    assert _page() == [] and "That's all for today" in _flat(_client().get("/follow-ups/next").text)


def test_a_date_changed_elsewhere_isnt_one_you_dealt_with(conn, write):
    ids = [write(f"Thing {i}", due=-1) for i in range(6)]
    conn.execute("""UPDATE follow_ups SET state = 'snoozed', snoozed_until = %s, changed_at = now() - interval '3 days' WHERE id = ANY(%s)""",
                 (_today(conn) + timedelta(days=9), ids[:3]))
    conn.commit()
    for fid in ids[:3]:
        _client().post("/follow-ups/due", data={"saved": fid, "due": _today(conn) + timedelta(days=20)})
    assert _page() == ["OVERDUE", "Thing 3", "Thing 4", "Thing 5"]


def test_not_now_counts_from_the_day_it_is_pressed(conn, write):
    """Also on a page that has been open since yesterday."""
    fid = write("Thing")
    for days in (1, 7):
        _client().post("/follow-ups/decide", data={"saved": fid, "state": "snoozed", "days": days, "back": "/follow-ups/next"})
        assert conn.execute("SELECT snoozed_until FROM follow_ups").fetchone()[0] == _today(conn) + timedelta(days=days)
        conn.commit()


def test_a_suggestion_is_never_one_of_them_and_deciding_about_one_isnt_counted(conn, write):
    from test_follow_ups import TABLE
    _, pid = _chat(conn, 77, "Ben", [(1, [TABLE, "great"])])
    _run(conn, pid, _model([(TABLE, "Book a table", {"due": (NOW - timedelta(days=1)).date().isoformat()})]))
    flat = _flat(_client().get("/follow-ups/next").text)
    assert _page() == [] and "Nothing needs you now. 1 suggestion to look at" in flat and "Book a table" not in flat
    [finding] = conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()
    conn.commit()
    for i in range(4):
        write(f"Thing {i}")
    _client().post("/follow-ups/decide", data={"finding": finding, "state": "dismissed", "back": "/you"})
    assert len(_page()) == 4  # the heading and three


@pytest.mark.parametrize("out", ["UPDATE persons SET excluded = true WHERE display_name = 'Ben'",
                                 "UPDATE chats SET excluded = true WHERE title = 'Ben'",
                                 "UPDATE chats SET skipped_reason = 'group_size' WHERE title = 'Ben'"])
def test_what_you_keep_out_is_neither_shown_nor_counted(conn, write, out):
    write("Ben's thing", due=-1, name="Ben")
    for i in range(3):
        write(f"Thing {i}", due=-1)
    done = write("Done for Ben", due=-1, name="Ben")
    _decide(done, "done")
    conn.execute(out)
    conn.commit()
    flat = _flat(_client().get("/follow-ups/next").text)
    assert "Ben" not in flat and "more" not in flat and _page() == ["OVERDUE", "Thing 0", "Thing 1", "Thing 2"]


def test_what_was_decided_yesterday_doesnt_count_for_today(conn, write, monkeypatch):
    """By the day of your time zone, at any hour."""
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Pacific/Auckland")
    ids = [write(f"Thing {i}", due=-9) for i in range(5)]
    midnight = datetime.now(ZoneInfo("Pacific/Auckland")).replace(hour=0, minute=0, second=0, microsecond=0)
    _decide(ids[0], "done")
    for at, left in ((midnight, 2), (midnight - timedelta(seconds=1), 3)):
        conn.execute("UPDATE follow_ups SET changed_at = %s WHERE id = %s", (at, ids[0]))
        conn.commit()
        assert len(_page()) == 1 + left


def test_it_shows_the_words_it_is_from_and_a_later_message(conn, write):
    fid = write("Send the contract", due=-2)
    chat, pid = conn.execute("SELECT chat_id, person_id FROM follow_ups").fetchone()
    first, reply = (r[0] for r in conn.execute("SELECT id FROM messages WHERE chat_id = %s ORDER BY id", (chat,)).fetchall())
    conn.execute("UPDATE follow_ups SET due_by = 'model'")
    follow_ups.possibly(conn, fid, reply, "done", "m", "v", None)
    for body, shown in (("这是一条很长的消息" * 40, "You: “" + ("这是一条很长的消息" * 40)[:199] + "…”"), (None, "You: a message without text")):
        conn.execute("UPDATE messages SET body = %s WHERE id = %s", (body, first))
        conn.commit()
        assert shown in _flat(_client().get("/follow-ups/next").text)
    conn.execute("UPDATE messages SET body = %s WHERE id = %s", ("I'll send it. " * 40, first))
    conn.commit()
    page = _client().get("/follow-ups/next").text
    flat, due = _flat(page), _today(conn) - timedelta(days=2)
    assert f"With Ana , was perhaps due {due:%-d %b %Y}, the model's guess" in flat
    assert "You: “I'll send it." in flat and flat.count("I'll send it.") < 20 and "Possibly done." in flat
    assert f'href="/people/{pid}"' in page and f"?message={first}#m{first}" in page
    conn.execute("UPDATE follow_ups SET named = false")  # the model named no message, so the first of the conversation stands for it
    conn.commit()
    assert "I'll send it" not in _client().get("/follow-ups/next").text


def test_a_later_message_in_a_chat_you_keep_out_isnt_quoted(conn, write):
    fid, _ = write("Send the contract", due=-2), write("Other chat", due=40, name="Ana")
    other, person = conn.execute("SELECT chat_id, person_id FROM follow_ups WHERE id = %s", (fid,)).fetchone()
    second, mid = conn.execute("SELECT chat_id, max(id) FROM messages WHERE chat_id <> %s GROUP BY 1", (other,)).fetchone()
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (person, second))
    assert follow_ups.possibly(conn, fid, mid, "done", "m", "v", None)
    conn.commit()
    assert "Possibly done" in _client().get("/follow-ups/next").text
    conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (second,))
    conn.commit()
    assert "Possibly done" not in _client().get("/follow-ups/next").text


def test_the_overview_and_the_list_lead_there(conn, write):
    fid = write("Much later", due=60)
    assert "/follow-ups/next" not in _client().get("/").text and 'href="/follow-ups/next"' in _client().get("/you/follow-ups").text
    assert "Nothing needs you now. 1 is kept" in _flat(_client().get("/follow-ups/next?after=x").text)
    _client().post("/follow-ups/due", data={"saved": fid, "due": _today(conn)})
    assert 'href="/follow-ups/next"' in _client().get("/").text and "due today" in _client().get("/follow-ups/next").text
