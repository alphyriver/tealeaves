"""The Overview, the home page (#222): what waits for you, what changed for tracked people since your last visit,
each line tagged with how it was made, one line about chats and one about the system; and the last visit, written
at most once an hour.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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


def test_waiting_rows_have_one_action_each_and_the_section_goes_with_them(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.commit()
    assert "Waiting for you" not in _flat(_client().get("/").text)
    conn.execute("INSERT INTO outbound_pending (job_type, destination, payload, replacements) "
                 "VALUES ('person_labels', 'outside', '{}', '[]')")
    conn.commit()
    page = _client().get("/").text
    assert "1 request to the outside model is waiting for your OK. Review requests" in _flat(page)
    assert 'href="/requests#waiting">Review requests' in page


def test_follow_ups_and_recent_conversations_come_first(conn):
    """#287: what you kept, what a model suggests and the newest conversations, then what waits, changed and came in."""
    from test_reading_pages import _seed
    from tealeaves import follow_ups
    _seed(conn)
    ana = _ana(conn)
    conn.execute("INSERT INTO outbound_pending (job_type, destination, payload, replacements) "
                 "VALUES ('person_labels', 'outside', '{}', '[]')")
    sid = conn.execute("SELECT max(id) FROM sessions").fetchone()[0]
    for _ in range(3):
        _loop(conn, ana, sid)
    finding = conn.execute("SELECT id FROM findings WHERE payload->>'text' = 'Send the photos'").fetchone()[0]
    follow_ups.save(conn, finding, "kept", datetime.now(timezone.utc).date())
    conn.commit()
    c = _client()
    page = c.get("/").text
    order = re.findall(r'<h2 id="ov-([\w-]+)">', page)
    assert order == ["follow", "recent", "waiting", "since", "chats"]
    first = _flat(page.split('id="ov-follow"')[1].split("</section>")[0])
    assert re.search(r"Kept by you Send the photos With Ana , .* Next step: you\. Kept .* Suggestions Model, not checked", first)
    assert first.count("Possible follow-up for") == 3 and "See all" not in first
    # a choice made here comes back here
    r = c.post("/follow-ups/decide", data={"finding": str(conn.execute(
        "SELECT max(id) FROM findings WHERE kind = 'open_loop'").fetchone()[0]), "state": "done", "back": "/"},
        follow_redirects=False)
    assert r.headers["location"].startswith("/?did=saved") and "Done: “" in _flat(c.get(r.headers["location"]).text)
    for _ in range(3):
        _loop(conn, ana, sid)
    conn.commit()
    assert "See all 5 suggestions" in _flat(c.get("/").text)


def test_days_are_in_your_time_zone(conn, monkeypatch):
    from tealeaves import config as cfg
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("UPDATE sessions SET started_at = date_trunc('day', started_at, 'UTC') + interval '23 hours'")
    at = conn.execute("SELECT max(started_at) FROM sessions").fetchone()[0].astimezone(timezone.utc)
    monkeypatch.setattr(cfg, "tz", lambda c: ZoneInfo("Asia/Tokyo"))
    conn.commit()
    page = _client().get("/").text
    recent = page.split('id="ov-recent"')[1].split("</section>")[0]
    day = at + timedelta(days=1)
    follow = page.split('id="ov-follow"')[1].split("</section>")[0]
    for part in (recent, follow):
        assert f"{day.day} {day:%b %Y}" in part and f"{at.day} {at:%b %Y}" not in part


