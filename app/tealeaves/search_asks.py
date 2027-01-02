"""What the search model makes of what was typed on the Search page (#295). The model is asked by the worker, as the web app has no key for
the gateway.

The web app writes the words to a row of search_asks and notifies the worker with the row's id alone, as every role of the database can read
a notification. A thread of the worker's own (watch) asks the search model, which has to be on your network each time, and puts the vector
in place of the words. The web app waits WAIT seconds for it (wait), and the page asks again after that (search.js). The row goes as
it is read. One that nobody reads goes after KEPT seconds (clear_old, in the worker and in the web app), an account's with its sign-out,
and all with a Forget or a deleted chat (search_history.clear_all).

What was typed is in no log, error, job or address. An ask that fails for any reason is answered with nothing, and the search by words
stands on its own. Connected apps have no part in this (mcp_server/). The worker runs this module, so it has nothing of the search itself
(search.py): the page looks at what was typed (api/pages/search.py).
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid

from . import config as cfg, db, embedding, jobs, logs, passage_vectors, search_history
from .llm import LLM

log = logging.getLogger(__name__)
CHANNEL = "search_asks"
WAIT = 1.5      # seconds that a search waits for the model before its page comes without it
AT_ONCE = 8     # searches that wait like that. A thread of the web app goes with each, and pages need those too
LOOK = 0.02     # seconds until the next look at the row, and each time longer than before, up to LOOK_AT_MOST
LOOK_AT_MOST = 0.1
PATIENCE = 30   # seconds that the model gets, as loading one can take a while. The page stops asking by then (search.js)
KEPT = 55       # seconds. With the time until the next look it is a minute at most
IDLE = 5        # seconds after which the worker looks by itself, for rows to delete and a notification that was lost
AGAIN = 5       # seconds until it connects again after an error

WAITING = object()  # the worker hasn't answered yet
GONE = object()     # the row isn't there: a Forget, a deleted chat or a sign-out took it, or it was read, too old or another account's


def clear_old(conn) -> float | None:
    """Delete what is there for KEPT seconds. In how many seconds the next one is due, or None when there is none. It doesn't wait
    for a Forget, which takes them too."""
    conn.execute("""DELETE FROM search_asks WHERE id IN (
                        SELECT id FROM search_asks WHERE asked_at < clock_timestamp() - make_interval(secs => %s) FOR UPDATE SKIP LOCKED)""", (KEPT,))
    return conn.execute("SELECT %s - extract(epoch FROM clock_timestamp() - min(asked_at))::float8 FROM search_asks", (KEPT,)).fetchone()[0]


# ---------------------------------------------------------------- in the web app

def ask(typed: str, account_id: int | None) -> str | None:
    """Ask the worker about a search and return the row's id. None where that can bring nothing: no search model that may be asked, no worker,
    nothing indexed yet, or a Forget under way."""
    with db.tx() as conn:
        clear_old(conn)
        # first, so that a Forget that begins now finds the row to delete
        if not search_history.may_keep(conn) or not passage_vectors.on(conn, cfg.Config.load(conn)) or not jobs.worker_runs(conn) \
                or not passage_vectors.any_of(conn, embedding.current(conn)):
            return None
        made = str(conn.execute("INSERT INTO search_asks (account_id, typed) VALUES (%s, %s) RETURNING id",
                                (account_id, search_history.plain(typed))).fetchone()[0])
        conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, made))
    clear_in_time()
    return made


_clears = threading.Lock()


def clear_in_time() -> None:
    """Have a thread of the web app delete each row in its time, also while the worker is busy or stopped. One is enough, and it ends once there
    is no row left."""
    if _clears.acquire(blocking=False):
        threading.Thread(target=_clear, daemon=True, name="searches").start()


def _clear() -> None:
    while True:
        if (due := _due()) is not None:
            time.sleep(max(due, 0.1))
            continue
        _clears.release()
        if _due() is None or not _clears.acquire(blocking=False):  # one may have come just before the release
            return


def _due() -> float | None:
    try:
        with db.connect(autocommit=True) as conn:
            return clear_old(conn)
    except Exception as e:  # the database restarting, say
        log.warning("could not delete old searches by meaning: %s", logs.what(e))
        return AGAIN


def _is_one(made: str) -> bool:
    try:
        return bool(uuid.UUID(made))
    except ValueError:
        return False


def read(conn, made: str, account_id: int | None):
    """(the model's id, the vector) for the account that asked, and the row is gone. WAITING while there is no answer, None where the
    model gave none, and GONE where there is no such row."""
    if not _is_one(made):
        return GONE
    mine = "id = %s AND account_id IS NOT DISTINCT FROM %s"
    row = conn.execute(f"DELETE FROM search_asks WHERE {mine} AND answered_at IS NOT NULL RETURNING embedding_model_id, vector::text",
                       (made, account_id)).fetchone()
    if row:
        return (row[0], json.loads(row[1])) if row[1] else None
    return WAITING if conn.execute(f"SELECT 1 FROM search_asks WHERE {mine}", (made, account_id)).fetchone() else GONE


def waits(conn, made: str, account_id: int | None) -> bool:
    """Whether the account asked this and has no answer yet. It leaves the row as it is."""
    return _is_one(made) and conn.execute("SELECT EXISTS (SELECT 1 FROM search_asks WHERE id = %s AND account_id IS NOT DISTINCT FROM %s AND answered_at IS NULL)",
                                          (made, account_id)).fetchone()[0]


_waiting = threading.BoundedSemaphore(AT_ONCE)


def wait(made: str, account_id: int | None, until: float):
    """read(), until there is an answer or the time is over. No connection is held between two looks. WAITING at once where AT_ONCE
    others wait: the page asks again (search.js)."""
    if not _waiting.acquire(blocking=False):
        return WAITING
    try:
        return _wait(made, account_id, until)
    finally:
        _waiting.release()


def _wait(made: str, account_id: int | None, until: float):
    pause = LOOK
    while True:
        with db.connect(autocommit=True) as conn:
            answer = read(conn, made, account_id)
        if answer is not WAITING or (left := until - time.monotonic()) <= 0:
            return answer
        time.sleep(min(pause, left))
        pause = min(pause * 1.5, LOOK_AT_MOST)


# ---------------------------------------------------------------- in the worker

def watch(stop: threading.Event) -> None:
    """The worker's thread for this. It has a connection of its own and never waits for a job, and no error ends it."""
    while not stop.is_set():
        try:
            with db.connect(autocommit=True) as conn:
                conn.execute(f"LISTEN {CHANNEL}")
                while not stop.is_set():
                    answer_all(conn)
                    for _ in conn.notifies(timeout=IDLE, stop_after=1):
                        pass
        except Exception as e:  # the database restarting, say
            log.warning("could not look for searches by meaning: %s", logs.what(e))
            stop.wait(AGAIN)


def answer_all(conn) -> None:
    """Answer every search that waits, and delete what nobody read. conn commits each statement by itself."""
    clear_old(conn)
    for (made,) in conn.execute("""SELECT id FROM search_asks WHERE answered_at IS NULL AND asked_at > clock_timestamp() - make_interval(secs => %s)
                                   ORDER BY asked_at""", (PATIENCE,)).fetchall():
        try:
            model, vector = _ask_model(made)
        except Exception as e:  # its kind only: an error can quote what was typed
            log.warning("a search went without its meaning: %s", logs.what(e))
            model = vector = None
        conn.execute("""UPDATE search_asks SET answered_at = clock_timestamp(), typed = NULL, embedding_model_id = %s, vector = %s::halfvec(1024)
                        WHERE id = %s AND answered_at IS NULL AND asked_at > clock_timestamp() - make_interval(secs => %s)""",
                     (model, json.dumps(vector) if vector else None, made, KEPT))
        clear_old(conn)  # the next ones have waited meanwhile


def _ask_model(made) -> tuple[int | None, list[float] | None]:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if not passage_vectors.on(conn, c):
            return None, None
        llm = LLM(c, conn)
        llm.timeout = llm.http.timeout = PATIENCE
        try:
            llm.embed_on_your_network()  # before the words are read. embed() asks again
            row = conn.execute("""SELECT typed FROM search_asks WHERE id = %s AND answered_at IS NULL
                                  AND asked_at > clock_timestamp() - make_interval(secs => %s)""", (made, PATIENCE)).fetchone()
            conn.commit()
            if row is None:  # a Forget took it, or no page waits for it any more
                return None, None
            model, (vector,) = embedding.vectors(conn, llm, [row[0]])
            return (model, vector) if passage_vectors.whole(vector) else (None, None)
        finally:
            llm.http.close()
