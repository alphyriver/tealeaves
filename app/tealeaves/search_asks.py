"""What the search model makes of what was typed on the Search page (#295). The model is asked by the worker, as the web app has no key for
the gateway.

The web app writes the words to a row of search_asks and notifies the worker with the row's id alone, as every role of the database can read
a notification. A thread of the worker's own (watch) asks the search model, which has to be on your network each time, and puts the vector
in place of the words. The web app waits WAIT seconds for it (wait), and the page asks again after that (search.js). The row goes as
it is read. One that nobody reads goes after KEPT seconds, and all go with a Forget or a deleted chat (search_history.clear_all).

What was typed is in no log, error, job or address. An ask that fails for any reason is answered with nothing, and the search by words
stands on its own. Connected apps have no part in this (mcp_server/).
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid

from . import config as cfg, db, embedding, jobs, logs, passage_vectors, search, search_history
from .llm import LLM

log = logging.getLogger(__name__)
CHANNEL = "search_asks"
WAIT = 1.5      # seconds that a search waits for the model before its page comes without it
LOOK = 0.02     # seconds between two looks at the row
PATIENCE = 30   # seconds that the model gets, as loading one can take a while. The page stops asking by then (search.js)
KEPT = 60       # seconds
IDLE = 5        # seconds after which the worker looks by itself, for rows to delete and a notification that was lost
AGAIN = 5       # seconds until it connects again after an error

WAITING = object()  # the worker hasn't answered yet


# ---------------------------------------------------------------- in the web app

def ask(typed: str, account_id: int | None) -> str | None:
    """Ask the worker about a search and return the row's id. None where that can bring nothing: a phrase in quotes or no word, no search model that
    may be asked, no worker, nothing indexed yet, or a Forget under way."""
    if search.has_phrase(typed) or not search.has_words(typed):
        return None
    with db.tx() as conn:
        # first, so that a Forget that begins now finds the row to delete
        if not search_history.may_keep(conn) or not passage_vectors.on(conn, cfg.Config.load(conn)) or not jobs.worker_runs(conn) \
                or not passage_vectors.any_of(conn, embedding.current(conn)):
            return None
        made = str(conn.execute("INSERT INTO search_asks (account_id, typed) VALUES (%s, %s) RETURNING id",
                                (account_id, search_history.plain(typed[:search.LONGEST]))).fetchone()[0])
        conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, made))
    return made


def _is_one(made: str) -> bool:
    try:
        return bool(uuid.UUID(made))
    except ValueError:
        return False


def read(conn, made: str, account_id: int | None):
    """(the model's id, the vector) for the account that asked, and the row is gone. WAITING while there is no answer, None where none comes."""
    if not _is_one(made):
        return None
    mine = "id = %s AND account_id IS NOT DISTINCT FROM %s"
    row = conn.execute(f"DELETE FROM search_asks WHERE {mine} AND answered_at IS NOT NULL RETURNING embedding_model_id, vector::text",
                       (made, account_id)).fetchone()
    if row:
        return (row[0], json.loads(row[1])) if row[1] else None
    return WAITING if conn.execute(f"SELECT 1 FROM search_asks WHERE {mine}", (made, account_id)).fetchone() else None


def waits(conn, made: str, account_id: int | None) -> bool:
    """Whether the account asked this and has no answer yet. It leaves the row as it is."""
    return _is_one(made) and conn.execute("SELECT EXISTS (SELECT 1 FROM search_asks WHERE id = %s AND account_id IS NOT DISTINCT FROM %s AND answered_at IS NULL)",
                                          (made, account_id)).fetchone()[0]


def wait(made: str, account_id: int | None, until: float):
    """read(), until there is an answer or the time is over."""
    with db.connect(autocommit=True) as conn:
        while (answer := read(conn, made, account_id)) is WAITING and time.monotonic() < until:
            time.sleep(LOOK)
    return answer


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
    conn.execute("DELETE FROM search_asks WHERE asked_at < clock_timestamp() - make_interval(secs => %s)", (KEPT,))
    for (made,) in conn.execute("""SELECT id FROM search_asks WHERE answered_at IS NULL AND asked_at > clock_timestamp() - make_interval(secs => %s)
                                   ORDER BY asked_at""", (PATIENCE,)).fetchall():
        try:
            model, vector = _ask_model(made)
        except Exception as e:  # its kind only: an error can quote what was typed
            log.warning("a search went without its meaning: %s", logs.what(e))
            model = vector = None
        conn.execute("""UPDATE search_asks SET answered_at = clock_timestamp(), typed = NULL, embedding_model_id = %s, vector = %s::halfvec(1024)
                        WHERE id = %s AND answered_at IS NULL""", (model, json.dumps(vector) if vector else None, made))


def _ask_model(made) -> tuple[int | None, list[float] | None]:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if not passage_vectors.on(conn, c):
            return None, None
        llm = LLM(c, conn)
        llm.timeout = llm.http.timeout = PATIENCE
        try:
            llm.embed_on_your_network()  # before the words are read. embed() asks again
            row = conn.execute("SELECT typed FROM search_asks WHERE id = %s AND answered_at IS NULL", (made,)).fetchone()
            conn.commit()
            if row is None:  # a Forget took it, say
                return None, None
            model, (vector,) = embedding.vectors(conn, llm, [row[0]])
            return (model, vector) if passage_vectors.whole(vector) else (None, None)
        finally:
            llm.http.close()
