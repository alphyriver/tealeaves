"""The Overview, the home page (#222): what waits for you, what changed for tracked people since your last visit,
each line tagged with how it was made, one line about chats and one about the system; and the last visit, written
at most once an hour.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(page):
    import html
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


def _account(conn):
    return conn.execute("""INSERT INTO accounts (provider, subject, username, access)
                           VALUES ('builtin', 'admin-x', 'admin-x', 'admin') RETURNING id""").fetchone()[0]


def test_a_visit_is_written_at_most_once_an_hour(conn):
    from tealeaves.api import overview
    acc = _account(conn)
    t0 = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
    assert overview.visit(conn, acc, t0) is None  # the first visit: nothing earlier to go by
    seen = lambda: conn.execute("SELECT seen_at, seen_before FROM accounts WHERE id = %s", (acc,)).fetchone()  # noqa: E731
    assert seen() == (t0, None)
    assert overview.visit(conn, acc, t0 + timedelta(minutes=40)) is None  # the same visit: no write
    assert seen() == (t0, None)
    t1 = t0 + timedelta(days=2)
    assert overview.visit(conn, acc, t1) == t0  # a new visit: "since" is the last one
    assert seen() == (t1, t0)
    assert overview.visit(conn, acc, t1 + timedelta(minutes=5)) == t0  # reloading keeps the same "since"
    assert overview.visit(conn, None, t1) is None and overview.visit(conn, 999999, t1) is None


def test_waiting_rows_have_one_action_each(conn):
    from test_reading_pages import _seed
    _seed(conn)
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]
    conn.execute("INSERT INTO outbound_pending (job_type, destination, payload, replacements) "
                 "VALUES ('person_labels', 'outside', '{}', '[]')")
    old = conn.execute("SELECT id FROM sessions ORDER BY started_at LIMIT 1").fetchone()[0]
    new = conn.execute("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()[0]
    for sid in (old, new):  # yours to follow up: only the one from over two weeks ago waits
        conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, session_id, payload)
                        VALUES ('open_loop', 'test', 'local', 'm', 'v1', %s, %s, '{"owner": "me", "text": "send the file"}')""", (pid, sid))
    conn.commit()
    page = _client().get("/").text
    flat = _flat(page)
    assert "1 request to the outside model is waiting for your OK. Review requests" in flat
    assert "1 thing you said you would do is older than two weeks. See what's left open" in flat
    assert 'href="/privacy#waiting">Review requests' in page and 'href="/you/owed">See what' in page
    assert "send the file" not in page  # counts only on the Overview


