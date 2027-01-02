"""Job queue in Postgres, claimed with SELECT ... FOR UPDATE SKIP LOCKED.

Two queues: cpu (stats, metrics push) and gpu (classifier, embeddings, LLM). The worker runs one job at a
time per queue, so the GPU never loads two large models at once. A job's dedupe_key collapses duplicates
while it is pending.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Collection
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from . import logs, model_errors

log = logging.getLogger(__name__)

GPU_TYPES = {"classify", "session_summary", "open_loops", "topics", "person_labels", "self_profile",
             "embed_sessions", "embed_passages", "ask",
             "prepare_for_apps",  # summaries with stand-ins, for the search of connected apps (app_index.py)
             "app_messages_read",  # and messages, where your own model reads them too (app_messages.py)
             # The reviewing model's Checks labels (#176): sent to the reviewing model, but the anonymiser's sweep reads them with the local model
             "check_labels", "check_short", "check_pairs", "check_traits", "check_politeness",
             "model_test"}  # asked for on the Models page (#392)


def queue_for(job_type: str) -> str:
    return "gpu" if job_type in GPU_TYPES else "cpu"


def dedupe_key(job_type: str, scope: dict) -> str:
    return job_type + "|" + json.dumps(scope, sort_keys=True, default=str)


# SQL: the failed jobs (id, type) whose same work (the dedupe key) hasn't been done since, so that they need a look. It goes through all
# jobs once, whatever Postgres knows of them: a search for a later job beside each failed one took minutes with many of them (#735). So
# join nothing to it that is as long as jobs, except by looking up one id at a time.
NOT_REDONE = """SELECT id, type FROM (
                    SELECT max(id) FILTER (WHERE status = 'done') AS done, array_agg(id) FILTER (WHERE status = 'failed') AS ids,
                           array_agg(type) FILTER (WHERE status = 'failed') AS types
                      FROM jobs WHERE EXISTS (SELECT 1 FROM jobs WHERE status = 'failed') GROUP BY dedupe_key) work,
                    unnest(ids, types) AS failed (id, type) WHERE id > coalesce(done, 0)"""


def enqueue(conn, job_type: str, scope: dict | None = None, priority: int = 100,
            delay_seconds: int = 0) -> int:
    """Queue a job, or raise the priority of the same job already waiting. What a waiting job needs of the outside
    model budget is forgotten, since what it would send has changed, and so is which conversations failed before it gave
    way: they are tried again. Returns the job's id either way."""
    scope = scope or {}
    key = dedupe_key(job_type, scope)
    run_after = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    row = conn.execute(
        """INSERT INTO jobs (queue, type, scope, dedupe_key, priority, run_after)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (dedupe_key)
             WHERE status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate')
           DO UPDATE SET priority = LEAST(jobs.priority, EXCLUDED.priority), budget_tokens = NULL,
             progress = jobs.progress - 'failed'
           RETURNING id""",
        (queue_for(job_type), job_type, Jsonb(scope), key, priority, run_after),
    ).fetchone()
    return row[0]


# Jobs that run a language model. Outside analysis.llm_hours they wait, and while the model server is down; classification
# still runs, and so does a model's test, which says what is wrong with it.
MODEL_TYPES = GPU_TYPES - {"classify", "model_test"}
GROUPING = "topics:group"  # for claim's leave: a topics job that only groups stored topics, which asks the search model first
CHAT_TYPES = MODEL_TYPES - {"embed_sessions", "embed_passages", "prepare_for_apps", "app_messages_read"}  # chat calls to the reader model; extra model slots take only these


