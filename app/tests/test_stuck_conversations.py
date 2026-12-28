"""One conversation the model can't summarise doesn't hold up the rest of its chat (#341). Synthetic chats only."""

from __future__ import annotations

import re
import threading

import pytest
from test_cov_llm_jobs import FakeLLM, _ctx, _jobs, _seed, needs_db
from test_slow_answers import _run

from tealeaves import health, jobs, worker
from tealeaves import llm as llm_mod
from tealeaves.analysis import llm_jobs
from tealeaves.privacy import outbound

pytestmark = needs_db

MISMATCH = "session_summary: output did not match schema after retry"
SLOW = "the model took longer than 600 seconds to answer (Model timeout in Settings)"
LATER = ["open_loops", "person_labels", "rollups", "self_profile", "topics"]


def _bad(): return llm_mod.LLMError(MISMATCH)


def _slow(): return llm_mod.ModelTooSlow(SLOW, server_up=True)


def _down(): return llm_mod.ModelServerDown("the model server isn't answering")


class Reader(FakeLLM):
    """Summarises, except where `fails` has an error for that conversation, counted from the oldest. `read` lists
    the conversations it was asked about, in order."""

    def __init__(self, fails=None):
        super().__init__()
        self.fails, self.read = fails or {}, []

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        if job_type == "session_summary":
            n = int(re.search(r"Lunch number (\d+)", messages[-1]["content"]).group(1))
            self.read.append(n)
            if n in self.fails:
                raise self.fails[n]()
        return super().complete_json(job_type, messages, schema, route, gate)


def _chat(conn, sessions: int, fails: dict):
    chat_id, _pid = _seed(conn, sessions=sessions)
    conn.execute("DELETE FROM jobs")
    conn.execute("""UPDATE messages m SET body = 'Lunch number ' || s.n FROM (
                        SELECT first_message_id, row_number() OVER (ORDER BY started_at) - 1 AS n
                        FROM sessions WHERE chat_id = %s) s WHERE m.id = s.first_message_id""", (chat_id,))
    conn.commit()
    llm = Reader(fails)
    return chat_id, llm, lambda **scope: llm_jobs.job_session_summary(
        _ctx(conn, llm=llm), {"chat_id": chat_id, **scope})


def _summarised(conn, chat_id) -> list[int]:
    """The conversations with a summary, counted from the oldest."""
    return [n for n, has in enumerate(r[0] for r in conn.execute(
        """SELECT EXISTS (SELECT 1 FROM findings f WHERE f.session_id = s.id AND f.kind = 'summary')
           FROM sessions s WHERE chat_id = %s ORDER BY started_at""", (chat_id,))) if has]


def _queued(conn) -> list[str]:
    return sorted({t for t, _ in _jobs(conn)} - {"embed_sessions"})


@pytest.mark.parametrize("error, why", [(_bad, MISMATCH), (_slow, SLOW)])
def test_the_other_conversations_are_summarised_when_one_always_fails(conn, error, why):
    chat_id, _llm, job = _chat(conn, 4, {1: error})
    out = job()
    assert _summarised(conn, chat_id) == [0, 2, 3] and _queued(conn) == LATER
    assert out["summarised"] == 3 and out["not_summarised"] == 1 and out["errors"] == [f"1 conversation: {why}"]


def test_a_conversation_that_failed_is_asked_about_again_after_the_others(conn):
    chat_id, llm, job = _chat(conn, 4, {0: _bad, 1: _bad})
    job()
    conn.execute("DELETE FROM findings WHERE session_id = (SELECT max(id) FROM sessions)")
    llm.fails = {0: _bad}
    out = job()
    assert llm.read == [0, 1, 2, 3, 3, 0, 1]
    assert out["summarised"] == 2 and _summarised(conn, chat_id) == [1, 2, 3]


