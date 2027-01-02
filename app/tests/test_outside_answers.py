"""The outside model's answers stay with their job until it ends (#477): one that stops between two calls gets each call
once. Invented chats, a stand-in model and the worker's own loop. Needs DATABASE_URL (see conftest.py); skipped without
it."""
import json
import os
import re

import pytest

pytest.importorskip("psycopg")

from conftest import checks_that_run  # noqa: E402
from test_cov_llm_jobs import FakeLLM, _seed, _summarise  # noqa: E402
from test_cov_outbound import MESSAGES, SCHEMA, _cfg, _clean  # noqa: E402
from test_cov_worker import _Http, _run_once, _set  # noqa: E402

from tealeaves import jobs  # noqa: E402
from tealeaves.privacy import gate, outbound  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
AXIS = {"cooking": 0, "baking": 0, "moving": 1, "boxes": 1}


@pytest.fixture()
def topics(conn, tmp_path, monkeypatch):
    """Four summaries that name Ana, whose topics take a call each to the outside model and then two to name the groups.
    model.before(n) runs before the nth call that would reach it, and can stop it; model.sent holds those that did."""
    from cryptography.fernet import Fernet

    from tealeaves import embedding, runs, worker
    from tealeaves.analysis import llm_jobs
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    checks_that_run(monkeypatch)
    shut = []
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": not shut, "checks": []})
    chat_id, pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    conn.execute("""UPDATE findings SET payload = jsonb_set(payload, '{summary}', to_jsonb('Ana talked about plan ' || session_id))
                    WHERE kind = 'summary'""")
    conn.execute("DELETE FROM jobs")
    _set(conn, analysis__routes__topics="outside", analysis__outside__enabled=True, analysis__topics_max=2,
         analysis__outside__require_preview="never", anonymiser__presidio=False)

    class Model(FakeLLM):
        http = _Http()
        sent, before, gate_shut = [], staticmethod(lambda n: None), shut

        def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
            if route != "outside":
                return super().complete_json(job_type, messages, schema, route, gate)
            Model.before(len(Model.sent) + 1)
            user = messages[1]["content"]
            Model.sent.append(user)
            if "name" in schema["properties"]:
                return {"name": user.split("\n")[0] + " things"}
            who = re.search(r"\b(?:Person|Name)_\d{3}\b", user).group(0)
            ref = re.search(r"\bS(\d+)\b", user)
            return {"topics": [list(AXIS)[int(ref[1]) - 1], f"trip with {who}"], "sessions": [{"ref": ref[0], "topics": [0]}]}

        def embed(self, texts):
            return [[float(AXIS[t] == 0), float(AXIS[t] == 1)] + [0.0] * 1022 for t in texts]

    monkeypatch.setattr(worker, "LLM", lambda c, conn=None: Model())
    monkeypatch.setattr(embedding, "LLM", lambda c, conn=None: Model())
    monkeypatch.setattr(runs, "model_server_models", lambda c: None)
    monkeypatch.setattr(runs, "read_routes", lambda c: [])
    monkeypatch.setattr(llm_jobs, "topics_per_call", lambda bud, ref: 1)
    Model.pid, Model.chat = pid, chat_id
    Model.job = jobs.enqueue(conn, "topics", {"person_id": pid})
    conn.commit()
    return Model


def _go_on(conn, model):
    """The worker once more, as once what the job waited for is there."""
    from tealeaves import health
    conn.execute("UPDATE jobs SET run_after = now()")
    health.check_now(conn)
    _run_once(conn, "gpu")
    return conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (model.job,)).fetchone()


def _kept(conn):
    return [a for a, in conn.execute("SELECT answer FROM outside_answers ORDER BY created_at")]


def _names(conn):
    return sorted(p["name"] for p, in conn.execute(
        "SELECT payload FROM findings WHERE kind = 'topic' AND superseded_by IS NULL"))


def _each_once(model):
    return len(model.sent) == len(set(model.sent)) == 6


DONE = ["baking things", "boxes things"]


