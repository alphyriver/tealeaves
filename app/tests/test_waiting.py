"""#511: work that waited, failed or was lost too early around the model server and the database.
Needs DATABASE_URL (see conftest.py)."""
import os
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


def _pid(conn):
    """Who has the worker's lock."""
    conn.commit()
    row = conn.execute("SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 1 AND objid = %s", (jobs.WORKER_LOCK,)).fetchone()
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
    monkeypatch.setattr(worker, "watch_reader", lambda stop: stop.wait(10))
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
        assert jobs.claim(conn, "cpu") is None   # still held, whatever its status says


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
        if conn.execute("SELECT count(*) FROM pg_locks WHERE objsubid = 2 AND classid = %s", (jobs.JOB_LOCK,)).fetchone()[0] == 0:
            break
        time.sleep(0.1)
    lock = worker._keep_lock(None, {"without": True})
    lock.close()
    assert _job(conn, jid)[0] == "pending"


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
