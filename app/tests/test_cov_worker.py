"""The worker (tealeaves.worker) against a real Postgres: each job handler, how run_job dispatches, the run
records, and one pass of the queue loop for every way a job can end (done, failed and retried, waiting for
the model server, held for approval, waiting for the Claude budget, left alone outside analysis.llm_hours),
plus main(once=True) taking back a job a stopped worker left running.

No model, LiteLLM or VictoriaMetrics is called: the LLM client is the stand-in from test_cov_llm_jobs, and the
lookups a run records are replaced. The infinite loop is never started; loop(..., once=True) returns when the
queue is empty.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


class _Http:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def fake_llm(monkeypatch):
    """worker.LLM builds a stand-in model; the list holds every one the worker made."""
    from test_cov_llm_jobs import FakeLLM
    from tealeaves import embedding, runs, worker
    made = []

    def build(c, conn=None):
        llm = FakeLLM()
        llm.http = _Http()
        made.append(llm)
        return llm

    monkeypatch.setattr(worker, "LLM", build)
    monkeypatch.setattr(embedding, "LLM", build)
    monkeypatch.setattr(runs, "model_server_models", lambda c: {"kind": "ollama", "models": {"qwen": "abc"}})
    monkeypatch.setattr(runs, "read_routes", lambda c, **_kw: [{"alias": "local-reader", "model": "ollama/qwen"}])
    return made


def _set(conn, **settings):
    import json
    for key, value in settings.items():
        conn.execute("""INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, source = 'ui'""",
                     (key.replace("__", "."), json.dumps(value)))
    conn.commit()


def _cfg(**over):
    from test_cov_llm_jobs import _cfg as base
    return base(**over)


def _job(conn, job_id):
    return conn.execute("SELECT status, attempts, last_error FROM jobs WHERE id = %s", (job_id,)).fetchone()


def _types(conn, status="pending"):
    return sorted(r[0] for r in conn.execute("SELECT type FROM jobs WHERE status = %s", (status,)))


def _run_once(conn, queue):
    from tealeaves import worker
    conn.commit()
    n = worker.loop(queue, threading.Event(), once=True)
    conn.commit()
    return n


# ---------------------------------------------------------------- handlers

def test_post_import_builds_sessions_and_queues_summaries_for_tracked_direct_chats(conn):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    chat_id, pid = _seed(conn, sessions=3)
    conn.execute("DELETE FROM sessions")
    res = worker.h_post_import(conn, _cfg(), None, {"chat_ids": [chat_id]})
    assert res == {"chats": 1, "sessions_created": 3, "sessions_changed": 0}
    assert conn.execute("SELECT count(*) FROM sessions WHERE chat_id = %s", (chat_id,)).fetchone()[0] == 3
    assert _types(conn) == ["classify", "embed_sessions", "index_passages", "rollups", "session_summary"]
    assert conn.execute("SELECT scope->>'chat_id' FROM jobs WHERE type = 'session_summary'").fetchone()[0] == str(chat_id)


def test_post_import_leaves_untracked_people_and_embeddings_when_turned_off(conn):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    chat_id, _ = _seed(conn, sessions=1, tracked=False)
    worker.h_post_import(conn, _cfg(analysis__embeddings=False), None, {"chat_ids": [chat_id]})
    assert _types(conn) == ["classify", "index_passages", "rollups"]
    conn.execute("DELETE FROM jobs")
    worker.h_post_import(conn, _cfg(analysis__tracked_only_llm=False, analysis__embeddings=False), None,
                         {"chat_ids": [chat_id]})
    assert _types(conn) == ["classify", "index_passages", "rollups", "session_summary"]


def test_busier_chats_are_summarised_first(conn):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    quiet, _ = _seed(conn, sessions=1)
    conn.execute("UPDATE chats SET platform_chat_id = 'quiet' WHERE id = %s", (quiet,))
    busy, _ = _seed(conn, sessions=4, name="Ben")
    conn.commit()
    worker._queue_llm(conn, _cfg(analysis__embeddings=False), [quiet, busy])
    order = conn.execute("SELECT scope->>'chat_id', priority FROM jobs ORDER BY priority").fetchall()
    assert order == [(str(busy), 40), (str(quiet), 41)]


def test_classify_scores_every_pending_message_then_queues_rollups(conn, monkeypatch):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    from tealeaves.analysis import classifier
    monkeypatch.setattr(classifier, "_cached", None)
    chat_id, _ = _seed(conn, sessions=2)
    monkeypatch.setattr(classifier, "classify_pending",
                        lambda conn, c, real=classifier.classify_pending: real(conn, c, limit=3))
    res = worker.h_classify(conn, _cfg(analysis__classifier={"backend": "lexicon"}), None, {})
    assert res == {"scored": 8}  # three at a time until none is left
    assert conn.execute("SELECT count(*) FROM message_rescore").fetchone()[0] == 0
    assert conn.execute("SELECT count(DISTINCT message_id) FROM message_scores").fetchone()[0] == 8
    assert _types(conn) == ["rollups"]


def test_rollups_rebuild_and_queue_a_metrics_push_unless_turned_off(conn):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    _seed(conn, sessions=2)
    there = {"metrics__victoriametrics_url": "http://127.0.0.1:9"}
    res = worker.h_rollups(conn, _cfg(**there), None, {})
    assert res["rows"] > 0 and res["stats_version"] == worker.stats.STATS_VERSION
    assert _types(conn) == ["metrics_push"]
    conn.execute("DELETE FROM jobs")
    worker.h_rollups(conn, _cfg(metrics__push_after_import=False, **there), None, {})
    assert _types(conn) == []


def test_metrics_push_passes_its_result_on_and_raises_when_the_store_is_down(conn, monkeypatch):
    from tealeaves import worker
    monkeypatch.setattr(worker.push, "push", lambda conn, c: {"lines": 7})
    assert worker.h_metrics_push(conn, _cfg(), None, {}) == {"lines": 7}

    def down(conn, c):
        raise ConnectionError("victoriametrics refused")
    monkeypatch.setattr(worker.push, "push", down)
    with pytest.raises(ConnectionError):
        worker.h_metrics_push(conn, _cfg(), None, {})


def test_marking_someone_tracked_queues_their_chats(conn):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    chat_id, pid = _seed(conn, sessions=1)
    res = worker.h_track_changed(conn, _cfg(analysis__embeddings=False), None, {"person_id": pid})
    assert res == {"chats": 1} and _types(conn) == ["session_summary"]


def test_run_job_sends_each_type_to_its_handler(conn, fake_llm):
    from test_cov_llm_jobs import FakeLLM, _seed
    from tealeaves import worker
    chat_id, pid = _seed(conn, sessions=1)
    res = worker.run_job(conn, _cfg(), FakeLLM(), None, "session_summary", {"chat_id": chat_id})
    assert res["summarised"] == 1
    res = worker.run_job(conn, _cfg(analysis__embeddings=False), None, None, "track_changed", {"person_id": pid})
    assert res == {"chats": 1}
    run_id = worker.runs.start(conn, "rollups", _cfg())
    worker.run_job(conn, _cfg(), None, None, "rollups", {}, run_id=run_id)
    assert conn.execute("SELECT count(*) FROM metric_rollups WHERE run_id = %s", (run_id,)).fetchone()[0] > 0
    with pytest.raises(ValueError, match="unknown job type teleport"):
        worker.run_job(conn, _cfg(), None, None, "teleport", {})


# ---------------------------------------------------------------- run records

def test_runs_are_recorded_only_for_analysis_jobs(conn, fake_llm):
    from tealeaves import worker
    assert worker.start_run(conn, _cfg(), None, "metrics_push") is None
    worker.finish_run(conn, None, "done")  # nothing to record
    rid = worker.start_run(conn, _cfg(), None, "rollups")
    kind, models, versions = conn.execute("SELECT kind, models, versions FROM analysis_runs WHERE id = %s",
                                          (rid,)).fetchone()
    assert kind == "rollups" and models == {"sentiment": None} and versions == {"stats": worker.stats.STATS_VERSION}
    rid = worker.start_run(conn, _cfg(), None, "topics")
    models = conn.execute("SELECT models FROM analysis_runs WHERE id = %s", (rid,)).fetchone()[0]
    assert models == {"model_server": {"kind": "ollama", "models": {"qwen": "abc"}},
                      "litellm": [{"alias": "local-reader", "model": "ollama/qwen"}]}


def test_a_rollups_run_names_the_sentiment_model_in_use(conn, fake_llm):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    _seed(conn, sessions=1)
    conn.execute("""INSERT INTO message_scores (message_id, model, model_version, sentiment)
                    SELECT id, 'lexicon', '3', 0 FROM messages""")
    rid = worker.start_run(conn, _cfg(), None, "rollups")
    assert conn.execute("SELECT models FROM analysis_runs WHERE id = %s", (rid,)).fetchone()[0] == \
        {"sentiment": "lexicon@3"}


def test_finishing_an_llm_run_records_the_models_and_prompts_its_findings_used(conn, fake_llm):
    from test_cov_llm_jobs import FakeLLM, _seed
    from tealeaves import worker
    chat_id, _ = _seed(conn, sessions=2)
    rid = worker.start_run(conn, _cfg(), None, "session_summary")
    res = worker.run_job(conn, _cfg(), FakeLLM(), None, "session_summary", {"chat_id": chat_id}, run_id=rid)
    worker.finish_run(conn, rid, "done", res)
    status, models, versions, result = conn.execute(
        "SELECT status, models, versions, result FROM analysis_runs WHERE id = %s", (rid,)).fetchone()
    assert status == "done" and result["summarised"] == 2
    assert models["summary"] == ["local:local-reader"] and models["model_server"]["kind"] == "ollama"
    assert versions["prompt.summary"][0].startswith("session_summary.v")


def test_a_run_that_cannot_be_recorded_fails_loudly_only_when_the_job_succeeded(conn, caplog):
    from tealeaves import worker
    with pytest.raises(TypeError):
        worker.finish_run(conn, 424242, "done", {})
    conn.rollback()
    worker.finish_run(conn, 424242, "failed", {"error": "x"})  # logged, not raised
    assert "could not record run 424242 as failed" in caplog.text


# ---------------------------------------------------------------- the queue loop

def test_loop_runs_a_cpu_job_and_records_it_done(conn, fake_llm):
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs
    _, pid = _seed(conn, sessions=1)
    _set(conn, analysis__embeddings=False)
    jid = jobs.enqueue(conn, "track_changed", {"person_id": pid})
    assert _run_once(conn, "cpu") == 1
    assert _job(conn, jid) == ("done", 1, None)
    assert _types(conn) == ["session_summary"]  # gpu work queued, not run by the cpu loop
    assert fake_llm and fake_llm[0].http.closed


def test_loop_retries_a_failing_job_later_and_gives_up_after_three_tries(conn, fake_llm):
    from tealeaves import jobs
    jid = jobs.enqueue(conn, "teleport", {})
    conn.execute("UPDATE jobs SET queue = 'cpu' WHERE id = %s", (jid,))
    assert _run_once(conn, "cpu") == 1
    status, attempts, err = _job(conn, jid)
    assert (status, attempts) == ("pending", 1) and err.startswith("unknown job type teleport")
    assert conn.execute("SELECT run_after > now() + interval '50 seconds' FROM jobs WHERE id = %s",
                        (jid,)).fetchone()[0]
    conn.execute("UPDATE jobs SET attempts = 2, run_after = now() WHERE id = %s", (jid,))
    _run_once(conn, "cpu")
    assert _job(conn, jid)[:2] == ("failed", 3)


def test_loop_runs_a_summary_and_marks_the_model_server_up(conn, fake_llm):
    from test_cov_llm_jobs import _seed
    from tealeaves import health, jobs
    chat_id, _ = _seed(conn, sessions=2)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    # the summary, then the three reduce steps it queues for the person and the indexing; the Self profile waits a while
    assert _run_once(conn, "gpu") == 5
    assert _job(conn, jid)[0] == "done"
    assert _types(conn, "done") == ["embed_sessions", "open_loops", "person_labels", "session_summary", "topics"]
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'summary'").fetchone()[0] == 2
    run = conn.execute("SELECT kind, status, models->'summary' FROM analysis_runs WHERE job_id = %s",
                       (jid,)).fetchall()
    assert run == [("session_summary", "done", ["local:local-reader"])]
    assert conn.execute("SELECT count(*) FROM analysis_runs WHERE status = 'done'").fetchone()[0] == 5
    assert conn.execute("SELECT count(*) FROM findings WHERE run_id IS NULL").fetchone()[0] == 0
    assert health.state(conn)["last_ok"] is not None and health.state(conn)["down_since"] is None


def test_loop_puts_a_job_back_without_counting_the_try_when_the_model_server_is_down(conn, fake_llm, monkeypatch):
    from test_cov_llm_jobs import FakeLLM, _seed
    from tealeaves import health, jobs
    from tealeaves.llm import ModelServerDown

    def down(self, *a, **kw):
        raise ModelServerDown("the model server isn't answering (gateway said 502)")
    monkeypatch.setattr(FakeLLM, "complete_json", down)
    chat_id, _ = _seed(conn, sessions=1)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    assert _run_once(conn, "gpu") == 1
    status, attempts, err = _job(conn, jid)
    assert (status, attempts) == ("pending", 0) and "gateway said 502" in err
    assert conn.execute("SELECT status FROM analysis_runs").fetchone()[0] == "held"
    assert conn.execute("SELECT count(*) FROM findings").fetchone()[0] == 0
    st = health.state(conn)
    assert st["down_since"] is not None and "502" in st["error"] and health.waiting(conn)
    # while it is down, model jobs wait even when due
    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (jid,))
    assert _run_once(conn, "gpu") == 0 and _job(conn, jid)[0] == "pending"


def test_loop_holds_a_outside_job_for_approval_and_keeps_the_preview(conn, fake_llm, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, _ = _seed(conn, sessions=1)
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True,
         analysis__outside__require_preview="per_job_type", anonymiser__presidio=False)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    _run_once(conn, "gpu")
    status, _, err = _job(conn, jid)
    assert status == "awaiting_approval" and "waits for your approval" in err
    pending = conn.execute("SELECT job_id, job_type, status, payload FROM outbound_pending").fetchall()
    assert len(pending) == 1 and pending[0][:3] == (jid, "session_summary", "pending")
    assert "Ana" not in str(pending[0][3])
    assert conn.execute("SELECT status FROM analysis_runs").fetchone()[0] == "held"
    assert not [c for c in fake_llm[0].calls if c["route"] == "outside"]


def test_loop_parks_a_outside_job_that_would_go_over_the_monthly_budget(conn, fake_llm, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, _ = _seed(conn, sessions=1)
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True,
         analysis__outside__monthly_token_budget=10, anonymiser__presidio=False)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    _run_once(conn, "gpu")
    status, _, err = _job(conn, jid)
    assert status == "waiting_budget" and "more than the whole monthly outside model budget of 10" in err
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0
    # a higher budget lets the cpu loop put it back in the queue
    _set(conn, analysis__outside__monthly_token_budget=0)
    _run_once(conn, "cpu")
    assert _job(conn, jid)[0] == "pending"


def test_loop_leaves_model_jobs_outside_the_llm_hours(conn, fake_llm):
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs
    chat_id, _ = _seed(conn, sessions=1)
    now = datetime.now(timezone.utc)  # the default time zone
    later, after = now + timedelta(hours=2), now + timedelta(hours=3)
    _set(conn, analysis__llm_hours=f"{later:%H}:00-{after:%H}:00")
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    assert _run_once(conn, "gpu") == 0 and _job(conn, jid) == ("pending", 0, None)
    _set(conn, analysis__llm_hours=None)
    assert _run_once(conn, "gpu") >= 1 and _job(conn, jid)[0] == "done"


def test_the_gpu_queue_waits_while_a_one_off_job_holds_it(conn, fake_llm):
    """#78: training the name model holds the GPU queue; the cpu queue goes on, and the hold runs out by itself."""
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs
    chat_id, _ = _seed(conn, sessions=1)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    cpu = jobs.enqueue(conn, "rollups", {})
    jobs.hold_gpu(conn, "t", "name model training", 3)
    assert _run_once(conn, "gpu") == 0 and _job(conn, jid) == ("pending", 0, None)
    assert _run_once(conn, "cpu") >= 1 and _job(conn, cpu)[0] == "done"
    jobs.hold_gpu(conn, "t", "name model training", -1)  # ran out: a job that died lets the queue go
    assert jobs.gpu_hold(conn) is None
    assert _run_once(conn, "gpu") >= 1 and _job(conn, jid)[0] == "done"


