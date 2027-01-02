"""The outside model route waits for the privacy gate (#235): while a check fails nothing is sent or held for
approval, the job waits with the gate's reasons, and it carries on by itself once every check passes. The chats are
made up and the model is a stand-in. Needs DATABASE_URL (see conftest.py)."""
import os

import pytest

pytest.importorskip("psycopg")

from conftest import checks_that_run  # noqa: E402
from test_cov_outbound import MESSAGES, SCHEMA, Model, _clean, _job, _log_rows  # noqa: E402
from test_cov_outbound import _cfg as _outbound_cfg  # noqa: E402
from test_cov_worker import _job as _state  # noqa: E402
from test_cov_worker import _run_once, _set, fake_llm  # noqa: E402, F401 - fake_llm: a stand-in model, as a fixture

from tealeaves import config as cfg  # noqa: E402
from tealeaves import jobs  # noqa: E402
from tealeaves.privacy import gate, outbound  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
WHY = "waits until the privacy checks pass: the extra check is off"


@pytest.fixture()
def lever(monkeypatch):
    """The gate, shut by the extra check until lever["open"] is set."""
    state = {"open": False}
    checks_that_run(monkeypatch)
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": state["open"], "checks": [
        {"key": "extra_check", "ok": state["open"], "state": "ok" if state["open"] else "off"}]})
    return state


@pytest.fixture()
def outside(conn, tmp_path, monkeypatch):
    """One conversation whose summary goes to the outside model without asking; returns its queued job."""
    from cryptography.fernet import Fernet
    from test_cov_llm_jobs import _seed
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, _pid = _seed(conn, sessions=1)
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True,
         analysis__outside__require_preview="never", anonymiser__presidio=False)
    return jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})


def _sent(fake) -> int:
    return sum(call["route"] == "outside" for llm in fake for call in llm.calls)


def test_nothing_is_sent_or_held_for_approval_while_a_check_fails(conn, lever):
    model, job = Model(), _job(conn)
    for mode in ("never", "always", "per_job_type"):
        with pytest.raises(outbound.GateShut, match=WHY):
            outbound.send_to_outside(conn, _outbound_cfg(mode), model, job, "topics", _clean(), MESSAGES, SCHEMA, [])
    assert model.calls == [] and _log_rows(conn) == []
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    lever["open"] = True
    outbound.send_to_outside(conn, _outbound_cfg("never"), model, job, "topics", _clean(), MESSAGES, SCHEMA, [])
    assert len(model.calls) == 1 and len(_log_rows(conn)) == 1


def test_a_payload_you_approved_still_waits_for_the_checks(conn, lever):
    model, job, clean = Model(), _job(conn), _clean()
    lever["open"] = True
    with pytest.raises(outbound.HeldForApproval):
        outbound.send_to_outside(conn, _outbound_cfg("always"), model, job, "topics", clean, MESSAGES, SCHEMA, [])
    conn.execute("UPDATE outbound_pending SET status = 'approved'")
    lever["open"] = False
    with pytest.raises(outbound.GateShut):
        outbound.send_to_outside(conn, _outbound_cfg("always"), model, job, "topics", clean, MESSAGES, SCHEMA, [])
    lever["open"] = True
    outbound.send_to_outside(conn, _outbound_cfg("always"), model, job, "topics", clean, MESSAGES, SCHEMA, [])
    assert len(model.calls) == 1


def test_the_worker_sets_the_job_aside_and_queues_it_again_once_every_check_passes(conn, fake_llm, outside, lever):
    _run_once(conn, "gpu")
    status, attempts, err = _state(conn, outside)
    assert (status, attempts) == ("waiting_gate", 0) and WHY in err  # waiting isn't a failed try
    assert conn.execute("SELECT status, result->>'reason' FROM analysis_runs").fetchone() == ("held", WHY)
    assert _sent(fake_llm) == 0 and conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0
    _run_once(conn, "cpu")
    assert _state(conn, outside)[0] == "waiting_gate"  # still shut
    # the same work asked for again joins the waiting job
    scope = conn.execute("SELECT scope FROM jobs WHERE id = %s", (outside,)).fetchone()[0]
    assert jobs.enqueue(conn, "session_summary", scope) == outside
    conn.commit()
    lever["open"] = True
    _run_once(conn, "cpu")
    assert _state(conn, outside)[0] == "pending"
    _run_once(conn, "gpu")
    assert _state(conn, outside)[0] == "done" and _sent(fake_llm) == 1


def test_no_name_is_replaced_for_a_request_that_cannot_go(conn, fake_llm, outside, lever, monkeypatch):
    from tealeaves.privacy.anonymiser import Anonymiser
    monkeypatch.setattr(Anonymiser, "pseudonymise", lambda *a, **k: pytest.fail("made a payload with the gate shut"))
    _run_once(conn, "gpu")
    assert _state(conn, outside)[0] == "waiting_gate"