def claim(conn, queue: str, leave: tuple[str, ...] = ()):
    """The next pending job on a queue, marked running. Job types in leave, and GROUPING if it is there, stay pending. The
    connection holds a lock on it until let_go, or until it is lost, so that no other worker takes it back meanwhile."""
    row = conn.execute(
        f"""UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = now()
           WHERE id = (
               SELECT id FROM jobs WHERE queue = %s AND status = 'pending' AND run_after <= now()
                 AND NOT (type = ANY(%s)) AND NOT (%s AND type = 'topics' AND scope ? 'group')
                 AND NOT ({JOB_LOCK_ID} = ANY(ARRAY({HELD})))
               ORDER BY priority, id FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING id, type, scope, attempts""",
        (queue, list(leave), GROUPING in leave, JOB_LOCK),
    ).fetchone()
    if row:
        conn.execute("SELECT pg_advisory_lock(%s, %s), " + NOTICED, (JOB_LOCK, _lock_id(row[0])))
    conn.commit()
    return row


# While a job runs, the worker's connection holds an advisory lock on it, which Postgres drops with the connection (#511).
JOB_LOCK = 0x7EA70B
JOB_LOCK_ID = "(id %% 2147483648)::int"  # job ids are longer than this kind of lock takes
HELD = """SELECT objid::bigint::int FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 2 AND classid = %s
          AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) AND pid <> pg_backend_pid()"""


# Postgres notices within two minutes that the other end of this connection is gone, and lets go of its locks
NOTICED = """set_config('tcp_keepalives_idle', '60', false), set_config('tcp_keepalives_interval', '10', false),
             set_config('tcp_keepalives_count', '6', false)"""


def _lock_id(job_id: int) -> int:
    return job_id % 2147483648


def let_go(conn, job_id: int) -> None:
    """The job isn't running any more: how it ended is stored."""
    conn.execute("SELECT pg_advisory_unlock(%s, %s)", (JOB_LOCK, _lock_id(job_id)))
    conn.commit()


def still_runs(conn, job_id: int, attempts: int) -> bool:
    """Whether the job is still marked running by the claim that gave these attempts, and not by a later one."""
    return conn.execute("SELECT 1 FROM jobs WHERE id = %s AND status = 'running' AND attempts = %s FOR UPDATE",
                        (job_id, attempts)).fetchone() is not None


def finish(conn, job_id: int, status: str = "done", error: str | None = None) -> None:
    ended = status in ENDED
    conn.execute(
        """UPDATE jobs SET status = %s, finished_at = now(), last_error = %s, progress = CASE WHEN %s THEN NULL ELSE progress END
           WHERE id = %s""",
        (status, logs.clean_addresses(error)[:4000] if error else error, ended, job_id),
    )
    if ended:
        drop_answers(conn)


ENDED = ("done", "failed", "cancelled")


def drop_answers(conn) -> None:
    """Delete the outside model's answers kept for jobs that have ended (#477). The worker does it every minute too, for
    any that a stopped process left."""
    conn.execute("DELETE FROM outside_answers a USING jobs j WHERE j.id = a.job_id AND j.status = ANY(%s)", (list(ENDED),))


def _copy_queued(conn, job_id: int, error: str) -> bool:
    """Close a running job that was to go back in the queue when the same work was queued again meanwhile: two
    waiting copies aren't allowed, and the newer one does the work (#307)."""
    if (copy := _waiting_copy(conn, job_id)) is None:
        return False
    _hand_on(conn, job_id, copy)
    finish(conn, job_id, "done", f"{logs.clean_addresses(error)[:3900]}{model_errors.COPY}")
    return True


def _waiting_copy(conn, job_id: int) -> int | None:
    row = conn.execute(
        """SELECT l.id FROM jobs j JOIN jobs l ON l.dedupe_key = j.dedupe_key AND l.id <> j.id
           WHERE j.id = %s AND l.status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate')
           LIMIT 1""",
        (job_id,)).fetchone()
    return row[0] if row else None


