"""Days and months counted where you are, not in UTC (#240): the topic months, the outside budget's month and the
pipeline metrics' days, with the timezone set to Singapore (UTC+8, no daylight saving)."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
SGT = ZoneInfo("Asia/Singapore")


def _singapore(conn):
    conn.execute("""INSERT INTO settings (key, value, source) VALUES ('timezone', %s, 'ui')
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, source = 'ui'""", (json.dumps("Asia/Singapore"),))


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
