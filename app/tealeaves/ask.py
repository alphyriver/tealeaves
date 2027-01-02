"""Questions about your chats (#68): what you asked, with its filters, and where its answer stands.

Asking queues an `ask` job on the GPU queue, ahead of the background model jobs (PRIORITY); the job (analysis.llm_jobs.job_ask)
finds the conversation summaries closest to the question and has a model answer from them. The answer is a finding of kind
'answer'. Your own model answers. Only an install that says it has none (cfg.reader_left_out) can set questions to the outside
model (#8), which then gets them as it gets every job's text: on the privacy level chosen, past its checks, and after your OK. A question
isn't taken while the embedding model, which reads it, isn't on your network (#408).
"""
from __future__ import annotations

import re
import time
from datetime import date

from . import config as cfg
from . import eligible, embedding, jobs, logs, models, outside_key
from .analysis.sessions import SESSION_MESSAGES, SUMMARY_READ
from .llm import embed_alias
from .privacy import gate, outbound
from .runs import short_model

MAX_QUESTION = 500     # characters in a question
FIRST_ROWS = 8         # questions listed under the form before "See all"
MESSAGES = 50          # messages to a page of one conversation
PRIORITY = 25          # ahead of summaries (40), topics (60) and the other background model jobs: someone is waiting


# What a question's job waits for besides its turn, by the job's status; Delete takes such a job too.
HELD = {"awaiting_approval": "approval", "waiting_gate": "checks", "waiting_budget": "budget"}

NOT_SAVED = {  # by models.no_answers
    "model": "Questions need a language model of your own, and none is set up, so this one wasn't saved.",
    "route": "Questions aren't set to the outside model, and you have no large one of your own, so this one wasn't saved.",
    "checks": "The privacy checks of a question need a large model of your own, so this one wasn't saved.",
    "search": "Questions need the search model, and none is set up, so this one wasn't saved."}


class QuestionError(ValueError):
    """A question that can't be asked as written; the message says what to change."""


