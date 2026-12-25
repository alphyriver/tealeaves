"""What failures put in the container log (#212): the error's class and where it happened, never its message, which
can carry data (a database error's DETAIL quotes the row). The whole message stays in jobs.last_error.
Needs DATABASE_URL for the worker test (see conftest.py)."""
import logging
import os
import threading

import pytest

MARKER = "Example Person 4417"  # stands for data an exception's message might carry


class Detailed(Exception):
    sqlstate = "23505"


def test_what_names_the_class_and_the_sqlstate_only():
    from tealeaves import logs
    assert logs.what(ValueError(MARKER)) == "ValueError"
    assert logs.what(Detailed(f'duplicate key value: Key (name)=({MARKER})')) == "Detailed (23505)"


def test_where_gives_the_frames_without_the_message():
    from tealeaves import logs
    try:
        raise ValueError(MARKER)
    except ValueError as e:
        frames = logs.where(e)
    assert "test_where_gives_the_frames_without_the_message" in frames
    assert MARKER not in frames


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_a_failed_job_logs_its_kind_and_keeps_the_message_in_the_database(conn, monkeypatch, caplog):
    from tealeaves import jobs, worker

    def boom(conn, c, job_id, scope):
        raise Detailed(f"Key (name)=({MARKER}) already exists")

    monkeypatch.setitem(worker.CPU_HANDLERS, "metrics_push", boom)  # not a recorded job: no model servers asked
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    with caplog.at_level(logging.INFO):
        worker.loop("cpu", threading.Event(), once=True)
    conn.commit()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert f"metrics_push job {jid} failed" in logged and "Detailed (23505)" in logged
    assert MARKER not in logged
    last_error = conn.execute("SELECT last_error FROM jobs WHERE id = %s", (jid,)).fetchone()[0]
    assert MARKER in last_error
