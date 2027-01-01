"""A summary job gives way between two conversations to a waiting question and to indexing that is due (#429), and carries
on after it. The worker's own loop runs, with a stand-in model that says in which order it was asked. Invented chats
only. Needs DATABASE_URL (see conftest.py); skipped without it."""
import os
import re
import time
from collections import Counter

import pytest

from test_cov_llm_jobs import FakeLLM, _seed
from test_cov_worker import _Http, _run_once, _set

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def model(conn, monkeypatch):
    """What the worker's model was asked, in order, and what happens while it writes a summary: model.during(n), with the
    number of summaries asked for so far."""
    from tealeaves import embedding, runs, worker
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "network_place", lambda c, alias, *_a: "lan")

    class Model(FakeLLM):
        http, answered = _Http(), {"local-reader", "local-embed"}
        asked, prompts, during = [], [], staticmethod(lambda n: None)

        def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
            Model.asked.append(job_type)
            if job_type == "session_summary":
                Model.prompts.append(messages[1]["content"])
                Model.during(len(Model.prompts))
            if job_type == "ask":
                body = messages[1]["content"]
                return {"answer": "At the market.", "refs": re.findall(r"^(S\d+) ", body, re.M)}
            return super().complete_json(job_type, messages, schema, route, gate)

        def embed(self, texts):
            Model.asked.append(f"embed {len(texts)}")
            return super().embed(texts)

    build = lambda c, conn=None: Model()  # noqa: E731
    monkeypatch.setattr(worker, "LLM", build)
    monkeypatch.setattr(embedding, "LLM", build)
    monkeypatch.setattr(runs, "model_server_models", lambda c: None)
    monkeypatch.setattr(runs, "read_routes", lambda c: [])
    return Model


def _elsewhere(fn):
    """What the web app does meanwhile, in a transaction of its own."""
    from tealeaves import db
    with db.tx() as other:
        return fn(other)


def _summary_job(conn, sessions=4):
    from tealeaves import jobs
    chat_id, pid = _seed(conn, sessions=sessions)
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=40)
    conn.commit()
    return job, chat_id, pid


def _state(conn, job):
    return conn.execute("SELECT status, attempts, progress FROM jobs WHERE id = %s", (job,)).fetchone()


def _first(asked, n):
    return [a for a in asked if a == "ask" or a == "session_summary" or a.startswith("embed")][:n]


def test_a_question_is_answered_between_two_conversations_of_a_job_and_finds_its_new_summaries(conn, model):
    from tealeaves import ask
    job, chat_id, _pid = _summary_job(conn)
    model.during = staticmethod(lambda n: n == 2 and _elsewhere(lambda c: ask.ask(c, "where did we have lunch?")))
    _run_once(conn, "gpu")
    assert _first(model.asked, 7) == ["session_summary"] * 2 + ["embed 1", "embed 2", "ask"] + ["session_summary"] * 2
    q = ask.get(conn, 1)
    first_two = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at LIMIT 2", (chat_id,))]
    assert q["state"] == "answered" and sorted(q["cited"]) == sorted(first_two) and q["fit"]["not_indexed"] == 0
    # the job is one job, used one try, and wrote each summary once
    assert _state(conn, job) == ("done", 1, None) and len(set(model.prompts)) == len(model.prompts) == 4
    assert conn.execute("SELECT count(*), count(superseded_by) FROM findings WHERE kind = 'summary'").fetchone() == (4, 0)
    held, done = conn.execute("SELECT status, result FROM analysis_runs WHERE job_id = %s ORDER BY id", (job,)).fetchall()
    assert held == ("held", {"reason": "gave way to a question, and carries on after it"})
    assert done[0] == "done" and (done[1]["summarised"], done[1]["pending_before"], done[1]["read"]["conversations"]) == (4, 4, 4)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'topics'").fetchone()[0] == 1   # what follows runs once


def test_a_job_that_gives_way_again_and_again_ends_and_asks_nothing_twice(conn, model):
    """Also for the conversations that the model can't summarise, which the job would otherwise come back to each time."""
    from tealeaves import ask
    from tealeaves.llm import LLMError, ModelTooSlow
    job, _chat, _pid = _summary_job(conn, sessions=6)

    def during(n):
        _elsewhere(lambda c: ask.ask(c, f"question {n}"))
        if n in (2, 4):
            raise ModelTooSlow("slow") if n == 2 else LLMError("no JSON")
    model.during = staticmethod(during)
    _run_once(conn, "gpu")
    assert _first([a for a in model.asked if not a.startswith("embed")], 12) == ["session_summary", "ask"] * 6
    assert max(Counter(model.prompts).values()) == 1 and len(model.prompts) == 6
    assert _state(conn, job) == ("done", 1, None)
    result = conn.execute("SELECT result FROM analysis_runs WHERE job_id = %s ORDER BY id DESC LIMIT 1", (job,)).fetchone()[0]
    assert (result["summarised"], result["not_summarised"], result["pending_before"]) == (4, 2, 6)
    assert sorted(result["errors"]) == ["1 conversation: the model gave no usable answer", "1 conversation: the model was too slow"]
    assert all(q["state"] == "answered" for q in ask.recent(conn))


