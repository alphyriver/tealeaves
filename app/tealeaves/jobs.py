"""Job queue in Postgres, claimed with SELECT ... FOR UPDATE SKIP LOCKED.

Two queues: cpu (stats, metrics push) and gpu (classifier, embeddings, LLM). The worker runs one job at a
time per queue, so the GPU never loads two large models at once. A job's dedupe_key collapses duplicates
while it is pending.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

GPU_TYPES = {"classify", "session_summary", "open_loops", "topics", "person_labels", "self_profile",
             "embed_sessions", "ask"}


def queue_for(job_type: str) -> str:
    return "gpu" if job_type in GPU_TYPES else "cpu"


def dedupe_key(job_type: str, scope: dict) -> str:
    return job_type + "|" + json.dumps(scope, sort_keys=True, default=str)


def enqueue(conn, job_type: str, scope: dict | None = None, priority: int = 100,
            delay_seconds: int = 0) -> int | None:
    scope = scope or {}
    key = dedupe_key(job_type, scope)
    run_after = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    row = conn.execute(
        """INSERT INTO jobs (queue, type, scope, dedupe_key, priority, run_after)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (dedupe_key) WHERE status IN ('pending', 'awaiting_approval', 'waiting_budget')
           DO UPDATE SET priority = LEAST(jobs.priority, EXCLUDED.priority)
           RETURNING id""",
        (queue_for(job_type), job_type, Jsonb(scope), key, priority, run_after),
    ).fetchone()
    return row[0] if row else None


# Jobs that run a language model. Outside analysis.llm_hours they wait; classification still runs.
MODEL_TYPES = GPU_TYPES - {"classify"}


def claim(conn, queue: str, leave: tuple[str, ...] = ()):
    """The next pending job on a queue, marked running. Job types in leave stay pending."""
    row = conn.execute(
        """UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = now()
           WHERE id = (
               SELECT id FROM jobs WHERE queue = %s AND status = 'pending' AND run_after <= now()
                 AND NOT (type = ANY(%s))
               ORDER BY priority, id FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING id, type, scope, attempts""",
        (queue, list(leave)),
    ).fetchone()
    conn.commit()
    return row


def finish(conn, job_id: int, status: str = "done", error: str | None = None) -> None:
    conn.execute(
        "UPDATE jobs SET status = %s, finished_at = now(), last_error = %s WHERE id = %s",
        (status, error, job_id),
    )


def wait_for_model(conn, job_id: int, error: str, seconds: int) -> None:
    """Back to pending for a model server that isn't answering: the try doesn't count."""
    conn.execute(
        """UPDATE jobs SET status = 'pending', attempts = greatest(attempts - 1, 0), last_error = %s,
                  run_after = now() + make_interval(secs => %s) WHERE id = %s""", (error[:4000], seconds, job_id))


def fail(conn, job_id: int, attempts: int, error: str, max_attempts: int = 3) -> None:
    if attempts >= max_attempts:
        finish(conn, job_id, "failed", error[:4000])
    else:
        conn.execute(
            """UPDATE jobs SET status = 'pending', last_error = %s,
                      run_after = now() + make_interval(secs => %s) WHERE id = %s""",
            (error[:4000], 60 * attempts * attempts, job_id),
        )


def pending_counts(conn) -> dict[str, int]:
    rows = conn.execute(
        "SELECT queue, count(*) FROM jobs WHERE status IN ('pending', 'running') GROUP BY queue"
    ).fetchall()
    out = {"cpu": 0, "gpu": 0}
    out.update({q: n for q, n in rows})
    return out


def recover_stale(conn, minutes: int = 120) -> None:
    """Jobs left running by a crashed worker go back to pending."""
    conn.execute(
        """UPDATE jobs SET status = 'pending' WHERE status = 'running'
           AND started_at < now() - make_interval(mins => %s)""",
        (minutes,),
    )