@pytest.mark.parametrize("last", [4, 6])
def test_a_job_that_stops_at_its_last_call_gets_each_call_once(conn, topics, last):
    """The last of the calls that find topics, and of those that name the groups."""
    from tealeaves.llm import ModelServerDown

    def stops(n):
        if n == last:   # an outage while groups are named has the topics stored and grouped later (#472); another stop doesn't
            raise ModelServerDown("the model gateway isn't answering", gateway=True) if last == 4 else RuntimeError("stopped")
    topics.before = staticmethod(stops)
    assert _go_on(conn, topics)[0] == "pending" and len(topics.sent) == last - 1 and len(_kept(conn)) == last - 1
    topics.before = staticmethod(lambda n: None)
    assert _go_on(conn, topics)[0] == "done"
    assert _each_once(topics) and _names(conn) == DONE and _kept(conn) == []
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 7   # with the one that wasn't answered


def test_each_approval_sends_one_call_and_none_again(conn, topics):
    _set(conn, analysis__outside__require_preview="always")
    for n in range(1, 7):
        assert _go_on(conn, topics)[0] == "awaiting_approval" and len(topics.sent) == n - 1
        conn.execute("UPDATE outbound_pending SET status = 'approved'")
        conn.execute("UPDATE jobs SET status = 'pending', attempts = 0 WHERE status = 'awaiting_approval'")
    assert _go_on(conn, topics) == ("done", 1)
    assert _each_once(topics) and _names(conn) == DONE and _kept(conn) == []


def test_a_job_goes_on_from_there_once_there_is_budget_or_the_gate_opens(conn, topics, monkeypatch):
    used = [0]
    monkeypatch.setattr(outbound, "month_tokens", lambda conn: used[0])
    topics.before = staticmethod(lambda n: n == 2 and used.__setitem__(0, 10 ** 9))
    assert _go_on(conn, topics)[0] == "waiting_budget" and len(topics.sent) == 2
    used[0] = 0
    topics.before = staticmethod(lambda n: n == 3 and topics.gate_shut.append(1))
    conn.execute("UPDATE jobs SET status = 'pending'")
    assert _go_on(conn, topics)[0] == "waiting_gate" and len(topics.sent) == 3
    topics.gate_shut.clear()
    conn.execute("UPDATE jobs SET status = 'pending'")
    assert _go_on(conn, topics)[0] == "done" and _each_once(topics)


def _stopped(conn, topics, at=4):
    from tealeaves.llm import ModelServerDown

    def away(n):
        if n == at:
            raise ModelServerDown("away", gateway=True)
    topics.before = staticmethod(away)
    assert _go_on(conn, topics)[0] == "pending" and len(_kept(conn)) == at - 1
    topics.before = staticmethod(lambda n: None)


def test_what_is_kept_has_stand_ins_and_the_result_has_names(conn, topics):
    _stopped(conn, topics)
    assert "Ana" not in json.dumps(_kept(conn)) and re.search(r"trip with (Person|Name)_\d{3}", json.dumps(_kept(conn)))
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'outside_answers', 'SELECT')").fetchone()[0] is False


def test_a_summary_written_again_meanwhile_is_sent_again_and_the_others_are_not(conn, topics):
    _stopped(conn, topics)
    conn.execute("""UPDATE findings SET payload = jsonb_set(payload, '{summary}', '"Ana moved house"') WHERE kind = 'summary'
                      AND session_id = (SELECT min(id) FROM sessions)""")
    assert _go_on(conn, topics)[0] == "done"
    assert len(topics.sent) == 7 and sum("moved house" in s for s in topics.sent) == 1


def test_another_model_behind_the_name_is_asked_itself(conn, topics, monkeypatch):
    from tealeaves import models
    _stopped(conn, topics)
    monkeypatch.setattr(models, "recorded", lambda conn: {"outside-reader": {"model": "openai/another"}})
    assert _go_on(conn, topics)[0] == "done" and len(topics.sent) == 9


@pytest.mark.parametrize("how", ["forget", "chat", "cancelled", "failed", "job"])
def test_kept_answers_go_with_the_person_the_chat_and_the_job(conn, topics, how):
    from tealeaves import chats
    from tealeaves.privacy import forget
    _stopped(conn, topics)
    if how == "forget":
        forget.forget(conn, topics.pid)
    elif how == "chat":
        chats.delete(conn, topics.chat)
    elif how == "job":
        conn.execute("DELETE FROM jobs WHERE id = %s", (topics.job,))
    else:
        jobs.finish(conn, topics.job, how)
    assert _kept(conn) == []