def _day(value: str | date | None, what: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise QuestionError(f"The {what} date isn't a date. Pick it again.") from None


def ask(conn, question: str, person_id: str | int | None = None, date_from: str | date | None = None,
        date_to: str | date | None = None) -> int:
    """Store a question and queue its job. Returns the question's id. Raises QuestionError for a question that is
    empty or too long, a person who can't be asked about, dates out of order, or an embedding model that isn't on your
    network."""
    c = cfg.Config.load(conn)
    if why := models.no_answers(conn, c):
        raise QuestionError(NOT_SAVED[why])
    if gate.embedding_refused(conn, c):
        raise QuestionError("Questions can't be answered now, so this one wasn't saved. The notice below says why.")
    text = " ".join((question or "").split())
    if not text:
        raise QuestionError("Type a question first.")
    if len(text) > MAX_QUESTION:
        raise QuestionError(f"Keep the question under {MAX_QUESTION} characters; it is {len(text):,}.")
    pid = None
    if person_id not in (None, ""):
        try:
            pid = int(person_id)
        except (TypeError, ValueError):
            raise QuestionError("Pick the person again.") from None
        row = conn.execute("SELECT excluded OR forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()
        if row is None or row[0]:
            raise QuestionError("That person is kept out or forgotten, so their conversations can't be asked about.")
    start, end = _day(date_from, "from"), _day(date_to, "to")
    if start and end and start > end:
        raise QuestionError("The from date is after the to date. Swap them, or leave one empty.")
    qid = conn.execute(
        """INSERT INTO questions (question, person_id, date_from, date_to) VALUES (%s, %s, %s, %s) RETURNING id""",
        (text, pid, start, end)).fetchone()[0]
    job_id = jobs.enqueue(conn, "ask", {"question_id": qid}, priority=PRIORITY)
    conn.execute("UPDATE questions SET job_id = %s WHERE id = %s", (job_id, qid))
    return qid


_SELECT = """SELECT q.id, q.question, q.person_id, p.display_name, q.date_from, q.date_to, q.asked_at,
                    j.status, j.last_error, j.attempts, f.payload, f.model, f.prompt_version, f.run_id, f.created_at,
                    f.input_ref, q.read_session_ids, q.job_id, f.route
             FROM questions q LEFT JOIN persons p ON p.id = q.person_id
             LEFT JOIN jobs j ON j.id = q.job_id LEFT JOIN findings f ON f.id = q.finding_id"""


def _row(r) -> dict:
    (qid, text, pid, name, start, end, asked, job_status, error, attempts, payload, model, version, run_id,
     answered, ref, read, job_id, route) = r
    if payload is not None:
        state = "answered"
    elif job_status in ("pending", "running"):
        state = "waiting" if job_status == "pending" else "answering"
    elif job_status in HELD:
        state = "approval" if HELD[job_status] == "approval" else "waiting"
    else:
        state = "failed"  # the job failed, or is gone without an answer
    return {"id": qid, "question": text, "person_id": pid, "person": name, "date_from": start, "date_to": end,
            "asked": asked, "state": state, "held": HELD.get(job_status) if state != "answered" else None,
            "declined": state == "failed" and outbound.declined("ask", error), "outside": route == "outside", "error": logs.clean_addresses(error) if error and state == "failed" else None, "attempts": attempts,
            "answer": (payload or {}).get("answer"), "cited": (payload or {}).get("cited", []),
            "model": model, "prompt_version": version, "run_id": run_id, "answered": answered,
            "fit": (ref or {}).get("fit", {}), "read": list(read or []), "job_id": job_id,
            "summary_ids": (ref or {}).get("summary_ids"), "outdated": 0, "unindexed": 0}


def get(conn, qid: int) -> dict | None:
    row = conn.execute(_SELECT + " WHERE q.id = %s", (qid,)).fetchone()
    if row is None:
        return None
    q = _row(row)
    q["made_by"] = outside_key.sent_to(conn, q["job_id"]) if q["outside"] else ""
    q["outdated"], q["unindexed"] = outdated(conn, embed_alias(cfg.Config.load(conn)), q["read"], q["summary_ids"])
    return q


def outdated(conn, alias: str, read: list[int], summary_ids: list[int] | None) -> tuple[int, int]:
    """How many of the conversations an answer read have had their summary written again since (#278), by another
    reader model or prompt, or after an edit. The page shows only current summaries, never the earlier text, so it
    says how many differ. Then how many of those have no vector yet, so that asking again wouldn't find them until
    the worker has indexed them. (0, 0) for an answer saved before the summaries it read were recorded."""
    if not read or not summary_ids:
        return 0, 0
    return conn.execute(
        f"""SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (
                  SELECT 1 FROM embeddings e WHERE e.scope = 'session' AND e.model = %s AND e.finding_id = f.id
                    AND e.embedding_model_id IS NOT DISTINCT FROM {embedding.CURRENT}))
             FROM findings f WHERE f.kind = 'summary' AND f.superseded_by IS NULL
              AND f.session_id = ANY(%s) AND NOT f.id = ANY(%s)""", (alias, read, summary_ids)).fetchone()


SLOW, KEPT = 0.1, 60   # a count for the Ask page that took this many seconds is kept for so many
_kept: dict[str, tuple[float, tuple[int, int, int]]] = {}  # by search model: until when, and the count


def coverage(conn, alias: str) -> tuple[int, int, int]:
    """(conversations a question can reach, those with a summary, all there are), without those of a chat or person kept out.
    A summary is reachable once the embedding model in place (alias, and the model behind it) has made a vector from it.
    With 75,000 conversations it takes a tenth of a second, so a count as slow as that is kept for a minute."""
    began = time.monotonic()
    if alias in _kept and began < _kept[alias][0]:
        return _kept[alias][1]
    found = conn.execute(
        f"""SELECT count(e.id), count(f.id), count(*)
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           LEFT JOIN embeddings e ON e.scope = 'session' AND e.ref_id = s.id AND e.model = %s
                AND e.finding_id = f.id AND e.embedding_model_id IS NOT DISTINCT FROM {embedding.CURRENT}
           WHERE {eligible.CONVERSATION}""", (alias,)).fetchone()
    _kept.pop(alias, None)
    if (now := time.monotonic()) - began > SLOW:
        _kept[alias] = now + KEPT, found
    return found


# A question's person and dates, for a query that names the conversation s and its chat ch.
FILTERS = """(%(pid)s::bigint IS NULL OR ch.counterpart_person_id = %(pid)s OR EXISTS (
                      SELECT 1 FROM chat_members cm WHERE cm.chat_id = ch.id AND cm.person_id = %(pid)s))
                 AND (%(start)s::date IS NULL OR s.started_at >= %(start)s::date::timestamp AT TIME ZONE %(tz)s)
                 AND (%(end)s::date IS NULL OR s.started_at < (%(end)s::date + 1)::timestamp AT TIME ZONE %(tz)s)"""


def allowed(conn, person_id: int | None, start, end, tz: str) -> dict[str, int]:
    """How many conversations a question's filters allow, for its page: those with a summary, which it can read, and those
    without, such as every group's. Those of a chat or person kept out are in neither."""
    summarised, without = conn.execute(
        f"""SELECT count(f.id), count(*) - count(f.id)
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           WHERE {eligible.CONVERSATION} AND {FILTERS}""",
        {"pid": person_id, "start": start, "end": end, "tz": tz}).fetchone()
    return {"summarised": summarised, "without": without}


def not_indexed(conn, alias: str, model: int, person_id: int | None, start, end, tz: str) -> int:
    """How many summarised conversations a question's filters allow that it can't find yet, because this embedding
    model hasn't made a vector from their summary."""
    return conn.execute(
        f"""SELECT count(*) FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND {eligible.CONVERSATION} AND {FILTERS}
             AND NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.scope = 'session' AND e.ref_id = s.id
                               AND e.model = %(alias)s AND e.finding_id = f.id AND e.embedding_model_id = %(model)s)""",
        {"alias": alias, "model": model, "pid": person_id, "start": start, "end": end, "tz": tz}).fetchone()[0]


def recent(conn, limit: int = FIRST_ROWS, offset: int = 0) -> list[dict]:
    return [_row(r) for r in conn.execute(_SELECT + " ORDER BY q.asked_at DESC, q.id DESC LIMIT %s OFFSET %s",
                                          (limit, offset))]


def count(conn) -> int:
    return conn.execute("SELECT count(*) FROM questions").fetchone()[0]


def jobs_ahead(conn, job_id: int | None) -> int:
    """Jobs on the GPU queue that run before this one: running ones, and pending ones ahead of it in the queue."""
    if job_id is None:
        return 0
    return conn.execute(
        """SELECT count(*) FROM jobs o, jobs j WHERE j.id = %s AND o.queue = 'gpu' AND o.id <> j.id
             AND (o.status = 'running' OR (o.status = 'pending' AND (o.priority, o.id) < (j.priority, j.id)))""",
        (job_id,)).fetchone()[0]


def slow_gateway(conn, job_id: int | None) -> bool:
    """Whether a question that waits was put back because the model gateway took too long to answer, or didn't say where the model runs (jobs.wait_for_gateway)."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM jobs WHERE id = %s AND status = 'pending' AND progress ? 'gateway_tries')",
                        (job_id,)).fetchone()[0]


def still_asked(conn, qid: int) -> bool:
    """Whether a question is still there. It stays until the transaction ends, so a Delete waits for what its job stores or sends."""
    return conn.execute("SELECT 1 FROM questions WHERE id = %s FOR KEY SHARE", (qid,)).fetchone() is not None


def request_held(conn, job_id: int | None) -> int | None:
    """The request of a question's job that waits for your OK."""
    row = conn.execute("SELECT id FROM outbound_pending WHERE job_id = %s AND status = 'pending' ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
    return row and row[0]


def delete(conn, qid: int) -> bool:
    """Delete a question with its answer and, if it hasn't run yet, its job. Returns whether it existed."""
    return bool(_delete(conn, "WHERE id = %s", (qid,)))


def delete_all(conn) -> int:
    return _delete(conn, "", ())


def forget_sessions(conn, session_ids: list[int]) -> int:
    """Delete the questions whose answers read any of these conversations, for a forgotten person or a deleted
    chat: an answer can repeat what those conversations said. Returns how many went."""
    if not session_ids:
        return 0
    return _delete(conn, "WHERE read_session_ids && %s::bigint[]", (list(session_ids),))


def forget_person(conn, pid: int, session_ids: list[int]) -> int:
    """Delete the questions about a forgotten person, and those whose answers read their conversations."""
    return _delete(conn, "WHERE person_id = %s OR read_session_ids && %s::bigint[]", (pid, list(session_ids)))


def _delete(conn, where: str, params: tuple) -> int:
    rows = conn.execute(f"DELETE FROM questions {where} RETURNING id, finding_id", params).fetchall()
    findings = [f for _q, f in rows if f is not None]
    keys = [jobs.dedupe_key("ask", {"question_id": q}) for q, _f in rows]  # every job it had: it is asked again when a summary changes
    asked = [r[0] for r in conn.execute("SELECT id FROM jobs WHERE dedupe_key = ANY(%s)", (keys,))] if keys else []
    if findings:
        conn.execute("DELETE FROM findings WHERE id = ANY(%s) AND kind = 'answer'", (findings,))
    if asked:  # with what was held or kept of its request (#8), also of one that runs now or ran
        for table in ("outbound_pending", "outside_answers"):
            conn.execute(f"DELETE FROM {table} WHERE job_id = ANY(%s)", (asked,))
        conn.execute("DELETE FROM jobs WHERE id = ANY(%s) AND status = ANY(%s)", (asked, ["pending", "failed", *HELD]))
    return len(rows)


# ---------------------------------------------------------------- the conversations an answer cites

def without_references(answer: str, days: dict[str, date], said: str) -> str:
    """The answer with a day in place of each reference that only the model was given (#587): days has each one, such as S3,
    with the day of its conversation. The day is in brackets, which reads well wherever the reference stood and in any
    language. One that is also in said, the question and what the model read, stays: there it is something else, such as a
    phone."""
    def alone(ref: str) -> str:
        return rf"(?<![A-Za-z0-9]){ref}(?![A-Za-z0-9])"

    days = {ref: day for ref, day in days.items() if not re.search(alone(ref), said, re.IGNORECASE)}
    if not days:
        return answer

    def day(m: re.Match) -> str:
        before = answer[:m.start()]
        inside = any(before.count(a) > before.count(b) for a, b in ("()", "[]"))   # of brackets the model wrote itself
        return f"{days[m[0].upper()]:%-d %B %Y}" if inside else f"({days[m[0].upper()]:%-d %B %Y})"
    return re.sub(alone(f"(?:{'|'.join(days)})"), day, answer, flags=re.IGNORECASE)


def conversations(conn, session_ids: list[int]) -> dict[int, dict]:
    """What a page shows of each conversation: when it started, who it was with, its message count and current
    summary. Conversations rebuilt or deleted since are missing from the result."""
    if not session_ids:
        return {}
    rows = conn.execute(
        f"""SELECT s.id, s.started_at, s.message_count, coalesce(p.display_name, ch.title, 'a chat'), ch.kind,
                  ch.counterpart_person_id, f.payload, {SUMMARY_READ}, ch.id,
                  CASE WHEN f.route = 'local' THEN r.reader_model END, f.route
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id AND ch.deleted_at IS NULL
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           LEFT JOIN analysis_runs r ON r.id = f.run_id
           WHERE s.id = ANY(%s)""", (list(session_ids),)).fetchall()
    return {sid: {"id": sid, "started": started, "messages": n, "who": who, "group": kind != "direct",
                  "person_id": pid, "chat_id": chat, "summary": (payload or {}).get("summary"),
                  "read": read if payload else None, "model": short_model(model),
                  "route": route}
            for sid, started, n, who, kind, pid, payload, read, chat, model, route in rows}


# One chat's conversations; none while the chat, or the person a one-to-one chat is with, is left out of analysis (eligible).
IN_CHAT = f"""FROM sessions s JOIN chats ch ON ch.id = s.chat_id
              LEFT JOIN persons p ON p.id = ch.counterpart_person_id
              WHERE s.chat_id = %s AND {eligible.CONVERSATION}"""


def count_in_chat(conn, chat_id: int) -> int:
    return conn.execute("SELECT count(*) " + IN_CHAT, (chat_id,)).fetchone()[0]


def in_chat(conn, chat_id: int, limit: int, offset: int = 0) -> list[dict]:
    """Some of one chat's conversations, newest first (#450). Only these rows are read."""
    rows = conn.execute(
        f"""SELECT o.id, o.started_at, o.message_count, f.payload->>'summary'
            FROM (SELECT s.id, s.started_at, s.message_count {IN_CHAT}
                  ORDER BY s.started_at DESC, s.id DESC LIMIT %s OFFSET %s) o
            LEFT JOIN findings f ON f.session_id = o.id AND f.kind = 'summary' AND f.superseded_by IS NULL
            ORDER BY o.started_at DESC, o.id DESC""", (chat_id, limit, offset)).fetchall()
    return [{"id": sid, "started": started, "messages": n, "summary": summary} for sid, started, n, summary in rows]


def conversation(conn, session_id: int, page: int, per_page: int = MESSAGES, message: int | None = None) -> dict | None:
    """One conversation with a page of its messages, oldest first, or the page that message is on; None if it no longer
    exists."""
    info = conversations(conn, [session_id]).get(session_id)
    if info is None:
        return None
    base = SESSION_MESSAGES
    total = conn.execute("SELECT count(*) " + base, (session_id,)).fetchone()[0]
    pages = max(1, -(-total // per_page))
    if message:
        before = conn.execute("SELECT count(*) " + base + " AND (m.sent_at, m.id) < (SELECT sent_at, id FROM messages WHERE id = %s)",
                              (session_id, message)).fetchone()[0]
        page = before // per_page + 1
    page = min(max(page, 1), pages)
    rows = conn.execute(
        "SELECT m.sent_at, m.is_me, p.display_name, m.body, m.media_type, m.id " + base +
        " ORDER BY m.sent_at, m.id LIMIT %s OFFSET %s", (session_id, per_page, (page - 1) * per_page)).fetchall()
    return {**info, "total": total, "page": page, "pages": pages, "first": (page - 1) * per_page + 1 if total else 0,
            "last": min(page * per_page, total),
            "lines": [{"at": at, "me": me, "who": name, "text": body, "media": media, "id": mid}
                      for at, me, name, body, media, mid in rows]}