def test_the_first_screen_is_of_use_with_nothing_to_follow_up(conn):
    from tealeaves import config as cfg
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    conn.commit()
    newest = conn.execute("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()[0]
    page = _client().get("/").text
    assert "No follow-ups yet. To save one yourself, press Follow up beside a message" in _flat(page)
    recent = page.split('id="ov-recent"')[1].split("</section>")[0]
    assert "They talk about the weekend." in recent and f'href="/conversations/{newest}"' in recent
    assert recent.count('class="read-it"') == 1  # one a person, the newest
    assert "Model, not checked" in recent and ", 4 messages." in _flat(recent)
    conn.execute("DELETE FROM findings WHERE kind = 'summary'")
    conn.commit()
    recent = _client().get("/").text.split('id="ov-recent"')[1].split("</section>")[0]
    assert "Not summarised yet." in recent and "Model, not checked" not in recent  # nothing here was read by a model
    conn.execute("UPDATE messages SET body = ''")  # pictures only: there is nothing to summarise, so none is coming
    conn.commit()
    assert "Not summarised." in _client().get("/").text and "Not summarised yet." not in _client().get("/").text
    conn.execute("UPDATE persons SET tracked = false")
    conn.commit()
    assert "Not summarised, as you don&#39;t track Ana." in _client().get("/").text.replace("n't", "n&#39;t")
    cfg.set_ui_setting(conn, "analysis.tracked_only_llm", False)
    conn.commit()
    assert "as you don" not in _client().get("/").text.split('id="ov-recent"')[1].split("</section>")[0]
    conn.execute("UPDATE chats SET excluded = true")
    conn.commit()
    assert 'id="ov-recent"' not in _client().get("/").text


def test_a_short_history_isnt_compared_with_a_usual(conn):
    """#287: a person's usual week needs a few weeks before it, and counts only the weeks there are."""
    from tealeaves.api import overview
    from test_reading_pages import _seed
    _seed(conn)
    since = datetime.now(timezone.utc) - timedelta(days=7)

    def said():
        return overview.since_visit(conn, since)[0][0]["text"]

    conn.execute("DELETE FROM sessions WHERE started_at < %s", (since - timedelta(weeks=6),))
    assert re.fullmatch(r"\d+ new conversations? one to one, against a usual [34] a week\.", said())
    conn.execute("DELETE FROM sessions WHERE started_at < %s", (since - timedelta(weeks=3),))
    assert re.fullmatch(r"\d+ new conversations? one to one\.", said())


def test_an_old_import_says_newer_messages_arent_here(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.commit()
    assert "newer messages aren't here yet" not in _flat(_client().get("/").text)
    conn.execute("UPDATE imports SET finished_at = now() - interval '12 days'")
    conn.commit()
    flat = _flat(_client().get("/").text)
    assert "That was 12 days ago, so newer messages aren't here yet. Bring in new messages See your chats" in flat


def test_since_your_last_visit_tags_each_line_by_how_it_was_made(conn):
    from test_reading_pages import _seed
    from tealeaves import check_status
    _seed(conn)
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, payload)
                    VALUES ('open_loop', 'new', 'local', 'm', 'v1', %s, '{"owner": "them", "text": "x"}')""", (pid,))
    conn.commit()
    flat = _flat(_client().get("/").text)
    assert "Your follow-ups, what you last talked about, and what changed in the last 7 days." in flat  # no earlier visit to go by
    assert re.search(r"In the last 7 days .* Ana \d+ new conversations? one to one, against a usual \d a week\. "
                     r"Counted", flat)
    assert re.search(r"Counted Possible follow-ups\. Your next step: 1\. What you're waiting on: 1\. Model, not checked", flat)  # under the same name
    since = flat.split("In the last 7 days")[1].split("Your chats")[0]
    assert since.count("Ana") == 1
    assert "All 1 tracked person" in flat
    # a test over several conversations says nothing of this person's line, so the tag stays (#431)
    conn.execute("""INSERT INTO metric_status (metric, status, figure, at) VALUES ('open_loops', 'agree',
                    '{"rater": "r", "checks": [{"n": 12, "agree": true, "unit": "conversations"}]}', '2026-12-18 12:00+00')""")
    conn.commit()
    assert check_status.latest(conn)["open_loops"]["status"] == "agree"
    flat = _flat(_client().get("/").text)
    assert "Counted Possible follow-ups. Your next step: 1. What you're waiting on: 1. Model, not checked" in flat
    # a new reading says who made it: the local model alone, until the reviewing model has rated it too
    label = conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, payload)
                            VALUES ('label', 'label:new', 'local', 'm', 'v1', %s, '{}') RETURNING id""", (pid,)).fetchone()[0]
    conn.commit()
    reading = "There is a new reading of how they come across."
    assert f"{reading} Model, not checked" in _flat(_client().get("/").text)
    batch = conn.execute("""INSERT INTO check_batches (kind, purpose, title)
                            VALUES ('traits', 'labels', 't') RETURNING id""").fetchone()[0]
    conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, finding_id, answer, answered_at)
                    VALUES (%s, 1, %s, %s, '{}', now())""", (batch, [pid], label))
    conn.commit()
    assert f"{reading} Read by two models" in _flat(_client().get("/").text)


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


def _loop(conn, pid, sid=None, owner="me", status=None, days_ago=0):
    import json
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, session_id, payload,
                                          created_at)
                    VALUES ('open_loop', 'test', 'local', 'm', 'v1', %s, %s, %s, now() - make_interval(days => %s))""",
                 (pid, sid, json.dumps({"owner": owner, "text": "x", **({"status": status} if status else {})}), days_ago))
    conn.commit()