def _worker_job(conn, monkeypatch, llm, chat_id) -> int:
    """The chat's summary job, run by the worker with this model."""
    monkeypatch.setattr(worker, "LLM", lambda c, conn: llm)
    llm.http = type("Http", (), {"close": lambda self: None})()
    health.check_now(conn)
    return jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=1)


def test_the_job_fails_after_three_tries_when_no_conversation_can_be_summarised(conn, monkeypatch):
    chat_id, llm, _job = _chat(conn, 3, dict.fromkeys(range(3), _bad))
    jid = _worker_job(conn, monkeypatch, llm, chat_id)
    got = [_run(conn, jid) for _ in range(3)]
    why = f"session_summary: no conversation could be summarised; 3 conversations: {MISMATCH}"
    assert got == [("pending", 1, why), ("pending", 2, why), ("failed", 3, why)]
    assert _queued(conn) == ["session_summary"] and _summarised(conn, chat_id) == []


def test_slow_conversations_at_the_start_of_a_chat_dont_keep_the_rest_waiting(conn, monkeypatch):
    """Each try stops after two slow answers, and the next one starts with the conversations not asked about yet."""
    chat_id, llm, _job = _chat(conn, 8, dict.fromkeys(range(4), _slow))
    jid = _worker_job(conn, monkeypatch, llm, chat_id)
    why = ("session_summary: no conversation could be summarised; 2 conversations: " + SLOW + "; "
           "{} conversations not read after 2 slow answers")
    assert _run(conn, jid) == ("pending", 1, why.format(6)) and llm.read == [0, 1]
    assert _run(conn, jid) == ("pending", 2, why.format(6)) and llm.read == [0, 1, 2, 3]
    assert _run(conn, jid)[:2] == ("done", 3) and llm.read[4:] == [4, 5, 6, 7, 0, 1]
    assert _summarised(conn, chat_id) == [4, 5, 6, 7]


def test_conversations_not_read_after_two_slow_answers_get_a_job_of_their_own(conn):
    """The steps that read the summaries wait for that job, so they run once."""
    chat_id, llm, job = _chat(conn, 6, {1: _slow, 2: _slow})
    out = job()
    assert llm.read == [0, 1, 2] and out["summarised"] == 1 and out["not_summarised"] == 5
    assert out["errors"] == [f"2 conversations: {SLOW}", "3 conversations not read after 2 slow answers"]
    queued = conn.execute("SELECT scope FROM jobs WHERE type = 'session_summary'").fetchall()
    assert queued == [({"chat_id": chat_id, "rest": True},)] and _queued(conn) == ["session_summary"]
    conn.execute("DELETE FROM jobs")
    out = job(rest=True)
    assert llm.read[3:] == [3, 4, 5]     # not the two slow ones again: they wait for the chat's next summary job
    assert out["summarised"] == 3 and "errors" not in out and _queued(conn) == LATER


def _summary_jobs(conn) -> list[tuple]:
    """Every summary job so far: (status, tries, conversations summarised)."""
    return conn.execute("""SELECT j.status, j.attempts, (SELECT count(*) FROM findings f
                               JOIN analysis_runs r ON r.id = f.run_id WHERE r.job_id = j.id AND f.kind = 'summary')
                           FROM jobs j WHERE type = 'session_summary' ORDER BY id""").fetchall()


def _drain(conn) -> None:
    """Run every job until none is left, as if each was due at once."""
    for _ in range(50):
        if not conn.execute("UPDATE jobs SET run_after = now() WHERE status = 'pending'").rowcount:
            return
        conn.commit()
        worker.loop("gpu", threading.Event(), once=True)
        worker.loop("cpu", threading.Event(), once=True)
    raise AssertionError("the jobs never end")


def _later(conn) -> list[tuple]:
    """How often each later step was queued."""
    return conn.execute("SELECT type, count(*) FROM jobs WHERE type = ANY(%s) GROUP BY 1 ORDER BY 1",
                        (LATER,)).fetchall()


