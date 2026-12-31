"""Numbers the MCP tools report (issue #32).

- list_people counted a person's messages once per handle, and left out people you only share groups with.
- person_profile averaged weekly medians and weekly ratios, so one slow week with a single reply pulled the
  "median" reply time far above every monthly median.
- self_profile's style shift ignored window_days and always reported all-time values.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
from datetime import date, datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _person(conn, name, **flags):
    cols = ", ".join(["display_name", *flags])
    marks = ", ".join(["%s"] * (1 + len(flags)))
    return conn.execute(f"INSERT INTO persons ({cols}) VALUES ({marks}) RETURNING id",
                        (name, *flags.values())).fetchone()[0]


def _chat(conn, kind, key, counterpart=None, **flags):
    cols = ", ".join(["platform", "platform_chat_id", "kind", "counterpart_person_id", *flags])
    marks = ", ".join(["%s"] * (4 + len(flags)))
    return conn.execute(f"INSERT INTO chats ({cols}) VALUES ({marks}) RETURNING id",
                        ("telegram", key, kind, counterpart, *flags.values())).fetchone()[0]


def _messages(conn, chat, sender, n, is_me=False, start=0):
    now = datetime.now(timezone.utc)
    for i in range(n):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (chat, f"{sender}-{start + i}", sender, is_me, now - timedelta(hours=i + 1)))


def _rollup(conn, pid, weeks_ago, **metrics):
    today = datetime.now(timezone.utc).date()  # the app's day in the tests, not the machine's (#662)
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks_ago)
    for metric, value in metrics.items():
        conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                        VALUES (%s, 'person', 'week', %s, %s, %s)""", (pid, start, metric.replace("__", "."), value))


@pytest.fixture(autouse=True)
def secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())


@pytest.fixture()
def archive(conn):
    from tealeaves import config as cfg
    me = _person(conn, "Me", tracked=True)
    cfg.set_state(conn, "me_person_id", me)
    ana = _person(conn, "Ana", tracked=True)
    ben = _person(conn, "Ben")
    cleo = _person(conn, "Cleo", tracked=True, excluded=True)
    for pid, uid in ((ana, "1"), (ana, "name:Ana"), (ben, "2"), (cleo, "3")):
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                     (pid, uid))
    direct = _chat(conn, "direct", "d-ana", ana)
    _messages(conn, direct, ana, 3)
    _messages(conn, direct, me, 2, is_me=True)
    group = _chat(conn, "group", "g-1")
    _messages(conn, group, ben, 4)
    _messages(conn, group, ana, 1, start=100)
    _messages(conn, _chat(conn, "direct", "d-cleo", cleo), cleo, 7)
    conn.commit()
    return {"me": me, "ana": ana, "ben": ben, "cleo": cleo}


def test_list_people_counts_each_message_once(archive):
    from tealeaves.mcp_server.server import list_people
    out = list_people(tracked_only=True)
    assert out["total"] == 1
    (ana,) = out["people"]
    assert ana["messages"] == 5  # both directions, not doubled by her two handles
    assert ana["group_messages_sent"] == 1
    assert ana["has_direct_chat"] is True


def test_list_people_includes_group_only_people(archive):
    from tealeaves.mcp_server.server import list_people
    out = list_people(tracked_only=False)
    assert out["total"] == 2  # Ana and Ben; Cleo is excluded, Self is never listed
    ben = out["people"][1]
    assert (ben["messages"], ben["group_messages_sent"], ben["has_direct_chat"], ben["tracked"]) == (0, 4, False, False)
    assert len(list_people(tracked_only=False, limit=1)["people"]) == 1


def test_profile_median_is_not_pulled_by_one_slow_week(conn):
    from tealeaves.mcp_server.server import _summary
    pid = _person(conn, "Ana", tracked=True)
    _rollup(conn, pid, 1, reply_latency_median__received=10, turns__received=50,
            questions__sent=1, messages__sent=10)
    _rollup(conn, pid, 2, reply_latency_median__received=20, turns__received=40,
            questions__sent=50, messages__sent=100)
    _rollup(conn, pid, 3, reply_latency_median__received=86400, turns__received=1)
    out = _summary(conn, "person", pid, datetime.now(timezone.utc).date() - timedelta(days=180))
    assert out["reply_latency_median.received"] == 10  # the old mean of weekly medians was 28,810
    assert out["question_ratio.sent"] == round(51 / 110, 3)  # from totals, not the mean of 0.1 and 0.5
    assert out["messages.sent"] == 110


def test_style_shift_follows_window_days(archive, conn):
    from tealeaves.mcp_server.server import self_profile
    ana, ben = archive["ana"], archive["ben"]
    # A year ago you wrote long messages to Ana; this month short ones.
    _rollup(conn, ana, 52, messages__sent=10, words__sent=400)
    _rollup(conn, ana, 1, messages__sent=10, words__sent=40)
    _rollup(conn, ben, 1, messages__sent=10, words__sent=160)
    conn.commit()
    recent = self_profile(window_days=30)["style_shift_by_contact"]
    (row,) = recent.values()  # Ana only: Ben isn't tracked
    assert row["msg_length"] == 4.0
    assert row["msg_length_diff"] == 4.0 - 200 / 20  # against your average with everyone in the window
    yearly = self_profile(window_days=400)["style_shift_by_contact"]
    assert next(iter(yearly.values()))["msg_length"] == 22.0


@pytest.mark.parametrize("zone, now, today", [
    ("Asia/Singapore", "2026-12-06T22:30:00+00:00", date(2026, 12, 7)),    # the next day already
    ("America/New_York", "2026-12-07T02:30:00+00:00", date(2026, 12, 6)),  # still the day before
])
def test_a_window_begins_on_a_day_of_the_apps_zone(archive, conn, monkeypatch, zone, now, today):
    """#618: the rollups' days are the app's, so the window's first day and "days ago" are too, whatever the server's."""
    from tealeaves.mcp_server import server

    class Pinned(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(now).astimezone(tz)

    monkeypatch.setattr(server, "datetime", Pinned)
    monkeypatch.setenv("TEALEAVES__TIMEZONE", zone)
    for back in (0, 1, 7, 8):
        conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                        VALUES (NULL, 'all', 'day', %s, 'messages.sent', %s)""", (today - timedelta(days=back), back))
    conn.commit()
    points = server.get_metrics(["messages.sent"], window_days=7, period="day")["series"]["messages.sent"]
    assert [(p["days_ago"], p["value"]) for p in points] == [(7, 7), (1, 1), (0, 0)]
