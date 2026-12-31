"""Settings that redo work (#71): summaries only in set hours, your own model reading stand-ins, and a new
conversation gap, each confirmed with an estimate first.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _cfg(**analysis):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": analysis}))


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def test_model_jobs_run_only_in_their_hours():
    from tealeaves.rebuild import in_llm_hours, parse_hours
    at = lambda h, m=0: datetime(2026, 12, 20, h, m)  # noqa: E731
    assert in_llm_hours(_cfg(), at(14)) and parse_hours("nonsense") is None
    assert parse_hours(1320) is None and in_llm_hours(_cfg(llm_hours=1320), at(14))  # what YAML makes of 22:00
    night = _cfg(llm_hours="01:00-07:00")
    assert in_llm_hours(night, at(1)) and in_llm_hours(night, at(6, 59))
    assert not in_llm_hours(night, at(7)) and not in_llm_hours(night, at(0, 30))
    late = _cfg(llm_hours="22:00-06:00")  # over midnight
    assert in_llm_hours(late, at(23)) and in_llm_hours(late, at(2)) and not in_llm_hours(late, at(12))


def test_durations_in_words():
    from tealeaves.rebuild import how_long
    assert how_long(60) == "a few minutes" and how_long(40 * 60) == "about 40 minutes"
    assert how_long(4249 * 13) == "about 15 hours" and how_long(2 * 3600) == "about 2 hours"


def test_own_model_on_stand_ins_reads_and_records_them():
    from tealeaves.analysis import llm_jobs

    class Anon:
        def new_request(self):
            pass

        def pseudonymise(self, payload, purpose, sweep=None, caps=False, own=None, numbered=False, leaves=False, transcripts=frozenset()):
            self.call = (purpose, sweep, leaves)
            assert not caps  # it is on your network
            return SimpleNamespace(payload={k: v.replace("Ana", "Person_001") for k, v in payload.items()},
                                   put_back=lambda text: text)

        def detokenise(self, text):
            return text.replace("Person_001", "Ana")

    class Model:
        local_alias, outside_alias = "local-reader", "outside-reader"

        def complete_json(self, job_type, messages, schema, route, with_names=True):
            self.seen = messages
            return {"summary": "Person_001 asked about Saturday", "topics": [], "mood": "warm"}

    for reads, mark in [("names", ""), ("stand_ins", "+stand-ins")]:
        ctx = llm_jobs.Ctx.__new__(llm_jobs.Ctx)
        ctx.c, ctx.llm, ctx._anon, ctx.conn, ctx.job_id = _cfg(own_model_reads=reads), Model(), Anon(), None, 1
        ctx._counts, ctx.moved = {}, None
        res, route, model = ctx.run("session_summary", "You read chats.", "Ana: see you Saturday", [])
        assert route == "local" and model == "local-reader" + mark
        if reads == "stand_ins":
            assert ctx.llm.seen[1]["content"] == "Person_001: see you Saturday"
            assert ctx._anon.call == ("local:session_summary", False, False)  # nothing leaves: no extra check
            assert res["summary"] == "Ana asked about Saturday"
        else:
            assert ctx.llm.seen[1]["content"] == "Ana: see you Saturday" and not hasattr(ctx._anon, "call")


@needs_db
def test_outside_the_hours_model_jobs_wait_and_the_rest_run(conn):
    from tealeaves import jobs
    jobs.enqueue(conn, "session_summary", {"chat_id": 1}, priority=10)
    jobs.enqueue(conn, "classify", {}, priority=20)
    conn.commit()
    row = jobs.claim(conn, "gpu", tuple(jobs.MODEL_TYPES))
    assert row[1] == "classify"
    assert jobs.claim(conn, "gpu", tuple(jobs.MODEL_TYPES)) is None
    assert jobs.claim(conn, "gpu")[1] == "session_summary"


@needs_db
def test_the_rows_show_on_their_sections(conn):
    client = _client()
    assert "Hours for analysis" in _text(client.get("/settings/schedules").text)
    assert "What your own model reads" in _text(client.get("/settings/sharing").text)


@needs_db
def test_a_new_gap_is_confirmed_with_an_estimate_then_regroups(conn):
    from test_chat_delete import _seed
    _seed(conn)
    client = _client()
    form = {"analysis.tracked_only_llm": "True", "analysis.session_gap_hours": "6",
            "analysis.label_window_days": "180", "analysis.label_min_words": "2000",
            "analysis.open_loops_window_days": "90", "analysis.max_session_messages": "200",
            "analysis.rollup_history_runs": "20"}
    page = _text(client.post("/settings/analysis", data=form).text)
    assert "Conversation gap: 3 hours to 6 hours" in page and "Conversations now:" in page
    assert "Save and rewrite the summaries" in page
    assert conn.execute("SELECT count(*) FROM settings WHERE source = 'ui'").fetchone()[0] == 0
    res = client.post("/settings/analysis", data={**form, "confirmed": "1"}, follow_redirects=False)
    assert "grouped+into+conversations+again" in res.headers["location"]
    assert conn.execute("SELECT value FROM settings WHERE key = 'analysis.session_gap_hours'").fetchone()[0] == 6
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0] == 1


@needs_db
def test_switching_to_stand_ins_is_confirmed_then_resummarises(conn):
    from test_chat_delete import _seed
    s = _seed(conn)
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (s["api_person"],))
    conn.commit()
    client = _client()
    form = {"analysis.outside.enabled": "False", "analysis.outside.require_preview": "per_job_type",
            "analysis.own_model_reads": "stand_ins", "anonymiser.presidio": "on", "anonymiser.llm_sweep": "on",
            "anonymiser.dates": "relative"}
    page = _text(client.post("/settings/sharing", data=form).text)
    assert "What your own model reads: stand-ins" in page and "Every summary is written again" in page
    conn.execute("DELETE FROM jobs")
    conn.commit()
    res = client.post("/settings/sharing", data={**form, "confirmed": "1"}, follow_redirects=False)
    assert "being+written+again" in res.headers["location"]
    queued = conn.execute("SELECT scope->>'chat_id' FROM jobs WHERE type = 'session_summary'").fetchall()
    assert queued == [(str(s["api_chat"]),)]  # the tracked direct chat only