def test_the_jobs_end_and_the_later_steps_run_once_with_many_slow_conversations(conn, monkeypatch):
    chat_id, llm, _job = _chat(conn, 10, dict.fromkeys((1, 2, 4, 5, 7, 8), _slow))
    _worker_job(conn, monkeypatch, llm, chat_id)
    _drain(conn)
    assert _summary_jobs(conn) == [("done", 1, 1), ("done", 1, 1), ("done", 1, 1), ("done", 1, 1)]
    assert llm.read == list(range(10)) and _summarised(conn, chat_id) == [0, 3, 6, 9]
    assert _later(conn) == [(t, 1) for t in LATER]


def test_the_later_steps_still_run_once_when_the_last_extra_job_never_gets_a_summary(conn, monkeypatch):
    """It tries three times, on conversations not read yet; those it doesn't reach wait for the chat's next summary
    job, which starts with them."""
    chat_id, llm, _job = _chat(conn, 10, dict.fromkeys(range(1, 9), _slow))
    _worker_job(conn, monkeypatch, llm, chat_id)
    _drain(conn)
    assert _summary_jobs(conn) == [("done", 1, 1), ("done", 3, 0)]
    assert llm.read == list(range(9)) and _summarised(conn, chat_id) == [0]
    assert _later(conn) == [(t, 1) for t in LATER]
    jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})     # the next import
    _drain(conn)
    assert llm.read[9:] == [9, 1, 2] and _summarised(conn, chat_id) == [0, 9]
    assert _later(conn) == [(t, 2) for t in LATER]


def _marked(conn, chat_id) -> list[int]:
    """The conversations marked as failed, counted from the oldest."""
    return [n for n, (at,) in enumerate(conn.execute(
        "SELECT summary_failed_at FROM sessions WHERE chat_id = %s ORDER BY started_at", (chat_id,))) if at]


def test_the_mark_goes_when_the_conversation_gets_a_summary_or_its_messages_change(conn):
    from tealeaves.analysis.sessions import build_sessions
    chat_id, llm, job = _chat(conn, 4, {1: _bad, 2: _slow})
    job()
    assert _marked(conn, chat_id) == [1, 2]
    llm.fails = {2: _slow}
    job()
    assert _marked(conn, chat_id) == [2]
    build_sessions(conn, chat_id, 6)
    assert _marked(conn, chat_id) == [2]     # nothing changed in it
    conn.execute("""UPDATE messages SET edited_at = now() WHERE id = (
                        SELECT first_message_id FROM sessions WHERE summary_failed_at IS NOT NULL)""")
    build_sessions(conn, chat_id, 6)
    assert _marked(conn, chat_id) == []


def test_the_model_server_going_down_part_way_costs_no_try_and_loses_nothing(conn, monkeypatch):
    chat_id, llm, _job = _chat(conn, 3, {1: _down})
    jid = _worker_job(conn, monkeypatch, llm, chat_id)
    assert _run(conn, jid)[:2] == ("pending", 0) and llm.read == [0, 1]
    assert _summarised(conn, chat_id) == [0] and _queued(conn) == ["session_summary"]
    assert _marked(conn, chat_id) == []
    # Back up, and what is left always fails: the first one's summary still reaches the later steps.
    llm.fails = {1: _bad, 2: _bad}
    health.mark_ok(conn)
    assert _run(conn, jid)[:2] == ("done", 1) and _queued(conn) == sorted([*LATER, "session_summary"])


@pytest.mark.parametrize("error", [
    llm_mod.ModelServerDown("down"), outbound.HeldForApproval("held"), outbound.GateShut("shut"),
    outbound.OverBudget(10, 5, 12)], ids=lambda e: type(e).__name__)
def test_what_isnt_the_models_own_error_stops_the_job_and_marks_nothing(conn, error):
    def stop():
        return error

    chat_id, llm, job = _chat(conn, 3, {1: stop})
    with pytest.raises(type(error)):
        job()
    assert llm.read == [0, 1] and _summarised(conn, chat_id) == [0]
    assert _marked(conn, chat_id) == [] and _queued(conn) == []
