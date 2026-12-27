"""A model that is always too slow for a job (#334): each wait counts as one of the job's three tries, so it fails and
the jobs behind it go on. A model server that is really down still holds the job without counting the try."""
import os
import threading

import httpx
import pytest
from test_cov_llm_jobs import TopicsLLM, _cfg, _ctx, _seed, _summarise

from tealeaves import config as cfg
from tealeaves import health, jobs, worker
from tealeaves import llm as llm_mod

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
UP = {"kind": "ollama", "models": {}}


@pytest.fixture()
def server(monkeypatch):
    """The model server and the gateway in front of it: up says whether it lists its models, answer(request) what the
    gateway does, asked every model call, and waited how long the gateway takes over each."""
    class Server:
        up, waited, asked = True, 0.0, []

        def answer(self, request):
            raise httpx.ReadTimeout("slow", request=request)

    s = Server()
    s.asked = []
    now = [0.0]
    real = httpx.Client

    def handler(request):
        s.asked.append(request.url.path)
        now[0] += s.waited
        return s.answer(request)

    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("tealeaves.runs.model_server_models", lambda c: UP if s.up else None)
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _s: None)
    return s


def _llm(**llm) -> llm_mod.LLM:
    return llm_mod.LLM(cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": llm})))


CALLS = {"chat": lambda m: m.chat("local-reader", []), "embed": lambda m: m.embed(["a"])}


# ---------------------------------------------------------------- the model client

@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.usefixtures("models_here")
def test_no_answer_in_time_from_a_server_that_is_up_is_a_slow_model_asked_once(server, call):
    with pytest.raises(llm_mod.ModelTooSlow, match=r"longer than 42 seconds to answer \(Model timeout in Settings\)") as e:
        call(_llm(timeout_seconds=42))
    assert e.value.server_up and len(server.asked) == 1


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.usefixtures("models_here")
def test_no_answer_in_time_from_a_server_that_is_down_is_a_down_server(server, call):
    server.up = False
    with pytest.raises(llm_mod.ModelServerDown, match="isn't answering: ReadTimeout"):
        call(_llm())


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("no route"), httpx.ConnectError("refused"),
                                   httpx.RemoteProtocolError("closed")], ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.usefixtures("models_here")
def test_a_connection_that_fails_is_a_down_server_even_if_the_model_server_is_up(server, call, error):
    def refuse(request):
        raise error
    server.answer = refuse
    with pytest.raises(llm_mod.ModelServerDown, match=type(error).__name__):
        call(_llm())


@pytest.mark.parametrize("status, text", [(408, "litellm.Timeout: Connection timed out"), (504, "gateway timeout"),
                                          (500, "litellm.Timeout: APITimeoutError")])
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.usefixtures("models_here")
def test_a_gateway_that_stops_waiting_first_means_the_same(server, call, status, text):
    server.answer, server.waited = lambda r: httpx.Response(status, text=text), 600.0
    with pytest.raises(llm_mod.ModelTooSlow, match=r"stopped waiting for the model after 600 seconds \(request_timeout"):
        call(_llm(timeout_seconds=7200))
    assert len(server.asked) == 1
    server.up = False
    with pytest.raises(llm_mod.LLMError) as e:
        call(_llm())
    assert isinstance(e.value, llm_mod.ModelServerDown) is (status != 408)  # as before: 408 is an error of its own


def test_a_gateway_that_reports_a_timeout_at_once_is_tried_again_and_waits(server):
    server.answer = lambda r: httpx.Response(504, text="no upstream")  # nobody waited for a model here
    with pytest.raises(llm_mod.ModelServerDown, match="504"):
        _llm().chat("local-reader", [])
    assert len(server.asked) == 3


@pytest.mark.parametrize("kind", ["none", "a typo"])
def test_with_no_model_server_to_ask_a_slow_answer_still_counts(server, kind):
    with pytest.raises(llm_mod.ModelTooSlow) as e:
        _llm(model_server={"kind": kind, "url": None}).chat("local-reader", [])
    assert not e.value.server_up


def test_a_slow_outside_model_says_nothing_about_the_local_server(server):
    server.up = False
    with pytest.raises(llm_mod.ModelTooSlow) as e:
        _llm().chat("outside-reader", [])
    assert not e.value.server_up


# ---------------------------------------------------------------- the queue

def _run(conn, jid: int) -> tuple:
    """Run the job when it is due again: (status, tries, why it last stopped)."""
    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (jid,))
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    conn.commit()
    return conn.execute("SELECT status, attempts, split_part(last_error, E'\\n', 1) FROM jobs WHERE id = %s",
                        (jid,)).fetchone()


@needs_db
def test_a_conversation_that_is_always_too_slow_fails_after_three_tries_and_the_next_job_goes_on(conn, server):
    chat_id, pid = _seed(conn, sessions=1)
    slow = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=10)
    behind = jobs.enqueue(conn, "topics", {"person_id": pid}, priority=50)
    why = f"session_summary: no conversation could be summarised; 1 conversation: {SLOW}"
    assert _run(conn, slow) == ("pending", 1, why)
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (behind,)).fetchone()[0] == "done"  # the same pass
    assert not health.waiting(conn) and health.state(conn)["down_since"] is None
    assert _run(conn, slow) == ("pending", 2, why)
    assert _run(conn, slow) == ("failed", 3, why)
    assert len(server.asked) == 3
    assert conn.execute("SELECT count(*) FROM analysis_runs WHERE job_id = %s AND status = 'failed'",
                        (slow,)).fetchone()[0] == 3