def _hand_on(conn, job_id: int, copy: int) -> None:
    """The newer copy goes on from where this job got: with the outside model's answers so far (#477), what you said to
    its requests, and what was done.
    Not which conversations failed: the work was asked for again, so they are tried again. The answers are moved and not
    copied, so that a Forget at the same moment finds them under either job."""
    conn.execute("""UPDATE outside_answers a SET job_id = %(copy)s WHERE job_id = %(job)s AND NOT EXISTS (
                      SELECT 1 FROM outside_answers b WHERE b.job_id = %(copy)s AND b.key = a.key)""",
                 {"copy": copy, "job": job_id})
    _say_on(conn, job_id, copy)
    conn.execute("""UPDATE jobs l SET progress = j.progress - 'failed' FROM jobs j
                    WHERE l.id = %s AND j.id = %s AND l.progress IS NULL""", (copy, job_id))


def _say_on(conn, job_id: int, copy: int) -> None:
    """What you said to this job's requests holds for the newer copy of its work too: a text that you declined stays declined."""
    conn.execute("UPDATE outbound_pending SET job_id = %s WHERE job_id = %s AND status <> 'pending'", (copy, job_id))


def wait_for_ok(conn, job_id: int, why: str) -> None:
    """Set a job aside until you approve its request. Where a newer copy of its work waits, that one goes on, with the request."""
    if (copy := _waiting_copy(conn, job_id)) is None:
        finish(conn, job_id, "awaiting_approval", why)
        return
    conn.execute("UPDATE outbound_pending SET job_id = %s WHERE job_id = %s AND status = 'pending'", (copy, job_id))
    _copy_queued(conn, job_id, why)


def again(conn, job_id: int, why: str) -> None:
    """Run a job's work again from the start, in its old place, when what it read went away while it ran: not a failed try."""
    job_type, scope, priority = conn.execute("SELECT type, scope, priority FROM jobs WHERE id = %s", (job_id,)).fetchone()
    _hand_on(conn, job_id, enqueue(conn, job_type, scope, priority))
    finish(conn, job_id, "done", f"{why}{model_errors.COPY}")


def hold(conn, job_id: int, status: str, error: str, budget_tokens: int | None = None) -> None:
    """Set a job aside in a waiting status until something else changes: the try doesn't count. budget_tokens: what
    its request needs of the outside model budget, when it waits for that."""
    if _copy_queued(conn, job_id, error):
        return
    conn.execute(
        """UPDATE jobs SET status = %s, attempts = greatest(attempts - 1, 0), finished_at = now(), last_error = %s,
                  budget_tokens = %s WHERE id = %s""", (status, logs.clean_addresses(error)[:4000], budget_tokens, job_id))


def wait_for_model(conn, job_id: int, error: str, seconds: int, gateway_tries: int = 0) -> None:
    """Back to pending for a model server that isn't answering: the try doesn't count. gateway_tries: from wait_for_gateway,
    which the page of a question goes by, so it goes once the job waits for anything else."""
    conn.execute("""UPDATE jobs SET progress = nullif((coalesce(progress, '{}') - 'gateway_tries') || %s, '{}') WHERE id = %s""",
                 (Jsonb({"gateway_tries": gateway_tries} if gateway_tries else {}), job_id))
    if _copy_queued(conn, job_id, error):
        return
    conn.execute(
        """UPDATE jobs SET status = 'pending', attempts = greatest(attempts - 1, 0), last_error = %s,
                  run_after = now() + make_interval(secs => %s) WHERE id = %s""", (logs.clean_addresses(error)[:4000], seconds, job_id))


SLOW_WAITS = 900, 120  # seconds that a job waits at most for a slow gateway: any job, and a question


def wait_for_gateway(conn, job_id: int, error: str, seconds: int, answered: bool) -> None:
    """wait_for_model for a gateway that is there, only slow to say where the model runs. One try can take longer than the
    wait after it, so two or three such jobs would keep the others from ever running. Each wait is twice the one before,
    and the first one again once a model answered (#511)."""
    kind, progress = conn.execute("SELECT type, progress FROM jobs WHERE id = %s", (job_id,)).fetchone()
    tries = 1 if answered else int((progress or {}).get("gateway_tries") or 0) + 1
    wait_for_model(conn, job_id, error, min(seconds * 2 ** min(tries - 1, 10), SLOW_WAITS[kind == "ask"]), tries)


