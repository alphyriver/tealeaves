"""What is kept of a model call that failed (#568): the kind of error in the app's own words, with the HTTP status.

The gateway's and the model server's own text can quote the prompt, which holds names and messages. So it is read once,
for the kind, and never kept: not in a run's result, a job's last_error or a log line. All the words are here, as the
Models page looks for those about the search model (ABOUT_SEARCH).

Text that was stored before 0.13.0 goes when a person is forgotten or a chat is deleted (clear_stored).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from . import config as cfg, logs

MODEL, SEARCH_MODEL = "the model", "the search model"

WORDS = {
    "missing": "'s server doesn't have it",
    "down": "'s server isn't answering",
    "slow": " didn't answer in time",
    "memory": "'s server ran out of memory",
    "room": " ran out of room for the request and its answer",
    "key": "'s server refused the key",
    "limit": "'s server refused the request because of a limit",
    "refused": "'s server refused the request, and its own log says why",
    "error": "'s server had an error, and its own log says why",
}
ODD_ANSWER = " answered, but not as a model server does"

# How the error of a job starts that stopped at the search model, for Postgres; the second and third are from before #568
# and embedding.vectors.
ABOUT_SEARCH = rf"{SEARCH_MODEL}|embeddings [0-9]|the embedding model "

# How model servers word that they don't have a model: Ollama and llama-server's router "not found", vLLM "does not
# exist", and others OpenAI's code. Any of these can also be about something else, so LLM._missing looks further.
NO_MODEL = re.compile(r"model .{1,200}? not found|model .{1,200}? does not exist|model_not_found", re.I)
# How LiteLLM words a model server it can't reach, in the body of its 500.
_UNREACHABLE = ("apiconnectionerror", "connection refused", "connecterror", "connect error", "cannot connect",
                "name or service not known", "timed out", "timeout")
# How model servers and the gateway word a prompt that is longer than the window, in the body of a 400, 413 or 500.
TOO_LONG = ("context size", "context_size", "context length", "context_length", "context window", "contextwindow",
            "prompt is too long")
_NO_MEMORY = re.compile(r"out of memory|outofmemory|more system memory|insufficient memory|(failed|unable) to allocate", re.I)


def unreachable(status: int, text: str) -> bool:
    return status in (502, 503, 504) or (status == 500 and any(w in text.lower() for w in _UNREACHABLE))


def gave_up(status: int, text: str) -> bool:
    """Whether the gateway's answer says it stopped waiting: LiteLLM's 408, a proxy's 504, or a 500 that says so."""
    return status in (408, 504) or (status == 500 and ("timed out" in text.lower() or "timeout" in text.lower()))


def kind(status: int, text: str = "") -> str:
    """The kind of error, a key of WORDS. The status goes first, as the text can quote a prompt with any words in it."""
    if status in (401, 403):
        return "key"
    if status == 429:
        return "limit"
    if status == 404 or (status in (400, 500) and NO_MODEL.search(text)):
        return "missing"
    if status == 500 and _NO_MEMORY.search(text):  # before the rest: LiteLLM can word it as a lost connection
        return "memory"
    if status == 500 and any(w in text.lower() for w in TOO_LONG):
        return "room"
    if gave_up(status, text):
        return "slow"
    if unreachable(status, text):
        return "down"
    return "error" if status >= 500 else "refused"


def words(status: int, text: str = "", model: str = MODEL) -> str:
    """What to keep of an answer that is an error. text is only read for its kind."""
    return f"{model}{WORDS[kind(status, text)]} (gateway said {status})"


def told(e: BaseException, asks_model: bool) -> str:
    """The message of the error that ended a job, as it is kept. In a job that asks a model only the app's own errors keep
    theirs: a database error, say, can quote the answer that was being stored."""
    if asks_model and type(e).__module__.partition(".")[0] != __name__.partition(".")[0]:
        return f"the job stopped on an error in the app: {logs.what(e)}"
    return logs.clean_addresses(str(e))


TRACE = "Where it was raised:"  # on a line of its own: a job's error with more lines and without this one is an older one


def trace(e: BaseException) -> str:
    """The frames and the class of an error and of those behind it, the last one raised at the end, without any message."""
    parts: list[str] = []
    seen: set[int] = set()
    at: BaseException | None = e
    while at is not None and id(at) not in seen:
        seen.add(id(at))
        parts.append(f"{logs.where(at)}\n{logs.what(at)}")
        at = at.__cause__ or (None if at.__suppress_context__ else at.__context__)
    return f"{TRACE}\n" + "\nand then:\n".join(reversed(parts))[-1500:]


# ---------------------------------------------------------------- what was stored before

SINCE = "own_error_words_since"  # in app state: when a worker first ran that keeps no text but the app's own
CLEARED = "an error whose text was deleted, as it could quote a chat"
COPY = "; a newer copy is queued"  # what jobs.py adds, and models.py looks for
_BEFORE = re.compile(r"\b(LiteLLM|embeddings) (\d{3}): ")
_OWN = re.compile(rf"({MODEL}|{SEARCH_MODEL})({'|'.join(map(re.escape, WORDS.values()))}) \(gateway said \d{{3}}\)")


def note_start(conn) -> None:
    """The worker writes every run and job error, so what it stores from its first start on is in the app's own words."""
    if cfg.get_state(conn, SINCE) is None:
        cfg.set_state(conn, SINCE, datetime.now(timezone.utc).isoformat())


def _cleared(text: str) -> str:
    """A stored error in the app's own words, by its status where it has one."""
    if _OWN.fullmatch(text) or text == CLEARED:
        return text
    if text.startswith("The embedding model "):  # embedding.vectors, whose first line is the app's own
        return text.splitlines()[0]
    m = _BEFORE.search(text)
    return words(int(m[2]), model=SEARCH_MODEL if m[1] == "embeddings" else MODEL) if m else CLEARED


def clear_stored(conn) -> None:
    """Replace the error text stored before #568, for a Forget or a chat's delete: of every run and job, as one that names
    nobody can quote anyone. One that is running is left alone: its end writes its error anew."""
    for job_id, old in conn.execute(
            """SELECT id, last_error FROM jobs WHERE status <> 'running' AND strpos(last_error, %s) = 0
                 AND (strpos(last_error, E'\\n') > 0 OR length(last_error) >= 3900) ORDER BY id FOR UPDATE""",
            (f"\n{TRACE}\n",)).fetchall():
        new = _cleared(old) + (COPY if old.endswith(COPY) else "")
        conn.execute("UPDATE jobs SET last_error = %s WHERE id = %s", (new, job_id))
    for run_id, result in conn.execute(
            """SELECT id, result FROM analysis_runs WHERE status <> 'running' AND result ?| ARRAY['error', 'errors', 'check_error']
                 AND started_at < coalesce(%s::timestamptz, 'infinity') ORDER BY id FOR UPDATE""",
            (cfg.get_state(conn, SINCE),)).fetchall():
        new = {k: [_cleared(str(x)) for x in v] if k == "errors" and isinstance(v, list)
               else _cleared(str(v)) if k in ("error", "errors", "check_error") else v for k, v in result.items()}
        if new != result:
            conn.execute("UPDATE analysis_runs SET result = %s WHERE id = %s", (Jsonb(new), run_id))
