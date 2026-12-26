"""A request held for the outside model budget is released once what it needs fits, not over and over (#283): one
larger than the whole budget stays until the budget is raised, one that fits only next month goes then, and
The Requests page says which is which. The chats are made up and the model is a stand-in. Needs DATABASE_URL (see
conftest.py)."""
import os

import pytest

pytest.importorskip("psycopg")

from test_cov_outbound import _job  # noqa: E402
from test_cov_worker import _run_once, _set, fake_llm  # noqa: E402, F401 - fake_llm: a stand-in model, as a fixture
from test_error_states import _flat  # noqa: E402
from test_outside_gate import _sent, _state, outside  # noqa: E402, F401 - outside: a summary job sent out, as a fixture

from tealeaves import config as cfg  # noqa: E402
from tealeaves import jobs  # noqa: E402
from tealeaves.privacy import outbound  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Nothing goes to the outside model while the privacy gate is shut (#235)."""


def _cfg(budget, route="outside"):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {
        "routes": {"topics": route, "person_labels": route, "session_summary": route},
        "outside": {"monthly_token_budget": budget}}}))


def _held(conn, tokens, job_type="topics", priority=100):
    jid = _job(conn, job_type, status="waiting_budget")
    conn.execute("UPDATE jobs SET budget_tokens = %s, priority = %s WHERE id = %s", (tokens, priority, jid))
    return jid


def _used(conn, tokens):
    conn.execute("INSERT INTO llm_usage (route, model, prompt_tokens, completion_tokens) VALUES ('outside', 'c', %s, 0)",
                 (tokens,))


def _statuses(conn, *ids):
    rows = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    return [rows[i] for i in ids]


def _privacy():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return _flat(TestClient(app).get("/requests").text)


def test_a_request_larger_than_the_whole_budget_stays_until_it_is_raised(conn, fake_llm, outside):
    _set(conn, analysis__outside__monthly_token_budget=1000)
    _run_once(conn, "gpu")
    status, attempts, err = _state(conn, outside)
    need = conn.execute("SELECT budget_tokens FROM jobs WHERE id = %s", (outside,)).fetchone()[0]
    assert (status, attempts) == ("waiting_budget", 0) and need > 1000  # waiting isn't a failed try
    assert err == f"needs about {need:,} tokens, more than the whole monthly outside model budget of 1,000"
    for _ in range(3):  # nothing is spent this month, and still it isn't tried again
        _run_once(conn, "cpu")
        _run_once(conn, "gpu")
    assert _state(conn, outside)[0] == "waiting_budget"
    assert conn.execute("SELECT count(*) FROM analysis_runs WHERE kind = 'session_summary'").fetchone()[0] == 1
    page = _privacy()
    assert (f"A request is larger than the whole outside model budget. Conversation summary needs about {need:,} tokens, "
            "and the budget is 1,000 a month, so a new month doesn't help. Nothing is sent until you raise the budget to "
            "at least that, or set the job to your own model.") in page
    assert "until the budget resets" not in page and "Raise the budget" in page
    _set(conn, analysis__outside__monthly_token_budget=need)
    _run_once(conn, "cpu")
    _run_once(conn, "gpu")
    assert _state(conn, outside)[0] == "done" and _sent(fake_llm) == 1


def test_a_request_that_fits_only_after_the_reset_goes_then(conn):
    _used(conn, 900)
    jid = _held(conn, 300)
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 0  # 100 left: spent less than the budget, but too little
    conn.execute("UPDATE llm_usage SET at = now() - interval '40 days'")  # a new month
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 1
    assert _statuses(conn, jid) == ["pending"]
    assert conn.execute("SELECT budget_tokens FROM jobs").fetchone()[0] is None


def test_only_as_many_go_as_fit_and_a_large_one_does_not_stop_a_small_one(conn):
    large, first, second = _held(conn, 5000, priority=1), _held(conn, 600), _held(conn, 600)
    small = _held(conn, 300)
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 2
    assert _statuses(conn, large, first, second, small) == ["waiting_budget", "pending", "waiting_budget", "pending"]


def test_a_request_whose_need_is_not_known_goes_when_anything_is_left(conn):
    old = _held(conn, None)  # held by a version that didn't keep it
    _used(conn, 1000)
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 0
    assert outbound.release_budget_waits(conn, _cfg(1001)) == 1 and _statuses(conn, old) == ["pending"]


def test_a_job_moved_back_to_your_own_model_or_a_budget_without_a_limit_ends_the_wait(conn):
    a = _held(conn, 5000)
    assert outbound.release_budget_waits(conn, _cfg(1000, route="local")) == 1
    b = _held(conn, 5000)
    assert outbound.release_budget_waits(conn, _cfg(0)) == 1 and _statuses(conn, a, b) == ["pending", "pending"]


def test_new_work_for_a_waiting_job_has_its_need_counted_again(conn):
    jid = jobs.enqueue(conn, "topics", {"person_id": 1})
    jobs.hold(conn, jid, "waiting_budget", "too large", budget_tokens=5000)
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 0
    assert jobs.enqueue(conn, "topics", {"person_id": 1}) == jid  # an import changed what it would send
    assert outbound.release_budget_waits(conn, _cfg(1000)) == 1


def test_the_requests_page_tells_the_two_kinds_of_wait_apart(conn):
    _set(conn, analysis__outside__monthly_token_budget=1000)
    _used(conn, 900)
    _held(conn, 300)
    _held(conn, 4000, "person_labels")
    _held(conn, 7000, "person_labels")
    conn.commit()
    page = _privacy()
    assert "This month's outside model budget has too little left." in page and "Topics waits until the budget resets" in page
    assert "Some requests are larger than the whole outside model budget." in page
    assert "How someone comes across (2 requests) need up to about 7,000 tokens, and the budget is 1,000 a month" in page
    _set(conn, analysis__outside__monthly_token_budget=0)
    assert "outside model budget" not in _privacy()