def test_two_slow_answers_end_the_try_also_when_it_gave_way_in_between(conn, model):
    from tealeaves import ask
    from tealeaves.llm import ModelTooSlow
    _summary_job(conn, sessions=4)

    def during(n):
        _elsewhere(lambda c: ask.ask(c, f"question {n}"))
        if n in (2, 3):
            raise ModelTooSlow("slow")
    model.during = staticmethod(during)
    _run_once(conn, "gpu")
    scopes = [s for s, in conn.execute("SELECT scope FROM jobs WHERE type = 'session_summary' ORDER BY id")]
    assert len(scopes) == 2 and scopes[1]["rest"] and len(set(model.prompts)) == 4


def test_a_job_whose_conversations_all_failed_fails_though_it_gave_way(conn, model):
    from tealeaves import ask
    from tealeaves.llm import LLMError
    job, _chat, _pid = _summary_job(conn, sessions=2)

    def during(n):
        if n == 1:
            _elsewhere(lambda c: ask.ask(c, "anything?"))
        raise LLMError("no JSON")
    model.during = staticmethod(during)
    _run_once(conn, "gpu")
    assert _state(conn, job) == ("pending", 1, None)   # a try, and the next one starts with both again
    assert "1 conversation: the model gave no usable answer; 1 conversation: no JSON" in conn.execute("SELECT last_error FROM jobs WHERE id = %s", (job,)).fetchone()[0]
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'topics'").fetchone()[0] == 0


@pytest.mark.parametrize("priority", [40, 96])   # 96: summaries made again after a switch, behind the indexing's usual 95
def test_new_summaries_are_indexed_every_few_minutes_and_not_after_each(conn, model, priority):
    from tealeaves import jobs
    job, _chat, _pid = _summary_job(conn, sessions=6)
    conn.execute("UPDATE jobs SET priority = %s", (priority,))
    later = jobs.enqueue(conn, "session_summary", {"chat_id": 999}, priority=priority)

    def during(n):
        if n in (3, 5):   # the indexing queued with the first summary since the last one has waited for five minutes
            _elsewhere(lambda c: c.execute("UPDATE jobs SET created_at = created_at - interval '5 minutes' "
                                           "WHERE type = 'embed_sessions' AND status = 'pending'"))
    model.during = staticmethod(during)
    _run_once(conn, "gpu")
    assert _first(model.asked, 9) == ["session_summary"] * 3 + ["embed 3"] + ["session_summary"] * 2 + ["embed 2"] + [
        "session_summary", "embed 1"]
    assert _state(conn, job)[:2] == ("done", 1) and _state(conn, later)[0] == "done"
    assert conn.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 6
    reasons = [r for r, in conn.execute("SELECT result->>'reason' FROM analysis_runs WHERE status = 'held'")]
    assert reasons == ["gave way to the search index, and carries on after it"] * 2


def test_indexing_that_waited_goes_before_the_next_chat(conn, model):
    from tealeaves import jobs
    index = jobs.enqueue(conn, "embed_sessions", {}, priority=95)
    conn.execute("UPDATE jobs SET created_at = now() - interval '6 minutes'")
    asked = jobs.enqueue(conn, "ask", {"question_id": 0}, priority=25)
    jobs.enqueue(conn, "session_summary", {"chat_id": 999}, priority=40)
    jobs.index_soon(conn)
    assert [jobs.claim(conn, "gpu")[0] for _ in range(2)] == [asked, index]


def test_a_long_index_that_waited_lets_the_summaries_go_on_after_each_part(conn, model, monkeypatch):
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    from test_cov_llm_jobs import _ctx, _summarise
    chat_id, _pid = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    conn.execute("DELETE FROM jobs")
    monkeypatch.setattr(llm_jobs, "INDEX_AT_ONCE", 2)
    ctx = _ctx(conn)
    ctx.job_id = jobs.enqueue(conn, "embed_sessions", {}, priority=jobs.INDEX_PRIORITY)
    conn.execute("UPDATE jobs SET status = 'running'")
    assert llm_jobs.job_embed_sessions(ctx, {}) == {"embedded": 2}
    assert conn.execute("SELECT priority FROM jobs WHERE status = 'pending'").fetchall() == [(95,)]