class GaveWay(Exception):
    """A job of many model calls stops between two of them, with everything so far stored, for one that goes first (#429).
    progress: what it needs to know when it carries on."""

    def __init__(self, to: str, progress: dict):
        self.progress = progress
        what = {"ask": "a question", "embed_sessions": "the search index"}.get(to, "another job")
        super().__init__(f"gave way to {what}, and carries on after it")


INDEX_AFTER = timedelta(minutes=5)  # how long a new summary waits for its indexing at most, while others are written. It
#                                     has the search model loaded this often, and not after each conversation
INDEX_PRIORITY = 30  # then: after questions (25), before summaries (40)


def index_soon(conn) -> None:
    """Put the indexing ahead of the summaries once it has waited INDEX_AFTER: it is queued with the first summary that
    has no vector (#429)."""
    conn.execute("""UPDATE jobs SET priority = %s WHERE type = 'embed_sessions' AND status = 'pending' AND priority > %s
                      AND created_at <= now() - %s""", (INDEX_PRIORITY, INDEX_PRIORITY, INDEX_AFTER))
    conn.commit()


def goes_first(conn, job_id: int, leave: tuple[str, ...]) -> str | None:
    """The type of the question, or of the indexing that is due, that claim() would take before this running job, were it
    waiting; or None. The index by meaning of your messages (#295) and what is prepared for connected apps stop for any job."""
    row = conn.execute(
        """SELECT o.type FROM jobs o, jobs j WHERE j.id = %s AND o.queue = j.queue AND o.status = 'pending'
             AND o.run_after <= now() AND (o.type = 'ask' OR o.type = 'embed_sessions' AND o.created_at <= now() - %s OR j.type IN ('embed_passages', 'prepare_for_apps', 'app_messages_read'))
             AND NOT (o.type = ANY(%s)) AND NOT (%s AND o.type = 'topics' AND o.scope ? 'group')
             AND (o.priority, o.id) < (j.priority, j.id) ORDER BY o.priority, o.id LIMIT 1""",
        (job_id, INDEX_AFTER, list(leave), GROUPING in leave)).fetchone()
    return row[0] if row else None


def others_first(conn, job_id: int) -> bool:
    """Whether claim() would take another job of this queue before this running one, were it waiting."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM jobs o, jobs j WHERE j.id = %s AND o.queue = j.queue AND o.status = 'pending'
             AND o.run_after <= now() AND (o.priority, o.id) < (j.priority, j.id))""", (job_id,)).fetchone()[0]


def give_way(conn, job_id: int, e: GaveWay) -> None:
    """Back to pending at once, in its old place: the try doesn't count."""
    conn.execute("UPDATE jobs SET progress = %s WHERE id = %s", (Jsonb(e.progress), job_id))
    if not _copy_queued(conn, job_id, str(e)):
        conn.execute("""UPDATE jobs SET status = 'pending', attempts = greatest(attempts - 1, 0), last_error = NULL,
                               run_after = now() WHERE id = %s""", (job_id,))


MAX_TRIES = 3  # a job that fails this many times is over


def fail(conn, job_id: int, attempts: int, error: str, max_attempts: int = MAX_TRIES) -> None:
    if attempts >= max_attempts:
        if (copy := _waiting_copy(conn, job_id)) is not None:
            _say_on(conn, job_id, copy)
        finish(conn, job_id, "failed", error)
    elif not _copy_queued(conn, job_id, error):
        conn.execute(
            """UPDATE jobs SET status = 'pending', progress = NULL, last_error = %s,
                      run_after = now() + make_interval(secs => %s) WHERE id = %s""",
            (logs.clean_addresses(error)[:4000], 60 * attempts * attempts, job_id),
        )


