"""Mood check-ins (#51) are no longer asked for (#39): no page, no reminder, no menu entry. Saved ones stay inside
the app until you delete them on the Privacy page, with your earlier ratings of people. Needs DATABASE_URL (see
conftest.py); skipped without it.
"""
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _saved(conn):
    """A check-in and two ratings of a person saved before #39, as the tables hold them."""
    conn.execute("""INSERT INTO mood_entries (day, valence, upset, hostile, alert, ashamed, inspired, nervous,
                                              determined, attentive, afraid, active, note)
                    VALUES ('2026-12-18', 64, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 'demo')""")
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana') RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO ratings (person_id, instrument, items) VALUES (%s, 'ios', '{4}'), (%s, 'tipi', %s)",
                 (pid, pid, [4] * 10))
    conn.commit()


def test_no_page_reminder_or_menu_entry_asks_for_a_check_in(conn):
    c = _client()
    assert c.get("/mood").status_code == 404
    assert c.post("/mood", data={"day": "today"}).status_code in (404, 405)
    status = c.get("/").text
    assert "Mood check-in" not in status and 'data-key="mood"' not in status and 'href="/mood"' not in status


def test_saved_ratings_show_only_as_counts_on_privacy_and_go_on_your_word(conn):
    from tealeaves import mood
    c = _client()
    assert 'id="own"' not in c.get("/privacy").text  # nothing saved, nothing to say
    _saved(conn)
    yours = conn.execute("""INSERT INTO check_batches (kind, purpose, title, labeller)
                            VALUES ('session_labels', 'labels', 'Your labels: 2 conversations', 'you')
                            RETURNING id""").fetchone()[0]  # a check you labelled yourself before #39
    conn.execute("""INSERT INTO check_items (batch_id, position, subject, answer, answered_at, labelled_by)
                    VALUES (%s, 1, 'demo', '{}', now(), 'you'), (%s, 2, 'demo', NULL, NULL, NULL)""", (yours, yours))
    reviewer = conn.execute("""INSERT INTO check_batches (kind, purpose, title, labeller)
                             VALUES ('short_sessions', 'labels', 't', 'reviewer') RETURNING id""").fetchone()[0]
    conn.commit()
    page = c.get("/privacy").text
    assert 'id="own"' in page
    assert ("1 mood check-in, 1 closeness rating, 1 trait rating of people and 1 label in checks") in page
    assert "demo" not in page  # counts only
    r = c.post("/privacy/own-ratings/delete", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/privacy?own_deleted=4#own"
    assert mood.count(conn) == 0 and conn.execute("SELECT count(*) FROM ratings").fetchone()[0] == 0
    assert conn.execute("SELECT array_agg(id) FROM check_batches").fetchone()[0] == [reviewer]  # the reviewing model's stays
    assert conn.execute("SELECT count(*) FROM check_items WHERE batch_id = %s", (yours,)).fetchone()[0] == 0
    assert "Deleted 4 ratings and labels." in c.get("/privacy?own_deleted=4").text


def test_check_ins_stay_inside_the_app(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'mood_entries', 'SELECT')").fetchone()[0] is False
    import tealeaves
    root = Path(tealeaves.__file__).parent
    for f in list((root / "mcp_server").glob("*.py")) + list((root / "metrics").glob("*.py")) + [root / "privacy" / "outbound.py"]:
        assert "mood_entries" not in f.read_text(), f