def _ana(conn):
    return conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]


def test_only_open_follow_ups_are_counted_each_for_whoever_owes_it(conn):
    """#279: done and dropped items are left out, however recently they were stored."""
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind IN ('open_loop', 'label')")
    ana = _ana(conn)
    _loop(conn, ana, status="done")
    _loop(conn, ana, owner="them", status="dropped")
    flat = _flat(_client().get("/").text)
    assert "Ana" in flat and "Possible follow-ups" not in flat
    _loop(conn, ana, status="open")
    assert "Possible follow-ups. Your next step: 1." in _flat(_client().get("/").text)
    _loop(conn, ana, owner="them")
    _loop(conn, ana, owner="them", days_ago=90)  # stored long before this visit, still open
    assert "Possible follow-ups. Your next step: 1. What you're waiting on: 2." in _flat(_client().get("/").text)


def test_reading_the_same_follow_up_again_changes_nothing(conn):
    """#279: a rerun stores the item again. Without a new conversation there is nothing to say since your visit."""
    from tealeaves.api import overview
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind IN ('open_loop', 'label')")
    ana = _ana(conn)
    since = datetime.now(timezone.utc) - timedelta(minutes=1)  # the item below is stored after it
    _loop(conn, ana)
    assert overview.since_visit(conn, since)[0] == []


def test_every_count_of_follow_ups_leaves_out_a_chat_kept_out(conn):
    """#279: the Overview, your own list and the person's page count the same items; allowing the chat brings them back."""
    from tealeaves.api import figures, overview
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind IN ('open_loop', 'label')")
    ana, c, now = _ana(conn), _client(), datetime.now(timezone.utc)
    chat, old = conn.execute("""SELECT ch.id, min(s.id) FROM chats ch JOIN sessions s ON s.chat_id = ch.id
                                WHERE ch.platform_chat_id = '555' GROUP BY 1""").fetchone()
    conn.execute("UPDATE sessions SET started_at = now() - interval '60 days' WHERE id = %s", (old,))
    _loop(conn, ana, old)

    def counts():
        return overview.to_follow_up(conn, now.date())["suggested"]["total"], figures.follow_up_counts(conn)["offered"], sum(g["total"] for g in figures.open_with(conn, ana, "Ana", now.date()))

    assert counts() == (1, 1, 1)
    for column, out, back in (("excluded", "true", "false"), ("skipped_reason", "'size'", "NULL")):
        conn.execute(f"UPDATE chats SET {column} = {out} WHERE id = %s", (chat,))
        assert counts() == (0, 0, 0), column
        conn.execute(f"UPDATE chats SET {column} = {back} WHERE id = %s", (chat,))
        assert counts() == (1, 1, 1), column
    conn.commit()
    assert c.get(f"/people/{ana}").status_code == 200


