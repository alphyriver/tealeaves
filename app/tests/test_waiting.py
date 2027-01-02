"""#511: work that waited, failed or was lost too early around the model server and the database.
Needs DATABASE_URL (see conftest.py)."""
import os
import subprocess
import sys
import threading
import time

import psycopg
import pytest

from tealeaves import db, jobs, worker
from tealeaves.llm import PlaceUnsaid

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _job(conn, jid):
    conn.commit()
    return conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (jid,)).fetchone()


def _drop(*connections):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as other:
        for c in connections:
            other.execute("SELECT pg_terminate_backend(%s)", (c.info.backend_pid,))


HERE = "database = (SELECT oid FROM pg_database WHERE datname = current_database())"   # the other shards' are in pg_locks too


def _pid(conn):
    """Who has the worker's lock."""
    conn.commit()
    row = conn.execute(f"SELECT pid FROM pg_locks WHERE {HERE} AND locktype = 'advisory' AND objsubid = 1 AND objid = %s", (jobs.WORKER_LOCK,)).fetchone()
    return row and row[0]


# ---------------------------------------------------------------- the worker's lock

def test_the_worker_takes_its_lock_again(conn, monkeypatch, caplog):
    lock, state = jobs.take_worker_lock(), {"without": False}
    conn.commit()
    assert worker._keep_lock(lock, state) is lock
    _drop(lock)
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda **k: (_ for _ in ()).throw(psycopg.OperationalError("starting up")))
    assert worker._keep_lock(lock, state) is None   # the database is still away
    monkeypatch.setattr(db, "connect", real)
    again = worker._keep_lock(None, state)
    try:
        assert again is not None and jobs.worker_runs(conn) and "another worker" not in caplog.text
    finally:
        again.close()


def test_with_another_worker_on_the_lock_this_one_goes_on_asking(conn, caplog):
    lock, state = jobs.take_worker_lock(), {"without": False}
    _drop(lock)
    second = jobs.take_worker_lock()
    for _ in range(3):
        lock = worker._keep_lock(lock, state)
        assert lock is None
    assert caplog.text.count("another worker took the lock") == 1   # said once
    second.close()
    lock = worker._keep_lock(lock, state)
    assert _pid(conn) == lock.info.backend_pid
    lock.close()


def test_main_keeps_its_lock_while_it_runs(conn, monkeypatch):
    seen, stopped = [], threading.Event()

    def sleep(seconds):
        if (pid := _pid(conn)) is None:
            raise KeyboardInterrupt
        seen.append(pid)
        if len(seen) == 3:
            stopped.set()
            raise KeyboardInterrupt
        conn.execute("SELECT pg_terminate_backend(%s)", (pid,))
        conn.commit()
    conn.commit()
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(worker, "loop", lambda queue, stop, once=False: stop.wait(10))
    monkeypatch.setattr(worker.model_download, "watch", lambda stop: stop.wait(10))
    monkeypatch.setattr(worker.time, "sleep", sleep)
    real, held = jobs.take_worker_lock, []
    monkeypatch.setattr(jobs, "take_worker_lock", lambda: held.append(real()) or held[-1])
    for name in ("watch_reader", "watch_gateway"):
        monkeypatch.setattr(worker, name, lambda stop: stop.wait(10))
    worker.main()
    held[-1].close()
    assert stopped.is_set() and len(set(seen)) == 3


@pytest.mark.parametrize("dropped", ["both", "only the lock"])
def test_no_job_runs_twice_when_a_second_worker_took_the_lock(conn, monkeypatch, dropped):
    """The database drops the first worker's connections while it runs a job, and a second worker starts."""
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", (0,))
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    lock, second, runs, finished, there = jobs.take_worker_lock(), [], [], [], []

    def start_second():
        """What worker.main does as it starts, and its queue until nothing is left."""
        second.append(jobs.take_worker_lock())
        with db.tx() as c:
            there.append(jobs.recover_stale(c, None if second[-1] else 120))
        worker.loop("cpu", threading.Event(), once=True)

    def run_job(wconn, *_a, **_k):
        runs.append(threading.current_thread().name)
        if len(runs) == 1:
            _drop(lock, *([wconn] if dropped == "both" else []))
            t = threading.Thread(target=start_second, name="second")
            t.start()
            t.join(20)
        wconn.execute("SELECT 1")   # stores what it made, on its own connection
        finished.append(threading.current_thread().name)
        return {}
    monkeypatch.setattr(worker, "run_job", run_job)
    worker.loop("cpu", threading.Event(), once=True)
    state = {"without": False}
    assert worker._keep_lock(lock, state) is None and state["without"]
    second[0].close()
    assert second[0] is not None and len(finished) == 1
    if dropped == "both":   # the first one's connection is gone, so nothing of its try could be stored
        assert there == [1] and finished == ["second"] and _job(conn, jid) == ("done", 2)
    else:
        assert there == [0] and finished == ["MainThread"] and len(runs) == 1 and _job(conn, jid) == ("done", 1)


