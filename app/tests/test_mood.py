"""Daily mood check-in (#51): today or yesterday only, all ten feelings, an 8-week strip, deletion, and
nothing readable from outside the app. Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TODAY = date(2026, 12, 19)
ALL = {i: 3 for i in ("upset", "hostile", "alert", "ashamed", "inspired", "nervous", "determined", "attentive",
                      "afraid", "active")}


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def test_only_today_and_yesterday_can_be_filled_in(conn):
    from tealeaves import mood
    mood.save(conn, TODAY, TODAY, 70, ALL, " good day ")
    mood.save(conn, TODAY - timedelta(days=1), TODAY, 20, ALL, None)
    with pytest.raises(mood.CheckInError, match="Only today and yesterday"):
        mood.save(conn, TODAY - timedelta(days=2), TODAY, 50, ALL, None)
    assert mood.get(conn, TODAY) == {"valence": 70, "items": ALL, "note": "good day"}
    mood.save(conn, TODAY, TODAY, 80, {**ALL, "upset": 5}, "")  # saving again replaces the day
    got = mood.get(conn, TODAY)
    assert got["valence"] == 80 and got["items"]["upset"] == 5 and got["note"] is None


def test_every_feeling_needs_a_number(conn):
    from tealeaves import mood
    with pytest.raises(mood.CheckInError, match="Pick a number from 1 to 5 for Alert and Afraid."):
        mood.save(conn, TODAY, TODAY, 50, {**ALL, "alert": None, "afraid": "9"}, None)
    with pytest.raises(mood.CheckInError, match="Move the slider"):
        mood.save(conn, TODAY, TODAY, "x", ALL, None)
    assert mood.get(conn, TODAY) is None


def test_the_strip_covers_eight_weeks_shaded_by_the_day(conn):
    from tealeaves import mood
    mood.save(conn, TODAY, TODAY, 100, ALL, None)
    mood.save(conn, TODAY - timedelta(days=1), TODAY, 0, ALL, None)
    conn.execute("INSERT INTO mood_entries (day, valence, " + ", ".join(ALL) + ") VALUES (%s, 50, "
                 + ", ".join(["3"] * 10) + ")", (TODAY - timedelta(days=60),))  # older than the strip
    s = mood.strip(conn, TODAY)
    assert len(s["days"]) == 56 and s["days"][-1]["day"] == TODAY and s["days"][0]["day"] == TODAY - timedelta(days=55)
    assert [d["shade"] for d in s["days"][-2:]] == [0, 4]
    assert s["days"][0]["shade"] is None and s["filled"] == 2
    assert s["summary"] == "2 of the last 56 days filled in"


def test_the_page_saves_and_shows_the_check_in(conn):
    c = _client()
    page = c.get("/mood").text
    assert page.count('type="radio"') == 50 and "Fill in yesterday instead" in page
    r = c.post("/mood", data={"day": "today", "valence": "64", "note": "ok", **{k: "2" for k in ALL}},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/mood?day=today&saved=1"
    page = c.get("/mood?saved=1").text
    assert "Saved. You can change today's check-in until the day ends." in page
    assert 'value="64"' in page and page.count("checked") == 10 and 'value="ok"' in page
    r = c.post("/mood", data={"day": "yesterday", "valence": "40", "upset": "1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/mood?day=yesterday&error=Pick+a+number")
    assert "Fill in today instead" in c.get("/mood?day=yesterday").text


def test_contents_and_status_ask_until_today_is_done(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.commit()
    c = _client()
    status = c.get("/").text
    assert "Today's mood check-in: not done yet." in status
    assert re.search(r'<span>Mood check-in</span><span class="count">not yet today</span>', status)
    c.post("/mood", data={"day": "today", "valence": "50", **{k: "3" for k in ALL}})
    status = c.get("/").text
    assert "Today's mood check-in" not in status and "not yet today" not in status
    assert '<span>Mood check-in</span>' in status


def test_a_day_or_everything_can_be_deleted(conn):
    from tealeaves import mood
    c = _client()
    c.post("/mood", data={"day": "today", "valence": "50", **{k: "3" for k in ALL}})
    c.post("/mood", data={"day": "yesterday", "valence": "50", **{k: "3" for k in ALL}})
    day = conn.execute("SELECT max(day) FROM mood_entries").fetchone()[0]
    r = c.post("/mood/delete", data={"day": day.isoformat()}, follow_redirects=False)
    assert r.headers["location"] == f"/mood?deleted={day.isoformat()}"
    assert "There is no check-in for" in c.post("/mood/delete", data={"day": day.isoformat()}).text
    r = c.post("/mood/delete-all", follow_redirects=False)
    assert r.headers["location"] == "/mood?deleted=all-1"
    assert conn.execute("SELECT count(*) FROM mood_entries").fetchone()[0] == 0


def test_check_ins_stay_inside_the_app(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'mood_entries', 'SELECT')").fetchone()[0] is False
    import tealeaves
    root = Path(tealeaves.__file__).parent
    for f in list((root / "mcp_server").glob("*.py")) + list((root / "metrics").glob("*.py")) + [root / "privacy" / "outbound.py"]:
        assert "mood_entries" not in f.read_text(), f