def test_gpu_hold_reads_only_a_hold_that_stands(conn):
    from tealeaves import config as cfg
    from tealeaves import jobs
    assert jobs.gpu_hold(conn) is None
    cfg.set_state(conn, jobs.GPU_HOLD, {"until": "not a time"})
    assert jobs.gpu_hold(conn) is None
    jobs.hold_gpu(conn, "x", "", 1)  # an unreadable hold doesn't stand in the way
    assert jobs.gpu_hold(conn)["by"] == "a one-off job" and jobs.gpu_hold(conn)["id"] == "x"
    jobs.release_gpu(conn)
    assert jobs.gpu_hold(conn) is None and jobs.gpu_running(conn) == 0


def test_one_job_holds_the_gpu_at_a_time_and_only_it_pushes_its_hold_on_or_lets_go(conn):
    """#78: a second one-off job can't take or end the first one's hold."""
    from tealeaves import jobs
    assert jobs.hold_gpu(conn, "a", "name model training", 1)
    assert not jobs.hold_gpu(conn, "b", "name model check", 1)
    first = jobs.gpu_hold(conn)
    assert first["by"] == "name model training"
    assert jobs.hold_gpu(conn, "a", "name model training", 2) and jobs.gpu_hold(conn)["until"] > first["until"]
    jobs.release_gpu(conn, "b")  # not b's to let go
    assert jobs.gpu_hold(conn)["id"] == "a"
    jobs.release_gpu(conn, "a")
    assert jobs.gpu_hold(conn) is None
    jobs.hold_gpu(conn, "a", "name model training", -1)  # a hold that ran out is free to take
    assert jobs.hold_gpu(conn, "b", "name model check", 1) and jobs.gpu_hold(conn)["by"] == "name model check"


