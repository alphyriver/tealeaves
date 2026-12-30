"""The figures drawn into the Person, People and Status pages (tealeaves.api.figures, templates/_figures.html).

Seeds one direct chat spread over 14 months, builds its sessions and rollups the way the worker does, adds
the findings a tracked person gets, and renders the three pages through the real app.

The pure helpers run without a database; the rest needs DATABASE_URL (see conftest.py).
"""
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from tealeaves.api import figures

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TODAY = datetime.now(timezone.utc).date()


def test_duration_reads_like_speech():
    assert figures.duration(None) == ""
    assert figures.duration(20) == "under a minute"
    assert figures.duration(360) == "6 min"
    assert figures.duration(2 * 3600) == "2 h"
    assert figures.duration(5400) == "1.5 h"
    assert figures.duration(3 * 86400) == "3 days"


def test_spark_needs_three_points_and_skips_gaps():
    assert figures.spark_points([1, None, 2]) is None
    s = figures.spark_points([1, None, 3, 2])
    assert len(s["points"].split()) == 3
    assert s["end"][0] == 62.0


def test_drift_only_for_a_real_drop():
    usual = [30] * 50
    assert figures.drift(usual + [30, 28]) is None
    assert figures.drift(usual + [2, 1]).startswith("Quieter than usual: 3 messages in the last two weeks, against about 60 every two weeks")
    assert figures.drift([2] * 50 + [0, 0]) is None  # too little to call a drop


def test_bars_use_a_square_root_scale():
    assert figures.bar_height(0, 10) == 0
    assert figures.bar_height(10, 10) == 100
    assert figures.bar_height(1, 100) == 10  # a week at a hundredth of the peak still shows
    assert figures.bar_height(5, 0) == 0


def test_stylesheet_links_carry_a_content_hash_and_cache_headers():
    """A deploy must never be hidden behind the browser's copy of the last release's stylesheet."""
    import re
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.api.pages.shared import asset
    url = asset("tealeaves.css")
    assert re.fullmatch(r"/static/tealeaves\.css\?v=[0-9a-f]{12}", url)
    client = TestClient(app)
    versioned = client.get(url)
    assert versioned.status_code == 200 and "immutable" in versioned.headers["cache-control"]
    plain = client.get("/static/tealeaves.css")
    assert plain.headers["cache-control"] == "no-cache"


def test_months_back_crosses_the_year():
    assert figures.months_back(date(2026, 2, 10), 4) == [date(2025, 11, 1), date(2025, 12, 1), date(2026, 1, 1),
                                                         date(2026, 2, 1)]


