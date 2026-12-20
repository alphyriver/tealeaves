"""#78: a job left running when the worker stops is taken back at the next start, however recently it started.
Needs DATABASE_URL (see conftest.py)."""
import os

import pytest

from tealeaves import jobs

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _running(conn, job_type, scope, attempts=1, minutes_ago=5):
    jid = jobs.enqueue(conn, job_type, scope)
    conn.execute("""UPDATE jobs SET status = 'running', attempts = %s,
                    started_at = now() - make_interval(mins => %s) WHERE id = %s""", (attempts, minutes_ago, jid))
    return jid


def _status(conn, jid):
    return conn.execute("SELECT status, last_error FROM jobs WHERE id = %s", (jid,)).fetchone()


def test_the_only_worker_takes_back_a_job_started_minutes_ago(conn):
    jid = _running(conn, "session_summary", {"session_id": 1}, minutes_ago=5)
    lock = jobs.take_worker_lock()
    try:
        assert lock is not None
        assert jobs.recover_stale(conn, None) == 1
    finally:
        lock.close()
    assert _status(conn, jid) == ("pending", jobs.ORPHAN_ERROR)


def test_with_another_worker_about_only_old_jobs_come_back(conn):
    recent = _running(conn, "session_summary", {"session_id": 1}, minutes_ago=5)
    old = _running(conn, "session_summary", {"session_id": 2}, minutes_ago=180)
    held = jobs.take_worker_lock()
    try:
        assert jobs.take_worker_lock() is None  # a second worker doesn't get the lock
        assert jobs.recover_stale(conn, 120) == 1
    finally:
        held.close()
    assert _status(conn, recent)[0] == "running"
    assert _status(conn, old)[0] == "pending"


def test_a_job_that_keeps_stopping_the_worker_fails(conn):
    jid = _running(conn, "session_summary", {"session_id": 1}, attempts=3)
    assert jobs.recover_stale(conn, None) == 1
    assert _status(conn, jid)[0] == "failed"


def test_an_orphan_whose_work_is_queued_again_is_closed_not_duplicated(conn):
    orphan = _running(conn, "session_summary", {"session_id": 1})
    again = jobs.enqueue(conn, "session_summary", {"session_id": 1})  # the same work, queued since
    assert again != orphan
    assert jobs.recover_stale(conn, None) == 1  # no unique-index error
    status, error = _status(conn, orphan)
    assert status == "failed" and error.endswith("a newer copy is queued")
    assert _status(conn, again)[0] == "pending"