def test_main_once_takes_back_a_job_left_running_and_drains_both_queues(conn, fake_llm, monkeypatch):
    from test_cov_llm_jobs import _seed
    from tealeaves import db, jobs, worker
    chat_id, pid = _seed(conn, sessions=1)
    _set(conn, analysis__embeddings=False)
    jid = jobs.enqueue(conn, "track_changed", {"person_id": pid})
    conn.execute("UPDATE jobs SET status = 'running', attempts = 1, started_at = now() WHERE id = %s", (jid,))
    conn.commit()
    monkeypatch.setattr(db, "migrate", lambda: None)
    worker.main(once=True)
    conn.commit()
    assert _job(conn, jid)[0] == "done"
    # its follow-up, a summary on the gpu queue, ran in the same drain, and so did the jobs that queued
    done = _types(conn, "done")
    assert "session_summary" in done and "track_changed" in done
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'summary'").fetchone()[0] == 1
    # what is left is only what was queued to run later (the Self profile and rollups wait a while)
    due = conn.execute("SELECT type FROM jobs WHERE status = 'pending' AND run_after <= now()").fetchall()
    assert due == [] and _types(conn) == ["rollups", "self_profile"]


def test_without_once_an_empty_queue_waits_until_the_worker_is_stopped(conn, fake_llm, monkeypatch):
    from tealeaves import worker
    stop = threading.Event()
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            stop.set()
    monkeypatch.setattr(worker.time, "sleep", sleep)
    conn.commit()
    assert worker.loop("cpu", stop) == 0
    assert waits == [3, 3]