def _seed(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.analysis.stats import rebuild_rollups
    from tealeaves.importers.common import ParsedChat, ParsedMessage, finish_import, start_import, write_chats

    start = datetime.combine(TODAY - timedelta(days=420), datetime.min.time(), tzinfo=timezone.utc)
    msgs, n = [], 0
    for day in range(0, 420, 2):
        for k in range(4):  # a short conversation every other day, alternating who starts
            n += 1
            mine = (k + day // 2) % 2 == 0
            msgs.append(ParsedMessage(platform_message_id=str(n),
                                      sent_at=start + timedelta(days=day, hours=12, minutes=k * 4),
                                      sender_platform_id="user1" if mine else "user555",
                                      sender_name="Me" if mine else "Ana",
                                      body="how was it?" if k == 0 else f"message {n}"))
    c = cfg.Config.load(conn)
    iid = start_import(conn, "telegram", "api", None, None)
    stats = write_chats(conn, "telegram", "api", [ParsedChat(
        platform_chat_id="555", kind="direct", title="Ana", member_count=2, member_count_source="api",
        counterpart_platform_id="user555", counterpart_name="Ana", messages=msgs)], "user1", iid, c)
    finish_import(conn, iid, stats, "done", None)
    chat_id, pid = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = '555'").fetchone()
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    build_sessions(conn, chat_id, 6)
    rebuild_rollups(conn, c, db.me_person_id(conn))
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at DESC", (chat_id,))]

    def finding(kind, payload, session_id=None):
        conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
               VALUES (%s, %s, %s, %s, %s, 'local', 'local-reader', 'v1', %s::jsonb)""",
            (kind, f"{kind}|{session_id}", pid, chat_id, session_id, __import__("json").dumps(payload)))

    for sid in sids[:3]:
        finding("summary", {"summary": "They talk about the weekend.", "mood": "light", "topics": ["weekend"]}, sid)
    finding("topic", {"name": "weekend plans", "session_ids": sids[:10], "count": 10,
                      "first_seen": "2026-01-01", "last_seen": "2026-12-01"})
    finding("open_loop", {"text": "Send the photos", "owner": "me", "status": "open"}, sids[0])
    finding("label", {"communication_style": {"warmth": {"score": 4, "quote": "see you soon"}}})
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', 'Ana moves house')",
                 (start + timedelta(days=200), pid))
    conn.commit()
    return pid


def _reply_times(conn, seconds):
    """A person whose typical reply time in the months before TODAY is as given, {months ago: seconds}."""
    from tealeaves import db
    db.migrate()
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ben', true) RETURNING id").fetchone()[0]
    months = figures.months_back(TODAY, 16)
    for ago, value in seconds.items():
        conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                        VALUES ('person', %s, 'month', %s, 'reply_latency_median.received', %s)""", (pid, months[-1 - ago], value))
    return pid, months[::-1]


@needs_db
@pytest.mark.parametrize("seconds, trend, since", [
    ({n: 60 * (12 - n) for n in range(12)}, "slower", 11),       # twelve months: with the first of them
    ({n: 60 * (4 + 3 * n) for n in range(16)}, "quicker", 11),    # more than a year: the months before don't count
    ({3: 600, 2: 900, 1: 900, 0: 1200}, "slower", 3),            # four months
    ({15: 60, 14: 60, 7: 1200, 4: 900, 0: 300}, "quicker", 7),   # a gap at the start: the first month with a figure
    ({9: 600, 5: 1200}, "slower", 9),                            # nothing lately: the latest month with a figure
    ({5: 600, 0: 660}, "about the same", 5),
    ({2: 60, 1: 600, 0: 6000}, None, None),                      # too close to say anything
    ({1: 60, 0: 6000}, None, None),
    ({0: 6000}, None, None),                                     # one month
    ({}, None, None),
    ({6: 0, 0: 60}, None, None)])
def test_the_reply_time_is_compared_with_a_month_that_has_one(conn, seconds, trend, since):
    """#601: any earlier month, even the last one, was called a year ago."""
    pid, ago = _reply_times(conn, seconds)
    got = figures.person_monthly(conn, pid, TODAY)
    assert (got["reply_trend"], got["reply_since"]) == (trend, None if since is None else ago[since])


@needs_db
def test_the_page_names_the_month_the_reply_time_is_compared_with(conn):
    pid = _seed(conn)

    def said(values):
        conn.execute("DELETE FROM metric_rollups WHERE person_id = %s AND metric = 'reply_latency_median.received'", (pid,))
        for ago, value in values.items():
            conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                            VALUES ('person', %s, 'month', %s, 'reply_latency_median.received', %s)""", (pid, months[-1 - ago], value))
        conn.commit()
        page = " ".join(TestClient(app).get(f"/people/{pid}").text.split())
        assert "a year ago" not in page
        return page.split("Ana usually answers within <b>")[1].split("</p>")[0]
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    months = figures.months_back(TODAY)
    assert said({4: 300, 0: 1200}) == f"20 min</b>, slower than in {months[-5]:%B %Y}."
    assert said({11: 1200, 0: 300}) == f"5 min</b>, quicker than in {months[0]:%B %Y}."
    assert said({4: 300, 0: 330}) == "6 min</b>."
    assert said({1: 300, 0: 1200}) == "20 min</b>."


@needs_db
def test_person_figures_from_the_rollups(conn):
    pid = _seed(conn)
    monthly = figures.person_monthly(conn, pid, TODAY)
    assert monthly["msgs_spark"] and monthly["reply_now"]
    together = figures.years_together(conn, pid)
    assert together["unit"] == "week" and len(together["cols"]) >= 58
    assert max(c["up"] for c in together["cols"]) <= 100
    events = figures.life_events(conn, pid, together["first"], together["span"], timezone.utc)
    assert [e["text"] for e in events] == ["Ana moves house"] and 0 < events[0]["left"] < 100
    rows = {r["label"]: r for r in figures.give_and_take(conn, pid, TODAY)}
    assert {"Messages", "Questions asked", "Conversations started", "Typical reply time"} <= set(rows)
    assert rows["Messages"]["you"] == rows["Messages"]["them"]  # two each way every conversation
    dots = figures.clock(conn, pid, __import__("zoneinfo").ZoneInfo("UTC"))
    assert dots["total"] == 840 and all(abs(d["y"] - 50) < 2 for d in dots["dots"])  # all around noon UTC


@needs_db
def test_people_strips_and_status_steps(conn):
    pid = _seed(conn)
    st = figures.strips(conn, [pid], TODAY)
    assert len(st[pid]["weeks"]) == 52 and st[pid]["drift"] is None
    steps = {s["name"]: s for s in figures.pipeline(conn)["steps"]}
    assert steps["Imported"]["note"] == "840 messages"
    assert steps["Summarised"]["note"].startswith("3 of ")
    # After a model change: a summary by an earlier model still shows, but no longer counts as done
    conn.execute("""UPDATE findings SET model = 'earlier-reader' WHERE id = (
                      SELECT min(id) FROM findings WHERE kind = 'summary')""")
    st = figures.pipeline(conn)
    assert (st["summaries_done"], st["summaries_older"]) == (2, 1)
    assert st["steps"][3]["note"].startswith("2 of ")
    assert "; 1 by an earlier model shows until each is written again" in st["steps"][3]["note"]
    conn.execute("UPDATE findings SET model = 'local-reader' WHERE model = 'earlier-reader'")
    cover = figures.coverage(conn, TODAY)
    assert cover["rows"][0]["name"] == "Ana" and len(cover["rows"][0]["squares"]) == 48
    states = {q["state"] for q in cover["rows"][0]["squares"]}
    assert {"waiting", "none"} <= states and states & {"done", "part"}  # 3 summaries: part of the latest month


@needs_db
def test_pages_render_the_figures(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    pid = _seed(conn)
    client = TestClient(app)
    page = client.get(f"/people/{pid}").text
    for piece in ("The years together", "When you talk", "Give and take", 'class="mirror', 'svg class="spark you"',
                  "Ana moves house", "weekend plans", "see you soon", 'class="split"'):
        assert piece in page, piece
    head = page[page.index('<header class="masthead"'):page.index("</header>")]
    assert '<a href="/people">People</a>' in head and 'class="flags"' in head  # its buttons sit beside the name
    assert 'href="/static/tealeaves.css?v=' in page
    people = client.get("/people").text
    assert "You track 1 person, out of 1 you have messages with." in " ".join(people.split())
    assert 'class="mirror small"' in client.get("/people?tracked=all").text
    status = client.get("/status").text
    assert "Reading through your chats" in status and "What has been read" in status
    assert "840 messages in the 1 chat you analyse" in status