def test_a_lost_job_isnt_put_back_under_another_workers_claim(conn):
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"]) as other:
        assert jobs.claim(other, "cpu")[3] == 1
        assert jobs.claim(conn, "cpu") is None
        other.execute("UPDATE jobs SET attempts = 2")   # taken back, and claimed again
        other.commit()
        worker._put_back(conn, jid, 1, OSError("gone"))
        assert _job(conn, jid) == ("running", 2)
        worker._put_back(conn, jid, 2, OSError("gone"))
        assert _job(conn, jid) == ("pending", 2)
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.commit()
        assert jobs.claim(conn, "cpu") is None   # still held, whatever its status says
        jobs.let_go(other, jid)
        assert jobs.claim(conn, "cpu")[0] == jid


def test_a_lock_that_is_free_again_takes_back_the_jobs_of_the_worker_that_had_it(conn):
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    gone = psycopg.connect(os.environ["DATABASE_URL"])
    jobs.claim(gone, "cpu")
    lock = worker._keep_lock(None, {"without": True})
    lock.close()
    assert _job(conn, jid)[0] == "running"   # its worker is connected
    gone.close()
    for _ in range(50):
        if not _held(conn):
            break
        time.sleep(0.1)
    lock = worker._keep_lock(None, {"without": True})
    lock.close()
    assert _job(conn, jid)[0] == "pending"


def _held(conn):
    conn.commit()
    return conn.execute(f"SELECT count(*) FROM pg_locks WHERE {HERE} AND locktype = 'advisory' AND objsubid = 2 AND classid = %s",
                        (jobs.JOB_LOCK,)).fetchone()[0]


def test_a_job_that_ended_is_let_go(conn, monkeypatch):
    seen = []
    monkeypatch.setattr(worker, "run_job", lambda *a, **k: seen.append((_held(conn), len(worker.RUNNING))) or {})
    monkeypatch.setattr(db, "connect", lambda **k: later)
    later = psycopg.connect(os.environ["DATABASE_URL"])
    monkeypatch.setattr(later, "close", lambda: None)
    jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    try:
        worker.loop("cpu", threading.Event(), once=True)
        assert seen == [(1, 1)] and _held(conn) == 0 and not worker.RUNNING   # its connection is still open
    finally:
        monkeypatch.undo()
        later.close()


def test_a_job_deleted_while_it_runs_leaves_no_lock(conn):
    jid = jobs.enqueue(conn, "rollups", {})
    assert jobs.claim(conn, "cpu")[0] == jid
    conn.execute("DELETE FROM jobs")
    jobs.let_go(conn, jid)
    assert _held(conn) == 0


def test_postgres_notices_that_a_worker_is_gone(conn):
    jobs.enqueue(conn, "rollups", {})
    conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        jobs.claim(c, "cpu")
        assert [c.execute(f"SHOW tcp_keepalives_{k}").fetchone()[0] for k in ("idle", "interval", "count")] == ["60", "10", "6"]


