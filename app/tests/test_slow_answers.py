"""A model that is always too slow for a job (#334): each wait counts as one of the job's three tries, so it fails and
the jobs behind it go on. A model server that is really down still holds the job without counting the try."""
import os
import threading

import httpx
import pytest
from test_cov_llm_jobs import _seed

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
def test_no_answer_in_time_from_a_server_that_is_up_is_a_slow_model_asked_once(server, call):
    with pytest.raises(llm_mod.ModelTooSlow, match=r"longer than 42 seconds to answer \(Model timeout in Settings\)") as e:
        call(_llm(timeout_seconds=42))
    assert e.value.server_up and len(server.asked) == 1


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_no_answer_in_time_from_a_server_that_is_down_is_a_down_server(server, call):
    server.up = False
    with pytest.raises(llm_mod.ModelServerDown, match="isn't answering: ReadTimeout"):
        call(_llm())


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("no route"), httpx.ConnectError("refused"),
                                   httpx.RemoteProtocolError("closed")], ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_a_connection_that_fails_is_a_down_server_even_if_the_model_server_is_up(server, call, error):
    def refuse(request):
        raise error
    server.answer = refuse
    with pytest.raises(llm_mod.ModelServerDown, match=type(error).__name__):
        call(_llm())


@pytest.mark.parametrize("status, text", [(408, "litellm.Timeout: Connection timed out"), (504, "gateway timeout"),
                                          (500, "litellm.Timeout: APITimeoutError")])
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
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
    why = "the model took longer than 600 seconds to answer (Model timeout in Settings)"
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
