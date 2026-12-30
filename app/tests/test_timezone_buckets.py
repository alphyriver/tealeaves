"""Days and months counted where you are, not in UTC (#240): the topic months, the outside budget's month and the
pipeline metrics' days, with the timezone set to Singapore (UTC+8, no daylight saving). And the days and months that pages
say, ahead of UTC and behind it, whatever zone the database answers in (#613)."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
SGT = ZoneInfo("Asia/Singapore")


def _zone(conn, name):
    conn.execute("""INSERT INTO settings (key, value, source) VALUES ('timezone', %s, 'ui')
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, source = 'ui'""", (json.dumps(name),))


def _singapore(conn):
    _zone(conn, "Asia/Singapore")


def test_a_topic_month_is_the_month_where_you_are(conn):
    from tealeaves.api import figures
    _singapore(conn)
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', 't1', 'direct') "
                        "RETURNING id").fetchone()[0]
    late = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)  # 1 Nov, 04:00 in Singapore
    mid = conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body) "
                       "VALUES (%s, '1', true, %s, 'hi') RETURNING id", (chat, late)).fetchone()[0]
    sid = conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, 1, 1, 'h') RETURNING id""",
        (chat, late, late, mid, mid)).fetchone()[0]
    (row,) = figures.topic_months(conn, [{"name": "x", "session_ids": [sid]}], date(2026, 11, 15))
    assert [m["n"] for m in row["months"]][-2:] == [0, 1]  # counted in November, not October


def test_the_outside_budget_month_starts_at_midnight_where_you_are(conn):
    from tealeaves.privacy import outbound
    _singapore(conn)
    start = datetime.now(SGT).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    conn.execute("""INSERT INTO llm_usage (at, route, model, prompt_tokens, completion_tokens)
                    VALUES (%s, 'outside', 'm', 100, 0), (%s, 'outside', 'm', 7, 0)""",
                 (start - timedelta(hours=1), start + timedelta(hours=1)))
    assert outbound.month_tokens(conn) == 7  # an hour before the local month began is last month's


def test_pipeline_metrics_count_days_where_you_are(conn):
    from tealeaves.metrics import push
    _singapore(conn)
    late = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)  # 1 Nov in Singapore
    conn.execute("INSERT INTO llm_usage (at, route, model, prompt_tokens) VALUES (%s, 'local', 'm', 5)", (late,))
    conn.execute("INSERT INTO outbound_log (at, destination, payload_hash) VALUES (%s, 'mcp', 'h')", (late,))
    noon = int(datetime(2026, 11, 1, 12, 0, tzinfo=SGT).timestamp() * 1000)
    lines = push.pipeline_lines(conn)
    for name in ("tealeaves_llm_tokens_total", "tealeaves_outbound_payloads_total"):
        (ln,) = [x for x in lines if x.startswith(name)]
        assert int(ln.split()[2]) == noon, ln


# ---------------------------------------------------------------- what pages say (#613)

AHEAD = ("Asia/Singapore", datetime(2025, 12, 31, 20, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 4, 0))
BEHIND = ("America/New_York", datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc), datetime(2025, 12, 31, 22, 0))
both_ways = pytest.mark.parametrize("zone, at, local", [AHEAD, BEHIND], ids=["ahead of UTC", "behind UTC"])


@pytest.fixture(params=["UTC", "Pacific/Kiritimati"], ids=["database in UTC", "database elsewhere"])
def database_zone(request, monkeypatch):
    """The zone the app's own connections get their timestamps in."""
    monkeypatch.setenv("PGTZ", request.param)


def _page(path):
    from test_messaging_share import _client
    r = _client().get(path)
    assert r.status_code == 200
    return " ".join(r.text.split())