def test_kept_answers_go_when_you_decline_the_next_request_or_the_worker_stopped_for_the_last_time(conn, topics):
    from test_ask import _client
    _stopped(conn, topics)
    _set(conn, analysis__outside__require_preview="always")
    assert _go_on(conn, topics)[0] == "awaiting_approval" and len(_kept(conn)) == 3
    [(rid,)] = conn.execute("SELECT id FROM outbound_pending").fetchall()
    conn.commit()
    _client().post(f"/requests/waiting/{rid}", data={"action": "reject"})
    assert _kept(conn) == []
    _set(conn, analysis__outside__require_preview="never")
    _send(conn, _Answers(), job := _running(conn, {"person_id": 2}))
    conn.execute("UPDATE jobs SET attempts = 3 WHERE id = %s", (job,))
    assert len(_kept(conn)) == 1 and jobs.recover_stale(conn, None) == 1 and _kept(conn) == []


def _running(conn, scope=None):
    job = jobs.enqueue(conn, "topics", scope or {"person_id": 1})
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (job,))
    conn.commit()
    return job


class _Answers:
    outside_alias = "outside-reader"

    def __init__(self, meanwhile=lambda: None):
        self.meanwhile, self.asked = meanwhile, 0

    def complete_json(self, *a, **k):
        self.asked += 1
        self.meanwhile()
        return {"topics": ["Person_901 moves"]}


def _send(conn, model, job, kind="topics", people=(), sessions=()):
    return outbound.send_to_outside(conn, _cfg("never"), model, job, kind, _clean(), MESSAGES, SCHEMA, list(people), sessions)


def test_an_answer_that_names_someone_forgotten_goes_too(conn, gate_open):
    from tealeaves.privacy import forget
    pid = _seed(conn, sessions=1)[1]
    conn.execute("""INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, person_id)
                    VALUES ('person', 'x', 'x', 'Person_901', %s)""", (pid,))
    _send(conn, _Answers(), _running(conn))   # made from nobody it lists
    assert len(_kept(conn)) == 1
    forget.forget(conn, pid)
    assert _kept(conn) == []


def test_an_answer_isnt_kept_when_its_source_or_job_went_while_the_model_read(conn, gate_open):
    from tealeaves import chats, db
    chat_id, pid = _seed(conn, sessions=1)
    sid = conn.execute("SELECT id FROM sessions").fetchone()[0]

    def meanwhile(fn):
        def run():
            with db.tx() as other:
                fn(other)
        return run
    job = _running(conn)
    _send(conn, _Answers(meanwhile(lambda c: c.execute("UPDATE jobs SET status = 'failed' WHERE id = %s", (job,)))), job)
    assert _kept(conn) == []
    _send(conn, _Answers(meanwhile(lambda c: c.execute("UPDATE persons SET excluded = true WHERE id = %s", (pid,)))),
          _running(conn), people=[pid])
    assert _kept(conn) == []
    _send(conn, _Answers(meanwhile(lambda c: chats.delete(c, chat_id))), _running(conn, {"person_id": 2}), sessions=[sid])
    assert _kept(conn) == []


def test_a_summary_is_stored_as_it_comes_so_its_answer_isnt_kept(conn, gate_open):
    _send(conn, _Answers(), _running(conn), kind="session_summary")
    assert _kept(conn) == []


def test_a_newer_copy_of_the_job_goes_on_with_the_answers(conn, gate_open):
    model, job = _Answers(), _running(conn)
    first = _send(conn, model, job)
    copy = jobs.enqueue(conn, "topics", {"person_id": 1})
    jobs.wait_for_model(conn, job, "away", 60)
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "done"
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (copy,))
    assert _send(conn, model, copy) == first and model.asked == 1


