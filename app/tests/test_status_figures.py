"""What Status says of a new install (#430): moods counted over the messages that can have one, the time left at the
pace of now, figures sent only where there is an address for them, and the time zone nobody set. Needs DATABASE_URL
(see conftest.py); skipped without it.
"""
import os

import pytest

from test_cov_llm_jobs import _cfg, _seed

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

def _status():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get("/status").text


def _moods(conn):
    from tealeaves.api import figures
    return next(s for s in figures.pipeline(conn)["steps"] if s["name"] == "Moods scored")


def test_moods_are_done_once_every_message_with_text_has_one(conn):
    from tealeaves.analysis import classifier
    chat_id, _pid = _seed(conn, sessions=2)  # eight messages with text
    for n, (body, media) in enumerate(((None, "photo"), (None, "voice_message"), ("joined", "service"))):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, media_type)
                        VALUES (%s, %s, false, now(), %s, %s)""", (chat_id, f"m{n}", body, media))
    assert _moods(conn)["pct"] == 0 and _moods(conn)["note"].startswith("0 of 8 messages with text")
    c = _cfg(analysis__classifier={"backend": "lexicon"})
    classifier.classify_pending(conn, c, limit=3)
    assert _moods(conn)["pct"] == 38 and _moods(conn)["note"].startswith("3 of 8 messages with text")
    classifier.classify_pending(conn, c)
    assert _moods(conn)["pct"] == 100 and _moods(conn)["note"] == "Every message with text"
    # one that is never scored, as its chat is kept out, doesn't hold the step back either
    other = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded) VALUES
                            ('telegram', 'out', 'direct', true) RETURNING id""").fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                    VALUES (%s, '1', false, now(), 'hello')""", (other,))
    assert _moods(conn)["pct"] == 100


def _summaries(conn, *ages):
    """A summary written each of these many seconds ago."""
    for i, age in enumerate(ages):
        conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, payload, created_at)
                        VALUES ('summary', %s, 'local', 'm', 'v', '{}', now() - make_interval(secs => %s))""",
                     (f"k{i}", age))


def test_the_time_left_goes_by_the_pace_now_not_an_hours_average(conn):
    from tealeaves.api import figures
    assert figures._pace(conn) == 0
    _summaries(conn, 10)
    assert figures._pace(conn) == 0  # one says nothing about pace yet
    conn.execute("DELETE FROM findings")
    _summaries(conn, 1, 1201)
    assert 2.9 <= figures._pace(conn) <= 3  # the second took 20 minutes
    conn.execute("DELETE FROM findings")
    _summaries(conn, 1200, 3700, 3 * 3600 + 60)
    assert 0.9 <= figures._pace(conn) <= 1  # one in the last hour: the newest two, over the time since the older
    conn.execute("DELETE FROM findings")
    # ten in the slow first part of the hour, then one every four seconds
    _summaries(conn, *range(3500, 500, -300), *range(4, 164, 4))
    assert 860 <= figures._pace(conn) <= 880  # the hour's average would be 50 an hour, and 17 times as long
    conn.execute("DELETE FROM findings")
    _summaries(conn, *range(600, 3600, 300))  # none for ten minutes: slower than when they came every five
    assert 9 <= figures._pace(conn) <= 10


def test_the_lede_says_the_time_left(conn):
    chat_id, _pid = _seed(conn, sessions=4)
    conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key) VALUES ('gpu', 'session_summary', '{}', 'k')")
    _summaries(conn, 30, 60)
    conn.commit()
    assert "under an hour to go at this pace" in _status()


def test_figures_are_sent_only_where_there_is_an_address(conn, monkeypatch):
    from tealeaves import config as cfg, jobs, worker
    from tealeaves.metrics import push
    _seed(conn, sessions=2)
    c = cfg.Config.load(conn)
    assert push.address(conn, c) == "" and push.push(conn, c) == {"skipped": "no victoriametrics_url"}
    worker.h_rollups(conn, c, None, {})
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'metrics_push'").fetchone()[0] == 0
    jobs.finish(conn, jobs.enqueue(conn, "metrics_push", {}), "failed", "no such host")  # from before the upgrade
    jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    assert "Sending figures to Grafana</b> failed" in _status()
    worker._drop_pushes(conn, c)
    conn.commit()
    page = _status()
    assert "Sending figures to Grafana is off, because no address is set for them." in page and "failed" not in page

    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://127.0.0.1:9/")
    c = cfg.Config.load(conn)
    assert push.address(conn, c) == "http://127.0.0.1:9"
    worker.h_rollups(conn, c, None, {})
    worker._drop_pushes(conn, c)
    conn.commit()
    assert conn.execute("SELECT status FROM jobs WHERE type = 'metrics_push'").fetchall() == [("pending",)]
    assert "Sending figures to Grafana is off" not in _status()


def test_taking_out_an_address_of_your_own_sends_nothing(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://127.0.0.1:9")
    cfg.set_state(conn, push.ROLLUPS_SENT, "a fingerprint")
    push.settle_address(conn, cfg.Config.load(conn))
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    push.settle_address(conn, cfg.Config.load(conn))
    assert push.address(conn, cfg.Config.load(conn)) == ""


@pytest.mark.parametrize("sent", ["a fingerprint", "a finished push"])
def test_an_install_that_used_the_stacks_own_address_keeps_it_until_told_otherwise(conn, monkeypatch, tmp_path, sent):
    from tealeaves import config as cfg, jobs
    from tealeaves.metrics import push
    def start():  # as the worker does; and what Status and the jobs go by then
        c = cfg.Config.load(conn)
        before = push.address(conn, c)
        push.settle_address(conn, c)
        assert push.address(conn, c) == before
        return before

    if sent == "a fingerprint":
        cfg.set_state(conn, push.ROLLUPS_SENT, sent)
    else:  # up to 0.8.0
        jobs.finish(conn, jobs.enqueue(conn, "metrics_push", {}), "done")
    assert start() == start() == push.BUNDLED
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "")
    assert start() == ""
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    assert start() == ""  # told once
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{push.USES_BUNDLED}",))
    (tmp_path / "c.yaml").write_text('metrics:\n  victoriametrics_url: ""\n')
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "c.yaml"))
    assert push.address(conn, cfg.Config.load(conn)) == ""


def test_status_says_that_times_are_in_utc_until_a_zone_is_set(conn, monkeypatch):
    said = "Every date and time is in UTC, because no time zone is set."
    assert said in _status()  # before the first import too
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berlin")
    assert said not in _status()
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "UTC")  # chosen
    assert said not in _status()
    from tealeaves import config as cfg
    assert "TEALEAVES__TIMEZONE=UTC" in cfg.env_lines(cfg.Config.load(conn))  # and kept on a move to .env
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "")
    assert said in _status()