def test_main_runs_one_loop_per_queue_until_interrupted(conn, monkeypatch):
    from tealeaves import db, jobs, worker
    started, stopped = [], []

    def fake_loop(queue, stop, once=False):
        started.append(queue)
        stop.wait(10)
        stopped.append(queue)
        return 0

    def interrupt(seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(jobs, "take_worker_lock", lambda: None)  # don't hold the lock past this test
    monkeypatch.setattr(worker, "loop", fake_loop)
    monkeypatch.setattr(worker.time, "sleep", interrupt)
    conn.commit()
    worker.main()
    for t in threading.enumerate():
        if t.name.startswith("worker-"):
            t.join(5)
    assert sorted(started) == ["cpu", "gpu"] and sorted(stopped) == ["cpu", "gpu"]


# ---------------------------------------------------------------- an update that counts differently (#614)

@pytest.fixture
def start(conn, fake_llm):
    """Start the worker, with its loops doing nothing, and say which counts of the figures then wait or run."""
    from tealeaves import db, jobs, worker

    def interrupt(seconds):
        raise KeyboardInterrupt

    def run():
        conn.commit()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(db, "migrate", lambda: None)
            patch.setattr(jobs, "take_worker_lock", lambda: None)
            patch.setattr(worker, "loop", lambda queue, stop, once=False: stop.wait(10))
            patch.setattr(worker.time, "sleep", interrupt)
            worker.main()
            for t in threading.enumerate():
                if t.name.startswith("worker-"):
                    t.join(5)
        return [r[0] for r in conn.execute(
            "SELECT status FROM jobs WHERE type = 'rollups' AND status IN ('pending', 'running') ORDER BY id")]
    return run


def _counted(conn, monkeypatch, version):
    """Count the figures the way that version does."""
    from tealeaves import jobs, worker
    monkeypatch.setattr(worker.stats, "STATS_VERSION", version)
    jobs.enqueue(conn, "rollups", {})
    _run_once(conn, "cpu")


def test_an_update_that_counts_differently_has_the_figures_counted_again_once(conn, start, monkeypatch):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    _seed(conn, sessions=2)
    _counted(conn, monkeypatch, "1")
    assert start() == []  # the same version
    monkeypatch.setattr(worker.stats, "STATS_VERSION", "2")
    assert start() == ["pending"]
    assert start() == ["pending"]  # not beside the one that waits
    _run_once(conn, "cpu")
    assert conn.execute("SELECT versions->>'stats', status FROM analysis_runs WHERE kind = 'rollups' ORDER BY id").fetchall() == [
        ("1", "done"), ("2", "done")]
    assert start() == []  # and not again at the next start


def test_an_install_without_figures_has_nothing_to_count_again(start):
    assert start() == []


def test_a_count_that_failed_after_the_update_isnt_queued_at_each_start(conn, start, monkeypatch):
    """Else a count that takes the worker down with it would get new tries at every start, and never be over (#78)."""
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs, worker
    _seed(conn, sessions=1)
    _counted(conn, monkeypatch, "1")

    def broken(*a, **kw):
        raise RuntimeError("no figures today")
    monkeypatch.setattr(worker.stats, "rebuild_rollups", broken)
    _counted(conn, monkeypatch, "2")
    assert start() == ["pending"]  # its own next try, a minute later
    conn.execute("UPDATE jobs SET attempts = %s, run_after = now() WHERE type = 'rollups' AND status = 'pending'",
                 (jobs.MAX_TRIES - 1,))
    _run_once(conn, "cpu")
    assert start() == [] and "rollups" in _types(conn, "failed")


def test_run_job_sends_classify_to_the_gpu_handler(conn, monkeypatch):
    from test_cov_llm_jobs import _seed
    from tealeaves import worker
    from tealeaves.analysis import classifier
    monkeypatch.setattr(classifier, "_cached", None)
    _seed(conn, sessions=1)
    res = worker.run_job(conn, _cfg(analysis__classifier={"backend": "lexicon"}), None, None, "classify", {})
    assert res == {"scored": 4}


# ---------------------------------------------------------------- model slots (#90)

def test_model_slots_reads_the_setting_within_bounds():
    from tealeaves import worker
    assert worker.model_slots(_cfg()) == 1
    assert worker.model_slots(_cfg(analysis={"model_slots": 2})) == 2
    assert worker.model_slots(_cfg(analysis={"model_slots": 9})) == 4
    assert worker.model_slots(_cfg(analysis={"model_slots": "x"})) == 1


def test_an_extra_model_slot_takes_chat_jobs_only(conn, fake_llm):
    from test_cov_llm_jobs import _seed
    from tealeaves import jobs, worker
    chat_id, _ = _seed(conn, sessions=1)
    jobs.enqueue(conn, "classify", {})
    jobs.enqueue(conn, "embed_sessions", {})
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True, models_only=True)
    conn.commit()
    assert _job(conn, jid)[0] == "done"
    assert {"classify", "embed_sessions"} <= set(_types(conn))  # left for the first slot