@pytest.mark.parametrize("how", ["again", "killed", "killed twice"])
def test_a_newer_copy_goes_on_with_them_also_after_a_deleted_source_or_a_killed_worker(conn, gate_open, how):
    model, job = _Answers(), _running(conn)
    _send(conn, model, job)
    if how == "again":
        jobs.again(conn, job, "a conversation went")
    else:
        copy = jobs.enqueue(conn, "topics", {"person_id": 1})
        if how == "killed twice":   # the copy was running too: the older of the two goes on
            conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (copy,))
            conn.execute("UPDATE outside_answers SET job_id = %s", (copy,))
        jobs.recover_stale(conn, None)
    [(left,)] = conn.execute("SELECT id FROM jobs WHERE status = 'pending'").fetchall()
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (left,))
    _send(conn, model, left)
    assert model.asked == 1 and [j for j, in conn.execute("SELECT job_id FROM outside_answers")] == [left]


@pytest.mark.parametrize("how", ["waits", "again", "fails"])
def test_what_you_said_to_its_requests_goes_along_to_the_copy(conn, gate_open, how):
    """So another text of work you declined asks again there too, whatever you approved since, and the same text stays declined."""
    def send(text, preview="per_job_type"):
        return outbound.send_to_outside(conn, _cfg(preview), model, job, "topics", _clean({"messages": [text]}), MESSAGES, SCHEMA, [])
    model, job = _Answers(), _running(conn)
    with pytest.raises(outbound.HeldForApproval):
        send("one", "always")
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    outbound.approve_type(conn, "topics", 1)
    if how == "again":
        jobs.again(conn, job, "a conversation went")
    else:
        jobs.enqueue(conn, "topics", {"person_id": 1})
        jobs.wait_for_model(conn, job, "away", 60) if how == "waits" else jobs.fail(conn, job, jobs.MAX_TRIES, "broken")
    [(job,)] = conn.execute("UPDATE jobs SET status = 'running' WHERE status = 'pending' RETURNING id").fetchall()
    with pytest.raises(outbound.Declined):
        send("one")
    with pytest.raises(outbound.HeldForApproval):
        send("two")
    assert model.asked == 0


def test_a_job_that_asks_for_your_ok_gives_way_to_its_newer_copy(conn, gate_open):
    """Two waiting copies of the same work aren't allowed: the newer one has the request, and sends it once you approve it."""
    model, job = _Answers(), _running(conn)

    def send(job):
        return outbound.send_to_outside(conn, _cfg("always"), model, job, "topics", _clean({"messages": ["one"]}), MESSAGES, SCHEMA, [])
    with pytest.raises(outbound.HeldForApproval):
        send(job)
    copy = jobs.enqueue(conn, "topics", {"person_id": 1})
    jobs.wait_for_ok(conn, job, "waits for your OK")
    assert dict(conn.execute("SELECT id, status FROM jobs")) == {job: "done", copy: "pending"}
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (copy,))
    with pytest.raises(outbound.HeldForApproval):
        send(copy)
    jobs.wait_for_ok(conn, copy, "waits for your OK")
    assert conn.execute("SELECT job_id, status FROM outbound_pending").fetchall() == [(copy, "pending")]
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (copy,)).fetchone()[0] == "awaiting_approval"
    conn.execute("UPDATE outbound_pending SET status = 'approved'")
    send(copy)
    assert model.asked == 1


def test_a_forget_at_the_moment_a_copy_takes_over_leaves_no_answer(conn, gate_open):
    import threading
    import time

    from tealeaves import db
    _chat, pid = _seed(conn, sessions=1)
    job = _running(conn, {"person_id": pid})
    _send(conn, _Answers(), job, people=[pid])
    jobs.enqueue(conn, "topics", {"person_id": pid})
    conn.commit()
    with db.connect() as other:
        jobs.wait_for_model(other, job, "away", 60)   # not committed yet

        def forget():
            with db.tx() as third:
                outbound.purge_previews(third, [pid])
        t = threading.Thread(target=forget)
        t.start()
        for _ in range(100):   # until it waits for the row
            if conn.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()").fetchone()[0]:
                break
            conn.commit()
            time.sleep(0.05)
        other.commit()
        t.join(10)
    assert _kept(conn) == []