def test_the_job_of_a_killed_worker_comes_back_once_postgres_has_noticed(conn):
    """Its connection lives on until the statement it was at has ended, longer than the next worker takes to start."""
    jid = jobs.enqueue(conn, "rollups", {})
    conn.commit()
    child = subprocess.Popen([sys.executable, "-c", "from tealeaves import db, jobs; c = db.connect(); jobs.claim(c, 'cpu'); "
                              "print('claimed', flush=True); c.execute('SELECT pg_sleep(3)')"], stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline() == "claimed\n"
    time.sleep(0.5)
    child.kill()
    child.wait()
    lock, state = worker._keep_lock(None, {"without": True}), {"without": False}
    try:
        assert _job(conn, jid)[0] == "running"
        until = time.monotonic() + 20
        while _held(conn) and time.monotonic() < until:
            time.sleep(0.2)
        assert worker._keep_lock(lock, state) is lock and _job(conn, jid)[0] == "pending"
    finally:
        lock.close()


def test_a_takeback_that_failed_is_tried_again(conn, monkeypatch):
    jid = jobs.enqueue(conn, "rollups", {})
    conn.execute("UPDATE jobs SET status = 'running', attempts = 1, started_at = now()")
    conn.commit()
    real, tries = jobs.recover_stale, []

    def once(*a, **k):
        tries.append(1)
        if len(tries) == 1:
            raise psycopg.errors.DeadlockDetected("x")
        return real(*a, **k)
    monkeypatch.setattr(jobs, "recover_stale", once)
    lock = worker._keep_lock(None, {"without": True})
    assert lock is not None and _job(conn, jid)[0] == "running"
    worker._keep_lock(lock, {"without": False}).close()
    assert _job(conn, jid)[0] == "pending"


def test_a_job_that_ends_during_the_takeback_isnt_run_again(conn):
    """The takeback saw it running, and waits for its row while the job ends and is let go."""
    jid = jobs.enqueue(conn, "rollups", {})
    conn.commit()
    back = []
    with psycopg.connect(os.environ["DATABASE_URL"]) as mine:
        jobs.claim(mine, "cpu")
        jobs.finish(mine, jid)   # not stored yet
        mine.execute("SELECT pg_advisory_unlock(%s, %s)", (jobs.JOB_LOCK, jid))

        def takeback():
            with db.tx() as c:
                back.append(jobs.recover_stale(c, None))
        t = threading.Thread(target=takeback)
        t.start()
        for _ in range(100):
            if conn.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone()[0]:
                break
            conn.commit()
            time.sleep(0.05)
        mine.commit()
        t.join(10)
    assert back == [0] and _job(conn, jid) == ("done", 1)


def test_another_slot_doesnt_run_what_a_slot_is_still_at(conn, monkeypatch):
    """Postgres drops every connection during a model call, which doesn't notice (analysis.model_slots above 1)."""
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", (0,))
    monkeypatch.setattr(worker.models, "left", lambda *a: {})
    jid = jobs.enqueue(conn, "topics", {"person_id": 1})
    conn.commit()
    lock, asking, answer, starts, stop = jobs.take_worker_lock(), threading.Event(), threading.Event(), [], threading.Event()

    def run_job(wconn, *_a, **_k):
        starts.append(wconn)
        asking.set()
        assert answer.wait(20)
        wconn.execute("SELECT 1")
        return {}
    monkeypatch.setattr(worker, "run_job", run_job)
    t = threading.Thread(target=worker.loop, args=("gpu", stop))
    t.start()
    try:
        assert asking.wait(20)
        _drop(lock, starts[0])
        time.sleep(0.2)
        lock = worker._keep_lock(lock, {"without": False})
        assert lock is not None and _job(conn, jid) == ("running", 1) and worker.RUNNING == {jid}
        stop.set()
        answer.set()
        t.join(20)
        assert len(starts) == 1 and _job(conn, jid) == ("pending", 1) and not worker.RUNNING   # its own thread put it back
    finally:
        stop.set()
        answer.set()
        t.join(20)
        lock.close()


# ---------------------------------------------------------------- while the only queue is busy

def test_the_record_of_your_own_model_is_renewed_while_a_long_job_runs(conn, monkeypatch):
    looks, enough = [], threading.Event()
    monkeypatch.setattr(worker.gate, "record_place", lambda c, _c: looks.append("place"))
    monkeypatch.setattr(worker.gate, "record_reader", lambda c, _c: looks.append("reader") or len(looks) >= 6 and enough.set())
    monkeypatch.setattr(worker, "READER_LOOK_SECONDS", 0.01)

    def sleep(seconds):
        assert enough.wait(20)
        raise KeyboardInterrupt
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(jobs, "take_worker_lock", lambda: None)
    monkeypatch.setattr(worker, "loop", lambda queue, stop, once=False: stop.wait(30))   # both queues have a long job
    monkeypatch.setattr(worker.model_download, "watch", lambda stop: stop.wait(30))
    monkeypatch.setattr(worker.time, "sleep", sleep)
    conn.commit()
    worker.main()
    for t in threading.enumerate():
        if t.name.startswith("worker-"):
            t.join(10)
    assert looks[:6] == ["place", "reader"] * 3


def test_a_look_that_fails_doesnt_end_the_thread(monkeypatch, caplog):
    stop, waits = threading.Event(), []
    monkeypatch.setattr(db, "connect", lambda **k: (_ for _ in ()).throw(psycopg.OperationalError("away")))
    monkeypatch.setattr(stop, "wait", lambda s: waits.append(s) or len(waits) == 2 and stop.set())
    worker.watch_reader(stop)
    assert waits == [60, 60] and caplog.text.count("could not look where your own model runs") == 2


# ---------------------------------------------------------------- jobs that keep others waiting, or lose their place

def _wait(conn, jid):
    return round(conn.execute("SELECT extract(epoch FROM run_after - now()) FROM jobs WHERE id = %s", (jid,)).fetchone()[0])


def _slow_try(conn, monkeypatch, jid, kind, answered=()):
    """One try of the job that ends because the gateway doesn't say in time where the model runs."""
    def run_job(wconn, c, llm, *_a, **_k):
        llm.answered.update(answered)
        raise PlaceUnsaid("the model gateway is too slow", alias="local-reader")
    monkeypatch.setattr(worker, "run_job", run_job)
    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (jid,))
    conn.commit()
    row = jobs.claim(conn, "gpu")
    assert row[0] == jid
    from tealeaves import config as cfg
    worker._run("gpu", conn, cfg.Config.load(conn), *row)
    jobs.let_go(conn, jid)
    return _wait(conn, jid)