def test_main_adds_a_model_slot_per_setting(conn, monkeypatch):
    from tealeaves import db, jobs, worker
    started = []

    def fake_loop(queue, stop, once=False, models_only=False):
        started.append((queue, models_only))
        stop.wait(10)
        return 0

    def interrupt(seconds):
        raise KeyboardInterrupt
    _set(conn, analysis__model_slots=3)
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(jobs, "take_worker_lock", lambda: None)
    monkeypatch.setattr(worker, "loop", fake_loop)
    monkeypatch.setattr(worker.time, "sleep", interrupt)
    worker.main()
    for t in threading.enumerate():
        if t.name.startswith("worker-"):
            t.join(5)
    assert sorted(started) == [("cpu", False), ("gpu", False), ("gpu", True), ("gpu", True)]


# ---------------------------------------------------------------- losing the database (#236)

def test_a_database_error_between_jobs_reconnects_and_carries_on(conn, fake_llm, monkeypatch):
    import psycopg
    from test_cov_llm_jobs import _seed
    from tealeaves import config as cfg
    from tealeaves import jobs, worker
    _, pid = _seed(conn, sessions=1)
    _set(conn, analysis__embeddings=False)
    jid = jobs.enqueue(conn, "track_changed", {"person_id": pid})
    real, calls, waits = cfg.Config.load, [], []

    def flaky(c=None):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return real(c)
    monkeypatch.setattr(cfg.Config, "load", staticmethod(flaky))
    monkeypatch.setattr(worker.time, "sleep", waits.append)
    assert _run_once(conn, "cpu") == 1
    assert _job(conn, jid) == ("done", 1, None) and waits == [worker.RECONNECT_SECONDS[0]]


