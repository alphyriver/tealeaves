"""Small pieces around the pages: job retries and counts, a long conversation cut to its start and end, form
posts from another site refused, the model server's state when garbled or fresh, config lookups, the timing
of summaries, upload checks, figures with nothing to show, who stays in a merge, mood check-in limits, the
Telegram switch for the chats a search shows, and how the web server is started.

Database tests need DATABASE_URL (see conftest.py) and are skipped without it; the rest run anywhere.
"""
import io
import os
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _job(conn, key, status="running", queue="gpu"):
    return conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES (%s, 'topics', %s, %s) RETURNING id",
                        (queue, key, status)).fetchone()[0]


# ---------------------------------------------------------------- jobs

@needs_db
def test_a_failing_job_backs_off_then_stops_after_its_last_try(conn):
    from tealeaves import jobs
    jid = _job(conn, "a")
    jobs.fail(conn, jid, attempts=2, error="x" * 5000)
    status, err, wait = conn.execute(
        "SELECT status, last_error, extract(epoch FROM run_after - now()) FROM jobs WHERE id = %s", (jid,)).fetchone()
    assert status == "pending" and len(err) == 4000 and 230 < float(wait) <= 240  # 60 * 2 * 2 seconds
    jobs.fail(conn, jid, attempts=3, error="gave up")
    assert conn.execute("SELECT status, last_error, finished_at IS NOT NULL FROM jobs WHERE id = %s",
                        (jid,)).fetchone() == ("failed", "gave up", True)


@needs_db
def test_pending_counts_cover_both_queues_even_when_empty(conn):
    from tealeaves import jobs
    assert jobs.pending_counts(conn) == {"cpu": 0, "gpu": 0}
    _job(conn, "a", "pending")
    _job(conn, "b", "running")
    _job(conn, "c", "done")
    _job(conn, "d", "pending", queue="cpu")
    assert jobs.pending_counts(conn) == {"cpu": 1, "gpu": 2}


# ---------------------------------------------------------------- sessions

@needs_db
def test_a_long_conversation_is_read_from_its_start_and_end(conn):
    from tealeaves.analysis.sessions import build_sessions, session_messages
    from test_chat_delete import _chat, _import
    _import(conn, "api", [_chat("70", "Noor", "user70", "user70", n=10)])
    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    build_sessions(conn, chat, 6)
    sid = conn.execute("SELECT id FROM sessions").fetchone()[0]
    everything = session_messages(conn, sid)
    assert [r[4] for r in everything] == [f"message {i}" for i in range(10)]
    assert [r[4] for r in session_messages(conn, sid, limit=4)] == ["message 0", "message 1", "message 8", "message 9"]
    assert session_messages(conn, sid, limit=20) == everything
    assert everything[1][3] is True and everything[0][5] == "Noor"  # is_me, sender's name


# ---------------------------------------------------------------- guard

@needs_db
def test_a_form_posted_from_another_site_is_refused(conn):
    from tealeaves import mood
    mood.save(conn, date.today(), date.today(), 60, {i: 3 for i in mood.ITEMS}, None)
    conn.commit()
    res = _client().post("/mood/delete-all", headers={"origin": "https://evil.example"}, follow_redirects=False)
    assert res.status_code == 403 and res.text == "Forbidden: this form was sent from another site.\n"
    assert conn.execute("SELECT count(*) FROM mood_entries").fetchone()[0] == 1


# ---------------------------------------------------------------- model server state

@needs_db
def test_a_garbled_model_server_state_reads_as_unknown(conn):
    from tealeaves import config as cfg
    from tealeaves import health
    cfg.set_state(conn, health.KEY, {"down_since": "yesterday-ish", "checked_at": 12, "last_ok": None, "error": "x"})
    assert health.state(conn) == {"down_since": None, "checked_at": None, "last_ok": None, "error": "x"}
    assert not health.waiting(conn)


@needs_db
def test_a_model_server_that_just_answered_is_not_written_again(conn):
    from tealeaves import config as cfg
    from tealeaves import health
    health.mark_ok(conn)
    first = cfg.get_state(conn, health.KEY)
    health.mark_ok(conn)  # within the minute: nothing to change
    assert cfg.get_state(conn, health.KEY) == first
    health.mark_down(conn, "connection refused")
    health.mark_ok(conn)  # down to up always writes
    after = health.state(conn)
    assert after["down_since"] is None and after["error"] is None


# ---------------------------------------------------------------- config

def test_config_lookups_through_lists_and_brackets():
    from tealeaves import config as cfg
    c = cfg.Config({"a": {"b": 1}, "names": ["x", "y"]})
    assert c["a.b"] == 1 and c["a.c"] is None
    assert c.get("names.first", "none") == "none"  # a list has no keys
    assert cfg.get_path({"a": 5}, "a.b", default=0) == 0


@needs_db
def test_only_page_settings_can_be_set_from_the_page(conn):
    from tealeaves import config as cfg
    with pytest.raises(ValueError, match="cannot be changed from the web UI"):
        cfg.set_ui_setting(conn, "llm.base_url", "http://elsewhere")
    assert conn.execute("SELECT count(*) FROM settings WHERE source = 'ui'").fetchone()[0] == 0


# ---------------------------------------------------------------- rebuild timing