def test_a_job_waits_longer_each_time_the_gateway_is_too_slow(conn, monkeypatch):
    jid = jobs.enqueue(conn, "topics", {"person_id": 1})
    conn.execute("UPDATE jobs SET progress = '{\"done\": 4}' WHERE id = %s", (jid,))
    waits = [_slow_try(conn, monkeypatch, jid, "topics") for _ in range(6)]
    assert waits == [60, 120, 240, 480, 900, 900]
    assert _slow_try(conn, monkeypatch, jid, "topics", ["local-reader"]) == 60   # a model answered in between
    assert _slow_try(conn, monkeypatch, jid, "topics") == 120
    assert conn.execute("SELECT attempts, progress->'done' FROM jobs WHERE id = %s", (jid,)).fetchone() == (0, 4)


def test_a_question_waits_two_minutes_at_most(conn, monkeypatch):
    jid = jobs.enqueue(conn, "ask", {"question_id": 1})
    assert [_slow_try(conn, monkeypatch, jid, "ask") for _ in range(4)] == [60, 120, 120, 120]


def test_two_slow_jobs_dont_keep_a_third_waiting(conn):
    """Each try takes 70 seconds, longer than the first wait (#480). On a clock of its own."""
    first, second, third = (jobs.enqueue(conn, "topics", {"person_id": n}, priority=p) for n, p in ((1, 1), (2, 2), (3, 3)))
    due, ran, now = {first: 0, second: 0, third: 0}, [], 0
    while third not in ran and now < 3600:
        jid = min((j for j in due if due[j] <= now), default=None)
        if jid is None:
            now += 5
            continue
        ran.append(jid)
        now += 70
        jobs.wait_for_gateway(conn, jid, "slow", 60, answered=False)
        due[jid] = now + _wait(conn, jid)
    assert third in ran and now < 600


@pytest.mark.parametrize("place", [25, 40, 100])
def test_a_job_queued_again_keeps_its_place(conn, place):
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": 1}, priority=place)
    conn.commit()
    jobs.claim(conn, "gpu")
    jobs.again(conn, jid, "a conversation went")
    assert conn.execute("SELECT priority FROM jobs WHERE status = 'pending'").fetchall() == [(place,)]


def test_a_wait_for_the_gateway_isnt_a_job_that_gave_way(conn):
    """What a summary job keeps when it gives way, it adds up at the end. A job that only waited for the gateway kept nothing."""
    from test_cov_llm_jobs import FakeLLM, _ctx, _seed
    from tealeaves.analysis import llm_jobs
    chat, _pid = _seed(conn, sessions=2)
    jid = jobs.enqueue(conn, "session_summary", {"chat_id": chat})
    jobs.wait_for_gateway(conn, jid, "slow", 60, answered=False)
    ctx = _ctx(conn, llm=FakeLLM())
    ctx.job_id = jid
    llm_jobs.job_session_summary(ctx, {"chat_id": chat})
    assert conn.execute("SELECT progress FROM jobs WHERE id = %s", (jid,)).fetchone()[0] == {"gateway_tries": 1}