def test_a_job_whose_connection_is_lost_goes_back_to_pending(conn, fake_llm, monkeypatch, caplog):
    import psycopg
    from tealeaves import jobs, worker
    jid = jobs.enqueue(conn, "metrics_push", {})

    def cut_off(wconn, *_a, **_k):
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as other:
            other.execute("SELECT pg_terminate_backend(%s)", (wconn.info.backend_pid,))
        wconn.execute("SELECT 1")
    monkeypatch.setattr(worker, "run_job", cut_off)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    assert _run_once(conn, "cpu") == 0  # put back to try again in a minute, so nothing more to run now
    status, attempts, err = _job(conn, jid)
    assert (status, attempts) == ("pending", 1) and "connection to the database was lost" in err
    assert "lost the database" in caplog.text


def test_putting_a_job_back_while_the_database_is_still_away_is_logged(conn, monkeypatch, caplog):
    from tealeaves import jobs, worker

    def down(*a, **k):
        raise OSError("still down")
    monkeypatch.setattr(jobs, "still_runs", down)
    worker._put_back(conn, 1, 1, OSError("gone"))
    assert "could not put job 1 back" in caplog.text


def test_reconnect_backs_off_and_survives_a_connection_that_cannot_close(monkeypatch):
    from tealeaves import db, worker
    waits = []

    class Broken:
        def close(self):
            raise OSError("already gone")
    monkeypatch.setattr(worker.time, "sleep", waits.append)
    monkeypatch.setattr(db, "connect", lambda: "fresh")
    assert [worker._reconnect(Broken(), n) for n in (0, 1, 9)] == ["fresh"] * 3
    assert waits == [3, 10, 60]


def test_main_ends_the_worker_when_a_queue_thread_stops(conn, monkeypatch, caplog):
    from tealeaves import db, jobs, worker

    def fake_loop(queue, stop, once=False):
        if queue == "cpu":
            stop.wait(10)
        return 0  # the gpu loop ends at once, as an uncaught error would end it
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(jobs, "take_worker_lock", lambda: None)
    monkeypatch.setattr(worker, "loop", fake_loop)
    monkeypatch.setattr(worker.time, "sleep", lambda s: threading.Event().wait(0.05))
    from test_cov_llm_jobs import _seed
    chat_id, pid = _seed(conn, sessions=1)  # a summary with no vector: starting queues its indexing (#278)
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                          payload)
                    SELECT 'summary', 'k', %s, %s, id, 'local', 'local-reader', 'v1', '{"summary": "words"}'
                      FROM sessions""", (pid, chat_id))
    conn.commit()
    with pytest.raises(SystemExit) as stopped:
        worker.main()
    for t in threading.enumerate():
        if t.name.startswith("worker-"):
            t.join(5)
    assert stopped.value.code == 1 and "worker-gpu stopped" in caplog.text
    assert "embed_sessions" in _types(conn)