def _person(conn, at, messages=6):
    """(you, Ana): a conversation with Ana that you began at that moment, a message a minute, one of them yours in two."""
    from tealeaves import config as cfg
    from tealeaves import db
    me = db.ensure_me(conn, cfg.Config.load(conn))
    ana = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana', true) RETURNING id").fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 't1', 'direct', %s) RETURNING id""", (ana,)).fetchone()[0]
    ids = [conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                           VALUES (%s, %s, %s, %s, %s, 'how was it?') RETURNING id""",
                        (chat, str(i), ana if i % 2 else me, i % 2 == 0, at + timedelta(minutes=i))).fetchone()[0]
           for i in range(messages)]
    conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                          gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, %s, 1, 'h')""",
                 (chat, at, at + timedelta(minutes=messages - 1), ids[0], ids[-1], messages))
    return me, ana


@both_ways
def test_since_when_is_the_month_where_you_are(conn, database_zone, zone, at, local):
    _zone(conn, zone)
    _me, ana = _person(conn, at)
    conn.commit()
    assert f"6 messages</b> with Ana since {local:%B %Y}" in _page(f"/people/{ana}")
    assert f"<b>3 messages</b> since {local:%B %Y}" in _page("/you")


def test_a_life_event_stands_at_its_day_where_you_are(conn, database_zone):
    """An event is kept at noon where you are, which is still the day before in UTC from 13 hours ahead on."""
    from tealeaves import config as cfg
    from tealeaves.analysis.stats import rebuild_rollups
    from test_messaging_share import _client
    _zone(conn, "Pacific/Kiritimati")
    me, ana = _person(conn, datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc))
    conn.execute("UPDATE messages SET sent_at = sent_at + interval '20 days' WHERE platform_message_id = '5'")
    rebuild_rollups(conn, cfg.Config.load(conn), me)
    conn.commit()
    r = _client().post("/events", data={"at": "2026-01-12", "text": "Ana moves house", "person_id": str(ana)},
                       follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    page = _page(f"/people/{ana}")
    assert 'title="Ana moves house, 12 January 2026"' in page
    assert "--at:33.3%" in page  # the first day of the second of four weeks, which start on 5 January


@both_ways
def test_a_check_names_a_conversation_by_its_day_where_you_are(conn, zone, at, local):
    from tealeaves import checks
    _zone(conn, zone)
    _person(conn, at)
    checks.create_session_batch(conn, n=1, seed=1)
    assert conn.execute("SELECT subject FROM check_items").fetchall() == [(f"a conversation with Ana, {local:%-d %b %Y}",)]


@both_ways
def test_accounts_and_devices_show_the_time_where_you_are(conn, database_zone, zone, at, local):
    _zone(conn, zone)
    conn.execute("""INSERT INTO accounts (id, provider, subject, username, access, created_at) OVERRIDING SYSTEM VALUE
                    VALUES (0, 'builtin', 'admin', 'admin', 'admin', %s), (1, 'oidc', 'sam', 'sam', 'waiting', %s)""", (at, at))
    conn.execute("""INSERT INTO auth_sessions (token_hash, account_id, last_seen_at, expires_at, device)
                    VALUES ('h', 0, %s, now() + interval '1 day', 'Firefox')""", (at,))
    conn.commit()
    page = _page("/settings/signin")
    assert f"Waiting since {local:%-d %b %H:%M}" in page
    assert f"Firefox, last used {local:%-d %b %H:%M}." in page


@both_ways
def test_the_year_of_your_pace_begins_at_midnight_where_you_are(conn, monkeypatch, zone, at, local):
    from tealeaves.api import figures
    today = date(2026, 12, 16)
    first = figures.week_start(today) - timedelta(days=7 * 51)  # the Monday that the 52 weeks begin on
    monday = datetime.combine(first, datetime.min.time(), ZoneInfo(zone))
    _person(conn, monday, messages=1)
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                    SELECT id, 'before', true, %s, 'hi' FROM chats""", (monday - timedelta(minutes=1),))
    seen = []
    monkeypatch.setattr(figures, "_quiet", seen.append)
    figures.everyone_quieter(conn, today, zone)
    assert seen == [[1] + [0] * 51]