def test_since_your_last_visit_tags_each_line_by_how_it_was_made(conn):
    from test_reading_pages import _seed
    from tealeaves import check_status
    _seed(conn)
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, payload)
                    VALUES ('open_loop', 'new', 'local', 'm', 'v1', %s, '{"owner": "them", "text": "x"}')""", (pid,))
    conn.commit()
    flat = _flat(_client().get("/").text)
    assert "What changed in the last 7 days, and what is waiting for you." in flat  # no earlier visit to go by
    assert re.search(r"In the last 7 days .* Ana \d+ new conversations? one to one, against a usual \d a week\. "
                     r"Counted", flat)
    assert re.search(r"Counted \d+ new things? left open\. Model, not checked", flat)  # under the same name
    since = flat.split("In the last 7 days")[1].split("Your chats")[0]
    assert since.count("Ana") == 1
    assert "All 1 tracked person" in flat
    # once the open loops are checked against a second model and agree, the line says so
    conn.execute("INSERT INTO metric_status (metric, status, figure) VALUES ('open_loops', 'agree', '{}')")
    conn.commit()
    assert check_status.latest(conn)["open_loops"]["status"] == "agree"
    assert re.search(r"Counted \d+ new things? left open\. Models agree", _flat(_client().get("/").text))


def test_conversations_in_a_chat_kept_out_arent_counted_until_it_is_allowed_again(conn):
    from test_reading_pages import _seed
    _seed(conn)
    counted = lambda: re.findall(r"Ana (\d+) new conversations?", _flat(_client().get("/").text))  # noqa: E731
    before = counted()
    assert before and int(before[0]) > 0
    c = _client()
    chat = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '555'").fetchone()[0]
    c.post("/chats/pulling", data={"pull": "out", "chat": chat}, follow_redirects=False)
    assert counted() == []
    c.post("/chats/pulling", data={"pull": "no", "chat": chat}, follow_redirects=False)
    assert counted() == before


def test_quiet_people_and_nobody_tracked(conn):
    from tealeaves.api import overview
    from test_reading_pages import _seed
    _seed(conn)
    since = datetime.now(timezone.utc)  # nothing after this: Ana is quieter than usual
    lines, tracked = overview.since_visit(conn, since - timedelta(days=0))
    assert tracked == 1 and lines == []  # less than a week: too soon to call anyone quiet
    conn.execute("DELETE FROM sessions WHERE started_at > now() - interval '10 days'")
    lines, _ = overview.since_visit(conn, since - timedelta(days=10))
    assert [(x["name"], x["tag"][0]) for x in lines] == [("Ana", "Counted")]
    assert re.fullmatch(r"No conversations one to one in that time, against a usual \d a week\.", lines[0]["text"])
    assert overview.by_person(lines + [{**lines[0], "text": "x"}]) == [
        {"pid": lines[0]["pid"], "name": "Ana", "lines": [{"text": lines[0]["text"], "tag": lines[0]["tag"]},
                                                           {"text": "x", "tag": lines[0]["tag"]}]}]  # one name, two lines
    conn.execute("UPDATE persons SET tracked = false WHERE display_name = 'Ana'")
    conn.commit()
    flat = _flat(_client().get("/").text)
    assert "You don't track anyone yet, so there is nothing to compare. Choose people to track" in flat


def test_chats_and_system_lines_link_on(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, last_error) VALUES "
                 "('cpu', 'classify', 'x1', 'failed', 'boom')")
    conn.commit()
    page = _client().get("/").text
    flat = _flat(page)
    assert re.search(r"The latest Telegram pull, (at \d\d:\d\d today|on \d+ \w{3} at \d\d:\d\d), brought "
                     r"[\d,]+ new messages( from \d+ chats?)?\. See your chats", flat)
    assert "1 job failed and needs a look. See Status" in flat and 'class="ov-system bad"' in page
    assert "boom" not in page  # the error itself is on Status


def test_a_new_install_starts_on_the_overview(conn):
    flat = _flat(_client().get("/").text)
    assert "Nothing has been read yet." in flat and "Upload an export" in flat
    assert "Nothing is waiting for you." in flat and "No chats have come in yet." in flat
    assert "Every job is done and the worker is idle. See Status" in flat
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('cpu', 'classify', 'w1'), ('cpu', 'classify', 'w2')")
    conn.commit()
    assert "2 jobs are waiting for the worker. See Status" in _flat(_client().get("/").text)
    conn.execute("UPDATE jobs SET status = 'running' WHERE dedupe_key = 'w1'")
    conn.commit()
    assert "The worker is running 1 job, with 1 more waiting. See Status" in _flat(_client().get("/").text)


def test_a_live_check_doesnt_count_as_a_visit(conn, monkeypatch):
    from tealeaves.api import signin
    acc = _account(conn)
    conn.commit()
    monkeypatch.setattr(signin, "lookup", lambda token: ({"id": acc, "provider": "builtin", "username": "admin-x",
                                                          "access": "admin", "session_id": 0}, False))
    c = _client()
    c.get("/", headers={"X-Tealeaves-Live": "1"})
    assert conn.execute("SELECT seen_at FROM accounts WHERE id = %s", (acc,)).fetchone()[0] is None
    c.get("/")
    assert conn.execute("SELECT seen_at FROM accounts WHERE id = %s", (acc,)).fetchone()[0] is not None