@pytest.mark.parametrize("why", ["hours", "search model", "held", "names", "later", "after it", "address", "gateway"])
def test_nothing_stops_for_a_question_that_couldnt_run_now(conn, model, monkeypatch, why):
    """Otherwise the job would stop after each conversation, or wait itself, and no question would be answered sooner."""
    from tealeaves import ask, health, jobs
    from tealeaves.llm import ModelServerDown
    from tealeaves.privacy import gate
    job, _chat, _pid = _summary_job(conn)

    def away(c, alias, *_a):
        if why == "gateway":
            raise ModelServerDown("away", gateway=True)
        return "unknown"

    def meanwhile(c):
        ask.ask(c, "anything?")
        if why == "hours":
            now = c.execute("SELECT to_char(now() AT TIME ZONE 'UTC' + interval '2 hours', 'HH24:MI'), "
                            "to_char(now() AT TIME ZONE 'UTC' + interval '3 hours', 'HH24:MI')").fetchone()
            _set(c, analysis__llm_hours="-".join(now), app__timezone="UTC")
        elif why == "search model":
            health.mark_missing(c, "local-embed", "embedder")
        elif why == "held":
            jobs.hold_gpu(c, "x", "a training", 1)
        elif why == "names":
            monkeypatch.setattr(gate, "unchecked", lambda conn: True)
        elif why in ("address", "gateway"):
            monkeypatch.setattr(gate, "network_place", away)
        elif why == "later":
            c.execute("UPDATE jobs SET run_after = now() + interval '1 hour' WHERE type = 'ask'")
        else:
            c.execute("UPDATE jobs SET priority = 41 WHERE type = 'ask'")
    model.during = staticmethod(lambda n: n == 1 and _elsewhere(meanwhile))
    monkeypatch.setattr(gate, "clear_unchecked", lambda conn, c: None)
    _run_once(conn, "gpu")
    assert _first(model.asked, 4) == ["session_summary"] * 4 and _state(conn, job)[:2] == ("done", 1)
    assert conn.execute("SELECT count(*) FROM analysis_runs WHERE status = 'held' AND kind = 'session_summary'").fetchone()[0] == 0


def test_an_extra_slot_stops_for_a_question_and_not_for_indexing(conn, model):
    from tealeaves import ask, jobs, worker
    job, _chat, _pid = _summary_job(conn)
    jobs.enqueue(conn, "embed_sessions", {}, priority=1)
    conn.execute("UPDATE jobs SET created_at = now() - interval '6 minutes'")
    conn.commit()
    jobs.claim(conn, "gpu", ("embed_sessions",))
    assert worker._goes_first(conn, job, models_only=False) == "embed_sessions"
    assert worker._goes_first(conn, job, models_only=True) is None
    ask.ask(conn, "anything?")
    assert worker._goes_first(conn, job, models_only=True) == "ask"