@needs_db
def test_a_down_server_still_costs_no_try_and_a_slow_one_ends_the_pause(conn, server):
    chat_id, _ = _seed(conn, sessions=1)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    assert _run(conn, jid)[:2] == ("pending", 1)
    server.up = False
    assert _run(conn, jid)[:2] == ("pending", 1)   # down: the try is given back, the slow one before it still counts
    assert health.state(conn)["down_since"] is not None
    health.check_now(conn)
    server.up = True
    assert _run(conn, jid)[:2] == ("pending", 2)
    assert health.state(conn)["down_since"] is None   # it answered, so Status no longer says summaries are paused
    assert _run(conn, jid)[:2] == ("failed", 3)


# ---------------------------------------------------------------- a job of many calls

SLOW = "the model took longer than 600 seconds to answer (Model timeout in Settings)"


def _slow(*_a) -> llm_mod.ModelTooSlow:
    return llm_mod.ModelTooSlow(SLOW, server_up=True)


class SlowTopics(TopicsLLM):
    def complete_json(self, *a, **kw):
        try:
            return super().complete_json(*a, **kw)
        except llm_mod.ModelTooSlow:
            self.last_text = None    # as in the real client: a slow call leaves no answer to describe
            raise


def _batches(conn, sessions: int, steps):
    """A person with this many summarised conversations, read by a small model in several topics calls."""
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=sessions)
    _summarise(conn, chat_id)
    llm = SlowTopics(8_000, steps)
    return llm, pid, lambda: llm_jobs.job_topics(_ctx(conn, llm=llm), {"person_id": pid})


def _food(ref: str) -> dict:
    return {"topics": ["food"], "sessions": [{"ref": ref, "topics": [0]}]}


@needs_db
def test_topics_that_are_always_too_slow_make_two_calls_a_try_and_fail_at_the_third(conn, monkeypatch):
    llm, pid, _job = _batches(conn, 400, [_slow() for _ in range(6)])
    monkeypatch.setattr(worker, "LLM", lambda c, conn: llm)
    monkeypatch.setattr(llm, "http", httpx.Client(), raising=False)
    conn.execute("DELETE FROM jobs")
    health.mark_down(conn, "earlier")
    health.check_now(conn)
    jid = jobs.enqueue(conn, "topics", {"person_id": pid})
    for n, status in enumerate(("pending", "pending", "failed"), 1):
        got, tries, why = _run(conn, jid)
        assert (got, tries, len(llm.calls)) == (status, n, 2 * n)
    total = int(why.split("call 1 of ")[1].split(":")[0])
    assert total > 3 and why == (f"topics: no call gave topics; call 1 of {total}: {SLOW}; call 2 of {total}: {SLOW}; "
                                 f"{total - 2} calls not made after 2 slow answers")
    assert health.state(conn)["down_since"] is None


@needs_db
def test_topics_keep_the_other_calls_when_one_is_too_slow(conn):
    llm, _pid, job = _batches(conn, 400, [_food("S1"), _slow()] + [_food("S2")] * 20)
    out = job()
    total = len(llm.calls)
    assert total > 3 and out["fit"] == f"{total} calls"
    assert out["topics"] == 1 and out["failed_calls"] == 1 and out["errors"] == [f"call 2 of {total}: {SLOW}"]


@needs_db
def test_topics_stop_after_a_second_slow_call_and_keep_what_came_before(conn):
    llm, _pid, job = _batches(conn, 400, [_food("S1"), _slow(), _slow()])
    out = job()
    total = int(out["fit"].split()[0])
    assert len(llm.calls) == 3 and out["topics"] == 1 and out["failed_calls"] == total - 1
    assert out["errors"][-1] == f"{total - 3} call{'s' if total != 4 else ''} not made after 2 slow answers"
    assert conn.execute("SELECT input_ref->'fit' FROM findings WHERE kind = 'topic'").fetchone()[0] == {
        "batches": total, "failed": total - 1}


@needs_db
@pytest.mark.parametrize("before, asked", [(0, 2), (1, 1), (2, 0)])
def test_naming_topic_groups_stops_after_the_trys_second_slow_answer(conn, before, asked):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=8)
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY id", (chat_id,))]
    names = [f"{theme} {n}" for theme in "abcd" for n in (1, 2)]     # four groups of two

    class Grouping(TopicsLLM):
        def embed(self, texts):
            return [[1.0 if "abcd"[i] == t[0] else 0.0 for i in range(4)] + [0.0] * 1020 for t in texts]

    llm = Grouping(12_000, [_slow() for _ in range(4)])
    ctx = _ctx(conn, llm=llm, c=_cfg(analysis__topics_max=4))
    ctx.slow += [_slow() for _ in range(before)]     # slow topics calls earlier in the same try
    out, note, _why = llm_jobs._group_topics(ctx, {n: {s} for n, s in zip(names, sids)}, pid)
    assert len(llm.calls) == asked and note["names_failed"] == 4
    assert sorted(out) == ["a 1", "b 1", "c 1", "d 1"]     # each group takes its largest topic's name