def test_a_job_moved_back_to_your_own_model_stops_waiting(conn, fake_llm, outside, lever):
    _run_once(conn, "gpu")
    _set(conn, analysis__routes__session_summary="local")
    assert outbound.release_gate_waits(conn, cfg.Config.load(conn)) == 1
    conn.commit()
    _run_once(conn, "gpu")
    assert _state(conn, outside)[0] == "done" and _sent(fake_llm) == 0
    assert outbound.release_gate_waits(conn, cfg.Config.load(conn)) == 0  # nothing waits


def test_requests_and_mcp_say_what_waits_and_why(conn, fake_llm, outside, lever):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.mcp_server.server import import_status
    _run_once(conn, "gpu")

    def page(path="/requests"):
        return " ".join(TestClient(app).get(path).text.split())

    said = ("Conversation summary waits, and nothing of it is sent, because the extra check is off. This carries on by "
            "itself once every check passes.")
    assert said in page() and 'data-key="gate-wait"' in page()
    assert import_status()["jobs"]["waiting_for_privacy_checks"] == {"session_summary": 1}
    _job(conn, "topics", status="waiting_gate")
    _job(conn, "topics", status="waiting_gate")
    conn.commit()
    assert "Topics (2 requests) and Conversation summary wait, and nothing of them is sent" in page()
    lever["open"] = True
    assert 'data-key="gate-wait"' not in page() and "They all pass." in page("/requests/checks")


def test_requests_says_an_approval_waits_for_the_checks_too(conn, lever):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements)
                    VALUES ('topics', 'outside', '{"hash": "h", "body": {"summaries": ["x"]}}', '[]')""")
    conn.commit()
    page = " ".join(TestClient(app).get("/requests").text.split())
    assert "Nothing goes until you approve it, and then as soon as the privacy checks let it." in page


def test_forgetting_the_person_drops_the_waiting_job(conn, fake_llm, outside, lever):
    from tealeaves.privacy import forget
    _run_once(conn, "gpu")
    forget.forget(conn, conn.execute("SELECT counterpart_person_id FROM chats").fetchone()[0])
    assert _state(conn, outside) is None


@pytest.mark.parametrize("change", [{"analysis__routes__session_summary": "local"}, {"analysis__outside__enabled": False}])
@pytest.mark.parametrize("when", ["before it is logged", "as it is sent"])
def test_a_job_set_back_while_its_request_is_made_sends_nothing(conn, fake_llm, outside, lever, monkeypatch, change, when):
    """It began with the settings from before, and is made again with those of now."""
    lever["open"] = True
    done = []

    def changed():
        if not done:
            done.append(True)
            _set(conn, **change)
    if when == "as it is sent":
        real = outbound._log
        monkeypatch.setattr(outbound, "_log", lambda *a, **kw: (real(*a, **kw), changed())[0])
    else:
        check = outbound.check_gate
        monkeypatch.setattr(outbound, "check_gate", lambda *a: (check(*a), changed())[0])
    _run_once(conn, "gpu")
    assert done and _sent(fake_llm) == 0
    assert len(_log_rows(conn)) == (when == "as it is sent")
    conn.commit()
    outbound.release_gate_waits(conn, cfg.Config.load(conn))
    conn.execute("UPDATE jobs SET run_after = now()")
    conn.commit()
    _run_once(conn, "gpu")
    assert _sent(fake_llm) == 0 and _state(conn, outside)[0] == "done" and any(call["route"] == "local" for llm in fake_llm for call in llm.calls)


@pytest.mark.parametrize("mode", ["per_job_type", "never"])
def test_another_text_of_a_job_you_declined_asks_again(conn, lever, mode):
    """Also when you approved its kind since, or no longer want to be asked. Its kind approved on a request of this job ends that."""
    from tealeaves.api.pages import requests
    lever["open"] = True
    model, job = Model(), _job(conn)

    def send(text, how=mode, job=job):
        return outbound.send_to_outside(conn, _outbound_cfg(how), model, job, "topics", _clean({"messages": [text]}), MESSAGES, SCHEMA, [])
    with pytest.raises(outbound.HeldForApproval):
        send("one", "always")
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    outbound.approve_type(conn, "topics", 1)
    with pytest.raises(outbound.Declined):
        send("one")
    with pytest.raises(outbound.HeldForApproval):
        send("two")
    assert model.calls == []
    conn.execute("UPDATE outbound_pending SET status = 'approved' WHERE status = 'pending'")
    send("two")
    send("one", job=_job(conn))  # another job isn't concerned
    assert len(model.calls) == 2
    with pytest.raises(outbound.HeldForApproval):
        send("three")
    conn.commit()
    requests._decide(conn.execute("SELECT id FROM outbound_pending WHERE status = 'pending'").fetchone()[0], "approve_type")
    for text in ("three", "four", "five"):
        send(text)
    with pytest.raises(outbound.Declined):
        send("one")
    assert len(model.calls) == 5
