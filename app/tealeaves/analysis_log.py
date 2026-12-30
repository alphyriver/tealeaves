"""The analysis log (#9), on the page called Findings: a question, what you expect to find, the run it is about
and, later, what you found.

Writing the expectation before looking is the cheap version of preregistration: the log keeps the question and
the expectation as they were saved, with the time, and takes the finding afterwards. Only the finding can be
changed later, and the entry shows when it was last written. Entries are stored in the database (analysis_log), so
they are backed up with the rest, and the dashboards' role can't read them.
"""
from __future__ import annotations

from datetime import datetime

QUESTION_MAX = 300
EXPECTATION_MAX = 2000
FINDING_MAX = 4000
COLUMNS = "id, question, expectation, run_id, finding, created_at, found_at"


class LogError(ValueError):
    """An entry that can't be saved: a blank question or expectation, or a run that doesn't exist."""


def _line(value: str | None) -> str:
    return " ".join((value or "").split())


def _paragraphs(value: str | None) -> str:
    return (value or "").replace("\r\n", "\n").strip()


def _run(conn, run_id: int | None) -> int | None:
    if run_id is None:
        return None
    if conn.execute("SELECT 1 FROM analysis_runs WHERE id = %s", (run_id,)).fetchone() is None:
        raise LogError(f"There is no run {run_id}.")
    return run_id


def add(conn, question: str | None, expectation: str | None, run_id: int | None = None) -> int:
    """Save a new entry and return its id."""
    question, expectation = _line(question), _paragraphs(expectation)
    if not question or not expectation:
        raise LogError("Write the question and what you expect before saving: the expectation comes before "
                       "the finding.")
    if len(question) > QUESTION_MAX or len(expectation) > EXPECTATION_MAX:
        raise LogError(f"Keep the question to {QUESTION_MAX} characters and the expectation to "
                       f"{EXPECTATION_MAX:,}.")
    return conn.execute("INSERT INTO analysis_log (question, expectation, run_id) VALUES (%s, %s, %s) RETURNING id",
                        (question, expectation, _run(conn, run_id))).fetchone()[0]


def record_finding(conn, entry_id: int, finding: str | None, run_id: int | None = None) -> bool:
    """Write (or rewrite) what was found, and the run it came from if the entry names none yet. A blank finding
    clears it. False when there is no such entry."""
    finding = _paragraphs(finding)
    if len(finding) > FINDING_MAX:
        raise LogError(f"Keep the finding to {FINDING_MAX:,} characters.")
    row = conn.execute(
        """UPDATE analysis_log SET finding = %s, found_at = CASE WHEN %s = '' THEN NULL ELSE now() END,
                  run_id = coalesce(run_id, %s)
           WHERE id = %s RETURNING id""", (finding or None, finding, _run(conn, run_id), entry_id)).fetchone()
    return row is not None


def delete(conn, entry_id: int) -> bool:
    return conn.execute("DELETE FROM analysis_log WHERE id = %s RETURNING id", (entry_id,)).fetchone() is not None


def _entry(row, tz) -> dict:
    eid, question, expectation, run_id, finding, created, found = row
    return {"id": eid, "question": question, "expectation": expectation, "run_id": run_id, "finding": finding,
            "created": created.astimezone(tz), "found": found.astimezone(tz) if found else None}


def entries(conn, tz, run_id: int | None = None, limit: int | None = None, offset: int = 0) -> list[dict]:
    """Newest first; only those about run_id when it is given. limit None is all of them."""
    where, params = ("WHERE run_id = %s", (run_id,)) if run_id is not None else ("", ())
    return [_entry(r, tz) for r in conn.execute(
        f"SELECT {COLUMNS} FROM analysis_log {where} ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (*params, limit, offset)).fetchall()]


def place(conn, entry_id: int | None) -> int | None:
    """How many entries come before this one, the newest first; None when there is no such entry."""
    row = conn.execute("""SELECT (SELECT count(*) FROM analysis_log b WHERE (b.created_at, b.id) > (e.created_at, e.id))
                          FROM analysis_log e WHERE e.id = %s""", (entry_id,)).fetchone()
    return row and row[0]


def counts(conn) -> dict:
    total, open_ = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE finding IS NULL) FROM analysis_log").fetchone()
    return {"entries": total, "open": open_}


def run_choices(conn, tz, limit: int = 30) -> list[dict]:
    """Finished runs to pick from when writing an entry, pinned ones first, then the newest."""
    from .runs import RUN_KINDS
    out = []
    for rid, kind, pinned, notes, started in conn.execute(
            """SELECT id, kind, pinned, notes, started_at FROM analysis_runs WHERE status = 'done'
               ORDER BY pinned DESC, id DESC LIMIT %s""", (limit,)).fetchall():
        when = started.astimezone(tz).strftime("%-d %b") if isinstance(started, datetime) else ""
        label = f"Run {rid}: {RUN_KINDS.get(kind, kind.replace('_', ' ').capitalize())}, {when}"
        out.append({"id": rid, "label": label + (f" (pinned: {notes})" if pinned and notes else
                                                 " (pinned)" if pinned else "")})
    return out