def pending_counts(conn) -> dict[str, int]:
    """Jobs waiting or running, per queue: what the tealeaves_jobs_pending metric counts."""
    rows = conn.execute(
        "SELECT queue, count(*) FROM jobs WHERE status IN ('pending', 'running') GROUP BY queue"
    ).fetchall()
    out = {"cpu": 0, "gpu": 0}
    out.update({q: n for q, n in rows})
    return out


# Held by the worker process for as long as it runs (pg_try_advisory_lock). Whoever holds it is the only worker,
# so at its start every job still marked running was left by a process that is gone (#78).
WORKER_LOCK = 0x7EA1EAF5
ORPHAN_ERROR = "the worker stopped during this job"


def take_worker_lock():
    """A connection holding the worker lock, kept open for the life of the process; None if another worker has it."""
    from . import db

    conn = db.connect(autocommit=True)
    if conn.execute("SELECT pg_try_advisory_lock(%s)", (WORKER_LOCK,)).fetchone()[0]:
        return conn
    conn.close()
    return None


def has_worker_lock(lock) -> bool:
    """Whether the connection from take_worker_lock still lives, and the lock with it."""
    if lock is None:
        return False
    try:
        lock.execute("SELECT 1")
        return True
    except Exception:
        lock.close()
        return False


def worker_runs(conn) -> bool:
    """Whether a worker is running now: it holds its lock for as long as it does."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1
                            AND classid = 0 AND objid = %s AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))""",
        (WORKER_LOCK,)).fetchone()[0]


def recover_stale(conn, minutes: int | None = 120, max_attempts: int = MAX_TRIES, mine: Collection[int] = ()) -> int:
    """Jobs left running by a worker that stopped go back to pending; minutes=None takes every running job (the
    caller holds the worker lock). Never one whose worker is still connected and runs it, as after the database dropped only
    the connection with the worker's lock, and none of mine: the jobs of this process, whose threads put them back themselves
    (#511). A job that has had its tries fails instead, so a job that keeps stopping the worker (running out of memory, say) can't loop. One whose work is already queued again
    (the same dedupe key pending or waiting) is closed, since a second pending copy isn't allowed. Returns how many
    were recovered."""
    held = HELD.replace("%s", "%(job_lock)s")
    old = "" if minutes is None else "AND j.started_at < now() - make_interval(mins => %(minutes)s)"
    rows = conn.execute(
        f"""WITH orphan AS (
                SELECT j.id, j.attempts, j.attempts >= %(max)s AS spent,
                       row_number() OVER (PARTITION BY j.dedupe_key ORDER BY j.id) > 1
                       OR EXISTS (SELECT 1 FROM jobs l WHERE l.dedupe_key = j.dedupe_key
                                  AND l.status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate')) AS queued
                FROM jobs j WHERE j.status = 'running' {old} AND NOT ((j.id %% 2147483648)::int = ANY(ARRAY({held})))
                  AND NOT j.id = ANY(%(mine)s))
            UPDATE jobs SET status = CASE WHEN o.spent OR o.queued THEN 'failed' ELSE 'pending' END,
                   finished_at = CASE WHEN o.spent OR o.queued THEN now() END,
                   last_error = %(err)s || CASE WHEN o.queued THEN %(copy)s ELSE '' END,
                   run_after = now()
            FROM orphan o WHERE jobs.id = o.id AND jobs.status = 'running' AND jobs.attempts = o.attempts  -- it may have ended since
            RETURNING jobs.id, jobs.status""",
        {"minutes": minutes, "job_lock": JOB_LOCK, "mine": list(mine), "max": max_attempts, "err": ORPHAN_ERROR, "copy": model_errors.COPY},
    ).fetchall()
    for job_id, status in rows:
        if status == "failed":
            if (copy := _waiting_copy(conn, job_id)) is not None:
                _hand_on(conn, job_id, copy)
            conn.execute("UPDATE jobs SET progress = NULL WHERE id = %s", (job_id,))
    drop_answers(conn)
    return len(rows)


