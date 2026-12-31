"""The Life events page and adding an event from a person's years strip, against a real Postgres.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
from datetime import date, datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _person(conn, name, tracked=True):
    return conn.execute("INSERT INTO persons (display_name, tracked) VALUES (%s, %s) RETURNING id",
                        (name, tracked)).fetchone()[0]


def _events(conn):
    return conn.execute("""SELECT text, person_id, (at AT TIME ZONE 'Asia/Singapore')::date FROM annotations
                           WHERE kind = 'life_event' ORDER BY id""").fetchall()


def test_an_empty_page_says_how_to_add_one(conn):
    page = _text(_client().get("/events").text)
    assert "No life events yet. Add a move, a new job or a trip" in page
    assert "Where they show up" in page and "Add event" in page


def test_add_edit_and_delete(conn):
    mei = _person(conn, "Mei Lin")
    conn.commit()
    client = _client()
    res = client.post("/events", data={"at": "2026-11-02", "text": "  Started a   new job ", "person_id": ""},
                      follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].endswith("#events")
    assert "Added" in res.headers["location"]
    client.post("/events", data={"at": "2025-06-10", "text": "Had a baby", "person_id": str(mei)})
    assert _events(conn) == [("Started a new job", None, date(2026, 11, 2)),
                             ("Had a baby", mei, date(2025, 6, 10))]

    page = _text(client.get("/events").text)
    assert "2 events, newest first, grouped by year." in page
    assert "2026 Nov Started a new job Mine Edit" in page and "2025 Jun Had a baby Mei Lin Edit" in page

    for bad, why in [({"at": "2026-11-02", "text": "   "}, "Say+what+happened"),
                     ({"at": "not a date", "text": "x"}, "Pick+the+date")]:
        res = client.post("/events", data=bad, follow_redirects=False)
        assert why in res.headers["location"]
    assert len(_events(conn)) == 2
    client.post("/events", data={"at": "2024-01-05", "text": "Moved", "person_id": "\u00b2"})  # read as nobody's
    assert _events(conn)[2] == ("Moved", None, date(2024, 1, 5))
    conn.execute("DELETE FROM annotations WHERE text = 'Moved'")
    conn.commit()

    aid = conn.execute("SELECT id FROM annotations WHERE text = 'Had a baby'").fetchone()[0]
    form = client.get(f"/events?edit={aid}").text
    assert f'action="/events/{aid}"' in form and 'value="Had a baby"' in form
    assert re.search(rf'<option value="{mei}" selected>Mei Lin</option>', form)
    res = client.post(f"/events/{aid}", data={"at": "2025-07-01", "text": "Had a baby girl", "person_id": ""},
                      follow_redirects=False)
    assert "Saved" in res.headers["location"]
    assert _events(conn)[1] == ("Had a baby girl", None, date(2025, 7, 1))

    res = client.post(f"/events/{aid}/delete", follow_redirects=False)
    assert "Deleted+%E2%80%9CHad+a+baby+girl%E2%80%9D" in res.headers["location"]
    assert "already+deleted" in client.post(f"/events/{aid}/delete", follow_redirects=False).headers["location"]
    assert "already+deleted" in client.post(f"/events/{aid}", data={"at": "2025-07-01", "text": "x"},
                                            follow_redirects=False).headers["location"]
    assert [e[0] for e in _events(conn)] == ["Started a new job"]


def test_an_event_about_someone_no_longer_here_is_not_saved(conn):
    """Merged or forgotten while the page was open."""
    gone, mei = _person(conn, "Bo Tan"), _person(conn, "Mei Lin")
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (gone,))
    conn.commit()
    client = _client()
    client.post("/events", data={"at": "2025-06-10", "text": "Had a baby", "person_id": str(mei)})
    aid = conn.execute("SELECT id FROM annotations").fetchone()[0]
    for pid in (gone, 999999):
        for to in ("/events", f"/events/{aid}"):
            res = client.post(to, data={"at": "2026-11-02", "text": "x", "person_id": str(pid)}, follow_redirects=False)
            assert "error=That+person+is+no+longer+here." in res.headers["location"]
    assert _events(conn) == [("Had a baby", mei, date(2025, 6, 10))]


def test_older_years_fold_away_and_import_notes_are_left_out(conn):
    this_year = datetime.now(timezone.utc).date().year
    for y, text in [(this_year, "a"), (this_year - 2, "b"), (this_year - 3, "c"), (this_year - 6, "d")]:
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', %s)",
                     (f"{y}-03-15 12:00+08", text))
    conn.execute("INSERT INTO annotations (at, kind, text) VALUES (now(), 'import', 'import finished')")
    conn.commit()
    page = _client().get("/events").text
    assert "4 events" in _text(page) and "import finished" not in page.split("Notes the importer")[0]
    years = re.findall(r'<h3 class="year">(\d+)</h3>', page)
    assert years == [str(this_year), str(this_year - 2)]
    folded = page.split('<details class="older"')[1]
    assert f"{this_year - 3} and earlier: 2 events" in _text(folded)
    assert f"Mar {this_year - 3}" in _text(folded) and f"Mar {this_year - 6}" in _text(folded)


def test_add_from_a_person_strip_returns_there(conn):
    ana = _person(conn, "Ana")
    today = datetime.now(timezone.utc).date()  # the app's day in the tests, not the machine's (#662)
    monday = today - timedelta(days=today.weekday())
    for i in range(10):
        for metric in ("messages.sent", "messages.received"):
            conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                            VALUES (%s, 'person', 'week', %s, %s, 5)""", (ana, monday - timedelta(weeks=i), metric))
    conn.commit()
    client = _client()
    page = client.get(f"/people/{ana}").text
    first = (monday - timedelta(weeks=9)).isoformat()
    assert f'data-start="{first}"' in page and 'id="add-event"' in page
    assert 'name="back" value="/people/%d"' % ana in page and "Click a week to add a life event there." in _text(page)

    res = client.post("/events", data={"at": (monday - timedelta(weeks=3)).isoformat(), "text": "Moved away",
                                       "person_id": str(ana), "back": f"/people/{ana}"}, follow_redirects=False)
    assert res.headers["location"].startswith(f"/people/{ana}?added=") and res.headers["location"].endswith("#together")
    page = client.get(res.headers["location"]).text
    assert "Added “Moved away”." in page and re.search(r'<div class="events"[^>]*><span[^>]*>Moved away</span>', page)

    res = client.post("/events", data={"at": "", "text": "x", "back": f"/people/{ana}"}, follow_redirects=False)
    assert res.headers["location"].startswith(f"/people/{ana}?event_error=")
    for back in ["https://example.com/people/1", "//example.com", f"/people/{ana}/merge"]:
        res = client.post("/events", data={"at": "2026-01-01", "text": "x", "back": back}, follow_redirects=False)
        assert res.headers["location"].startswith("/events?")


def test_whose_lists_tracked_people_and_the_one_asked_for(conn):
    _person(conn, "Tracked Tan")
    quiet = _person(conn, "Quiet Quek", tracked=False)
    conn.commit()
    client = _client()
    assert "Quiet Quek" not in client.get("/events").text
    page = client.get(f"/events?person={quiet}").text
    assert re.search(rf'<option value="{quiet}" selected>Quiet Quek</option>', page) and "Tracked Tan" in page


def test_the_old_address_still_works(conn):
    client = _client()
    res = client.get("/annotations", follow_redirects=False)
    assert res.status_code == 308 and res.headers["location"] == "/events"
    client.post("/annotations", data={"at": "2026-01-05", "text": "Old form", "person_id": ""})
    aid = conn.execute("SELECT id FROM annotations WHERE text = 'Old form'").fetchone()[0]
    client.post(f"/annotations/{aid}/delete")
    assert _events(conn) == []