def test_a_reading_made_again_is_said(conn):
    """#279: the line looked for a kind of finding that is never stored, so it never showed."""
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind = 'label'")
    conn.commit()
    assert "new reading of" not in _flat(_client().get("/").text)
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, person_id, payload)
                    VALUES ('label', 'again', 'local', 'm', 'v1', %s, '{}')""", (_ana(conn),))
    conn.commit()
    assert "There is a new reading of how they come across." in _flat(_client().get("/").text)


def test_jobs_waiting_on_the_budget_are_not_called_done(conn):
    """#279: they say what they wait for, until when and what to do."""
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM jobs")
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status)
                    VALUES ('gpu', 'person_labels', 'b1', 'waiting_budget')""")
    conn.commit()
    page = _client().get("/").text
    flat = _flat(page)
    assert "Every job is done" not in flat
    assert re.search(r"The worker is idle\. 1 job is waiting for the outside model budget and can go when it resets on "
                     r"1 \w{3}, or once you raise it\. Raise the budget See Status", flat)
    assert 'href="/settings/sharing#budget">Raise the budget' in page
    assert 'id="budget"' in _client().get("/settings/sharing").text  # the link lands on the setting
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('cpu', 'classify', 'b2', 'running'), "
                 "('gpu', 'person_labels', 'b3', 'waiting_budget')")
    conn.commit()
    assert "The worker is running 1 job. 2 jobs are waiting for the outside model budget and can go" in \
        _flat(_client().get("/").text)


def test_a_job_larger_than_the_whole_budget_is_not_said_to_go_next_month(conn):
    """#283: a new month doesn't help it, only a higher budget."""
    from tealeaves.api import overview
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, budget_tokens) VALUES "
                 "('gpu', 'topics', 'l1', 'waiting_budget', 5000), ('gpu', 'topics', 'l2', 'waiting_budget', 50)")
    now = datetime.now(timezone.utc)
    line = overview.system_line(conn, now, 1000)
    assert "1 job is waiting for the outside model budget" in line["text"]
    assert "1 job needs more than the whole outside model budget, so it waits until you raise it." in line["text"]
    assert line["links"] == [("/settings/sharing#budget", "Raise the budget")]
    assert "budget" not in overview.system_line(conn, now, 0)["text"]  # no limit any more: they go within a minute


def test_a_job_waiting_for_your_ok_is_not_called_done(conn):
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status)
                    VALUES ('gpu', 'topics', 'a1', 'awaiting_approval')""")
    conn.commit()
    assert "The worker is idle. 1 job waits for your OK. See Status" in _flat(_client().get("/").text)


def test_a_persons_page_says_how_many_are_open_when_it_lists_only_some(conn):
    from test_reading_pages import _seed
    _seed(conn)
    ana = _ana(conn)
    page = lambda: _flat(_client().get(f"/people/{ana}").text)  # noqa: E731
    assert "The newest 20 of" not in page()
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    for _ in range(23):
        _loop(conn, ana)
    assert "The newest 20 of 23." in page()


def test_jobs_waiting_for_the_privacy_checks_are_not_called_done(conn):
    """Those set aside while a privacy check fails (#235)."""
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status) VALUES
                    ('gpu', 'topics', 'g1', 'waiting_gate'), ('gpu', 'person_labels', 'g2', 'waiting_gate')""")
    conn.commit()
    page = _client().get("/").text
    assert ("The worker is idle. 2 jobs for the outside model are waiting until every privacy check passes. "
            "See the checks See Status") in _flat(page)
    assert 'href="/requests/checks">See the checks' in page


def test_quiet_people_and_nobody_tracked(conn):
    from tealeaves.api import overview
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind = 'label'")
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
    assert "Waiting for you" not in flat and "Follow-ups" not in flat and "No chats have come in yet." in flat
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
