"""Follow-ups and recent conversations lead to the conversation they are from (#285), and say so when it is gone.
Synthetic data only. Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

GONE = "The conversation is no longer available."


@pytest.fixture()
def seeded(conn):
    """(Ana's id, her two newest conversations), each with something you owe, and nothing else left open."""
    from test_overview import _ana, _loop
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    ana = _ana(conn)
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 2")]
    for sid in sids:
        _loop(conn, ana, sid)
    return ana, sids


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _links(html):
    return [int(sid) for sid in re.findall(r'href="/conversations/(\d+)"', html)]


def _part(html, start, end):
    return html.split(start, 1)[1].split(end, 1)[0]


def test_each_follow_up_leads_to_its_conversation(conn, seeded):
    from tealeaves.api import figures
    ana, sids = seeded
    assert [o["sid"] for o in figures.follow_ups(conn)] == sids
    assert [o["sid"] for g in figures.open_with(conn, ana, "Ana", datetime.now(timezone.utc).date()) for o in g["rows"]] == sids
    c = _client()
    for part in (_part(c.get(f"/people/{ana}").text, 'id="follow-ups"', "</section>"),
                 _part(c.get("/you").text, 'id="follow-ups"', "</section>"),
                 _part(c.get("/you/follow-ups").text, '<ul class="loops wide"', "</ul>")):
        assert _links(part) == sids and GONE not in part
        assert 'Read the conversation<span class="visually-hidden"> from ' in part  # each link says which one
    assert c.get(f"/conversations/{sids[0]}").status_code == 200


def test_each_recent_conversation_leads_to_its_messages(conn, seeded):
    ana, _ = seeded
    page = _client().get(f"/people/{ana}").text
    listed_on_page = _links(_part(page, 'id="left-off"', "</section>")) + _links(_part(page, 'id="recent"', "</section>"))
    listed = [r[0] for r in conn.execute("""SELECT s.id FROM findings f JOIN sessions s ON s.id = f.session_id
                                            WHERE f.kind = 'summary' ORDER BY s.started_at DESC LIMIT 9""")]
    assert listed_on_page == listed and listed


def test_a_follow_up_whose_conversation_is_gone_says_so(conn, seeded):
    ana, sids = seeded
    conn.execute("UPDATE findings SET session_id = NULL WHERE kind = 'open_loop' AND session_id = %s", (sids[0],))
    conn.commit()
    c = _client()
    for url in (f"/people/{ana}", "/you", "/you/follow-ups"):
        html = c.get(url).text
        assert html.count(GONE) == 1 and sids[1] in _links(html), url
        if url.startswith("/people"):   # with no day to show either, it still starts a line of its own
            assert 'display:block">Possible follow-up</span>' in html.split(GONE)[0][-80:]


def test_a_deleted_chat_takes_its_follow_ups_and_an_open_page_leads_to_a_plain_answer(conn, seeded):
    from tealeaves import chats
    from tealeaves.api import figures
    ana, sids = seeded
    chats.delete(conn, conn.execute("SELECT chat_id FROM sessions WHERE id = %s", (sids[0],)).fetchone()[0])
    conn.commit()
    assert figures.follow_ups(conn) == []
    gone = _client().get(f"/conversations/{sids[0]}")
    assert gone.status_code == 404 and "This conversation is no longer available</h1>" in gone.text


def test_forgetting_someone_does_the_same(conn, seeded):
    from tealeaves.api import figures
    from tealeaves.privacy import forget
    ana, sids = seeded
    forget.forget(conn, ana)
    conn.commit()
    assert figures.follow_ups(conn) == [] and figures.open_with(conn, ana, "Ana", datetime.now(timezone.utc).date()) == []
    assert _client().get(f"/conversations/{sids[0]}").status_code == 404