@needs_db
def test_summary_time_is_the_median_gap_between_recent_summaries(conn):
    from tealeaves import rebuild
    gaps = [30, 40, 45, 50, 55, 60, 70, 80, 90, 100, 900]  # one long pause (over 600 s) is ignored
    at = T0
    conn.execute("INSERT INTO llm_usage (at, route, model, job_type) VALUES (%s, 'local', 'm', 'session_summary')", (at,))
    for g in gaps:
        at += timedelta(seconds=g)
        conn.execute("INSERT INTO llm_usage (at, route, model, job_type) VALUES (%s, 'local', 'm', 'session_summary')", (at,))
    conn.execute("INSERT INTO llm_usage (at, route, model, job_type) VALUES (%s, 'claude', 'c', 'session_summary')", (at,))
    assert rebuild.seconds_per_summary(conn) == 60.0  # the middle of the ten counted gaps (sorted, index 5)


# ---------------------------------------------------------------- upload checks

def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


@needs_db
def test_a_new_zipped_export_passes_and_an_unknown_file_kind_does_not(conn, tmp_path):
    from tealeaves.importers import upload_check
    p = tmp_path / "export.zip"
    p.write_bytes(_zip({"ChatExport_2026-12-01/result.json": b'{"chats": {"list": []}}'}))
    assert upload_check.check(conn, p, ".zip") == ("ok", None)
    p.write_bytes(_zip({"ChatExport/messages.html": b"<div class='history'></div>"}))
    assert upload_check.check(conn, p, ".zip") == ("ok", None)
    assert upload_check.check(conn, p, ".txt") == ("not_export", None)


# ---------------------------------------------------------------- figures

@needs_db
def test_give_and_take_leaves_out_rows_with_nothing_on_either_side(conn):
    from tealeaves.api import figures
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ola') RETURNING id").fetchone()[0]
    month = date.today().replace(day=1)
    for metric, value in (("messages.sent", 12), ("messages.received", 8), ("questions.sent", 0),
                          ("questions.received", 0)):
        conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                        VALUES (%s, 'person', 'month', %s, %s, %s)""", (pid, month, metric, value))
    rows = figures.give_and_take(conn, pid, date.today())
    assert [r["label"] for r in rows] == ["Messages"]
    assert rows[0] == {"label": "Messages", "you": "12", "them": "8", "you_w": 100, "them_w": 67}


def test_quieter_needs_twelve_weeks_to_compare():
    from tealeaves.api import figures
    assert figures._quiet([10.0] * 11) is None
    assert figures._quiet([10.0] * 10 + [0.0, 0.0]) is not None


# ---------------------------------------------------------------- merge

@needs_db
def test_with_no_platform_ids_on_either_side_the_one_seen_first_stays(conn):
    from tealeaves import people_merge
    a, b = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()[0]
            for n in ("Ana", "Ana")]
    assert people_merge.which_stays(conn, b, a) == (a, b)
    assert people_merge.which_stays(conn, a, b) == (a, b)


# ---------------------------------------------------------------- mood

@needs_db
def test_a_mood_out_of_range_is_refused_and_the_page_says_so(conn):
    from tealeaves import mood
    today = date.today()
    with pytest.raises(mood.CheckInError, match="Move the slider"):
        mood.save(conn, today, today, 101, {i: 3 for i in mood.ITEMS}, None)
    conn.rollback()
    res = _client().post("/mood", data={"day": "yesterday", "valence": "-5", **{i: "3" for i in mood.ITEMS}},
                         follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/mood?day=yesterday&error=Move+the+slider+to+say+how+the+day+was."
    assert conn.execute("SELECT count(*) FROM mood_entries").fetchone()[0] == 0


@needs_db
def test_deleting_a_check_in_needs_a_real_day(conn):
    from tealeaves import mood
    today = date.today()
    mood.save(conn, today, today, 70, {i: 4 for i in mood.ITEMS}, None)
    conn.commit()
    res = _client().post("/mood/delete", data={"day": "last Tuesday"}, follow_redirects=False)
    assert res.headers["location"] == "/mood?error=Pick+the+day+to+delete."
    assert conn.execute("SELECT count(*) FROM mood_entries").fetchone()[0] == 1


# ---------------------------------------------------------------- telegram

@needs_db
def test_switching_the_chats_a_search_shows_skips_ones_that_cannot_be_pulled(conn):
    from tealeaves import config as cfg
    from tealeaves import telegram_account as tg
    for pid, kind, title, members in (("81", "direct", "Hana", 2), ("82", "group", "Hana's choir", 300),
                                      ("83", "channel", "Hana news", None), ("84", "group", "Hana family", 6),
                                      ("85", "direct", "Ivo", 2)):
        conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at)
                        VALUES (%s, %s, %s, %s, now())""", (pid, kind, title, members))
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "ask")
    conn.commit()
    res = _client().post("/telegram/chats/pull", data={"which": "shown", "q": "hana", "show": "all", "on": "1"},
                         follow_redirects=False)
    assert "2+chats+will+be+pulled" in res.headers["location"] and "q=hana" in res.headers["location"]
    assert tg.selection(conn)[0] == {"81", "84"}  # the big group and the channel are left alone


# ---------------------------------------------------------------- serving

def test_the_web_server_listens_on_api_port(monkeypatch):
    import uvicorn
    from tealeaves.api import app as web
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    monkeypatch.setenv("API_PORT", "9123")
    web.main()
    assert seen == {"app": web.app, "host": "0.0.0.0", "port": 9123, "log_level": "info"}