def test_the_same_work_asked_for_again_meanwhile_goes_on_with_what_was_done(conn, model):
    from tealeaves import ask, jobs
    job, chat_id, _pid = _summary_job(conn)

    def meanwhile(c):
        ask.ask(c, "anything?")
        jobs.enqueue(c, "session_summary", {"chat_id": chat_id}, priority=40)
    model.during = staticmethod(lambda n: n == 2 and _elsewhere(meanwhile))
    _run_once(conn, "gpu")
    assert conn.execute("SELECT id = %s, status FROM jobs WHERE type = 'session_summary' ORDER BY id",
                        (job,)).fetchall() == [(True, "done"), (False, "done")]
    assert len(set(model.prompts)) == len(model.prompts) == 4
    result = conn.execute("SELECT result FROM analysis_runs WHERE kind = 'session_summary' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert result["summarised"] == 4


def test_a_summary_that_cant_be_indexed_doesnt_stop_a_question(conn, model, monkeypatch):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError, ModelServerDown
    from test_cov_llm_jobs import _ctx, _summarise
    chat_id, _pid = _seed(conn, sessions=1)
    _summarise(conn, chat_id)
    qid = ask.ask(conn, "anything?")

    def fails(e):
        def index(ctx, batch):
            raise e
        monkeypatch.setattr(llm_jobs, "_index", index)
    fails(LLMError("too long", status=400))
    assert llm_jobs.job_ask(_ctx(conn), {"question_id": qid})["read"] == 0
    assert ask.get(conn, qid)["fit"]["not_indexed"] == 1
    fails(ModelServerDown("away"))
    with pytest.raises(ModelServerDown):
        llm_jobs.job_ask(_ctx(conn), {"question_id": qid})


def test_an_answer_for_which_nothing_was_read_names_no_model(conn, model):
    from tealeaves import ask
    from test_ask import _client
    _seed(conn, sessions=1)   # not summarised
    qid = ask.ask(conn, "anything?")
    _run_once(conn, "gpu")
    page = _client().get(f"/ask/{qid}").text
    assert ask.get(conn, qid)["state"] == "answered" and "ask" not in model.asked
    assert "Answered" not in page and "local-reader" not in page and "your model wasn't asked" in page


def _gave_way(conn, model, fails=(), sessions=5):
    """A summary job stopped by hand after its second conversation, as pending with what it keeps."""
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    from test_cov_llm_jobs import _ctx
    from tealeaves.llm import LLMError
    job, chat_id, _pid = _summary_job(conn, sessions=sessions)
    jobs.claim(conn, "gpu")

    def during(n):
        if n in fails:
            raise LLMError("LiteLLM 400: can't read 'Ana said'", status=400)
    model.during = staticmethod(during)
    ctx = _ctx(conn, llm=model())
    ctx.job_id, ctx.goes_first = job, lambda: "ask" if len(model.prompts) == 2 else None
    with pytest.raises(jobs.GaveWay) as e:
        llm_jobs.job_session_summary(ctx, {"chat_id": chat_id})
    jobs.give_way(conn, job, e.value)
    jobs.let_go(conn, job)
    return job, chat_id


def _last_result(conn, job):
    return conn.execute("SELECT result FROM analysis_runs WHERE job_id = %s ORDER BY id DESC LIMIT 1", (job,)).fetchone()[0]


def test_what_a_job_keeps_has_no_text_of_the_gateway_in_it(conn, model):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError, PromptTooLong
    from tealeaves.privacy.anonymiser import PresidioFailed
    job, _chat = _gave_way(conn, model, fails=(1,))
    progress = _state(conn, job)[2]
    assert list(progress["failed"].values()) == ["the model gateway answered 400"] and "Ana" not in str(progress)
    unchecked = LLMError("Ana")
    unchecked.__cause__ = PresidioFailed("Ana")
    assert llm_jobs._kind(unchecked) == "it couldn't be checked for names, so it wasn't sent"
    assert llm_jobs._kind(PromptTooLong("x")) == "too long for the model"


def test_a_chat_asked_for_again_tries_the_failed_conversation_again(conn, model):
    from tealeaves import jobs
    job, chat_id = _gave_way(conn, model, fails=(1,))
    assert jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}) == job
    assert "failed" not in _state(conn, job)[2]
    _run_once(conn, "gpu")
    assert len(model.prompts) == 6 and "not_summarised" not in _last_result(conn, job)
    assert _last_result(conn, job)["summarised"] == 5


def test_a_conversation_that_changed_and_is_summarised_later_doesnt_count_as_failed(conn, model):
    job, _chat = _gave_way(conn, model, fails=(1,))
    conn.execute("UPDATE sessions SET summary_failed_at = NULL")   # as after new messages in it
    _run_once(conn, "gpu")
    result = _last_result(conn, job)
    assert result["summarised"] == 5 and "not_summarised" not in result


def test_the_counts_survive_a_worker_that_is_killed(conn, model):
    from tealeaves import jobs
    job, _chat = _gave_way(conn, model)

    class Killed(BaseException):
        pass

    def during(n):
        if n == 4:
            raise Killed
    model.during = staticmethod(during)
    with pytest.raises(Killed):
        _run_once(conn, "gpu")
    until = time.monotonic() + 10
    while conn.execute(jobs.HELD, (jobs.JOB_LOCK,)).fetchone() and time.monotonic() < until:
        time.sleep(0.01)   # the database lets go of the lock a moment after the connection closed
    assert jobs.recover_stale(conn, None) == 1
    model.during = staticmethod(lambda n: None)
    _run_once(conn, "gpu")
    result = _last_result(conn, job)
    assert (result["summarised"], result["read"]["conversations"], result["pending_before"]) == (5, 5, 5)


def test_vectors_are_written_in_the_order_of_the_conversations(conn, model):
    """A question takes the newest first and the indexing the oldest: side by side they would wait for each other."""
    from tealeaves.analysis import llm_jobs
    from test_cov_llm_jobs import _ctx, _summarise
    chat_id, _pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    llm_jobs._index_newest(_ctx(conn), llm_jobs.embedding.resolve(conn, _ctx(conn).llm))
    wrote = [r for r, in conn.execute("SELECT ref_id FROM embeddings ORDER BY ctid")]
    assert len(wrote) == 4 and wrote == sorted(wrote)


def test_the_runs_page_says_why_a_run_was_held(conn, model):
    from tealeaves import ask
    from test_ask import _client
    _summary_job(conn, sessions=2)
    model.during = staticmethod(lambda n: n == 1 and _elsewhere(lambda c: ask.ask(c, "anything?")))
    _run_once(conn, "gpu")
    assert re.search(r"Held in \d+ s: gave way to a question, and carries on after it", _client().get("/runs").text)