# A one-off job that needs the GPU to itself (training or checking the name model, #78) holds the GPU queue: the
# worker claims no GPU job while the hold stands. It runs out by itself at `until`, so a job that dies can't hold
# the queue for ever; the job pushes `until` on while it works and lets go when it ends. One job holds it at a time:
# each hold has its own id, and only that id pushes it on or lets it go.
GPU_HOLD = "gpu_hold"


def hold_gpu(conn, hold_id: str, by: str, hours: float) -> bool:
    """Hold the GPU queue for hours as hold_id, or push hold_id's hold on. False while another job's hold stands."""
    from . import config as cfg

    until = datetime.now(timezone.utc) + timedelta(hours=hours)
    return cfg.claim_state(conn, GPU_HOLD, {"id": hold_id, "by": by, "until": until.isoformat()})


def release_gpu(conn, hold_id: str | None = None) -> None:
    """Let go of hold_id's hold (any hold when None); another job's hold stays."""
    from . import config as cfg

    cfg.clear_state(conn, GPU_HOLD, hold_id)


def gpu_hold(conn) -> dict | None:
    """{"id", "by": what holds it, "until": when the hold runs out (a datetime)} while the GPU queue is held, else
    None."""
    from . import config as cfg

    raw = cfg.get_state(conn, GPU_HOLD)
    try:
        until = datetime.fromisoformat(raw["until"])
    except (TypeError, KeyError, ValueError):
        return None
    if until <= datetime.now(timezone.utc):
        return None
    return {"id": raw.get("id"), "by": raw.get("by") or "a one-off job", "until": until}


def gpu_running(conn) -> int:
    return conn.execute("SELECT count(*) FROM jobs WHERE queue = 'gpu' AND status = 'running'").fetchone()[0]


PLACE_WAIT = timedelta(hours=1)  # how long a job waits for a model's address that can't be looked up. Then a question
#                                  fails and says so, and a reading goes on without choosing by meaning (#408)
PLACE_TRY = timedelta(minutes=10)  # what one try counts for at most


def waited_for_address(conn, job_id: int) -> bool:
    """Whether this job has waited PLACE_WAIT for a model's address: it is then no container being replaced. The time
    after each such try counts, up to PLACE_TRY, so a night with the server off isn't a wait, and hours in which the
    model may not work don't start it again. A try that ended, as before Try again on Status, begins a wait of its own;
    one held for something else, such as your approval, doesn't."""
    waited, newer = timedelta(), datetime.now(timezone.utc)
    for started, held, reason in conn.execute(
            """SELECT started_at, status = 'held', result->>'reason' FROM analysis_runs
               WHERE job_id = %s AND status <> 'running' ORDER BY id DESC""", (job_id,)):
        if not held:
            break
        if "be looked up from here" in (reason or ""):
            waited += min(newer - started, PLACE_TRY)
        newer = started
    return waited >= PLACE_WAIT


NAMES_WAITS = 3  # how often a job waits for the names service after a text that the service took but didn't answer


def waited_for_names(conn, job_id: int) -> bool:
    """Whether this job has waited NAMES_WAITS times after the names service took a text of its own and didn't answer.
    Such a job runs again only once the service has read another text, so the service is up and this text is too much for
    it. Waits for a service that takes no text at all don't count, and Try again on Status begins anew (#467)."""
    from .privacy.names import NO_ANSWER_RE

    row = conn.execute("SELECT attempts - 1 FROM jobs WHERE id = %s", (job_id,)).fetchone()
    tries = row[0] if row else 0  # the counted ones before this; a command has no job
    waits = 0
    for status, reason in conn.execute("""SELECT status, result->>'reason' FROM analysis_runs
                                          WHERE job_id = %s AND status <> 'running' ORDER BY id DESC""", (job_id,)):
        if status != "held":
            if tries <= 0:
                break
            tries -= 1
        elif NO_ANSWER_RE.search(reason or ""):
            waits += 1
    return waits >= NAMES_WAITS
