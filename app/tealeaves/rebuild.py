"""Settings that redo work: when model jobs may run, and how much rewriting a change costs.

- analysis.llm_hours ("01:00-07:00", or unset for any time): outside it the worker leaves model jobs waiting.
- analysis.own_model_reads (names or stand_ins): switching rewrites every summary.
- analysis.session_gap_hours: a new gap regroups every chat into conversations; the ones that change get new
  summaries.

Another model behind your own model's name rewrites only what you ask for (model_switch.py). The settings page shows the
estimates here before you confirm.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time

from . import config as cfg
from . import jobs

FALLBACK_SECONDS = 13.0  # one summary on the reference GPU, when there aren't enough recent runs to measure
CHATS_PER_JOB = 200


def parse_hours(window: str | None) -> tuple[time, time] | None:
    """"01:00-07:00" -> (01:00, 07:00); None for unset or anything unreadable."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", window.strip() if isinstance(window, str) else "")  # YAML reads 22:00 as a number
    if not m or int(m[1]) > 23 or int(m[3]) > 23 or int(m[2]) > 59 or int(m[4]) > 59:
        return None
    return time(int(m[1]), int(m[2])), time(int(m[3]), int(m[4]))


def in_llm_hours(c, now: datetime | None = None) -> bool:
    """Whether model jobs may run now. A window like 22:00-06:00 runs over midnight."""
    hours = parse_hours(c.get("analysis.llm_hours"))
    if hours is None:
        return True
    start, end = hours
    t = (now or datetime.now(cfg.tz(c))).time()
    return start <= t < end if start < end else (t >= start or t < end)


def seconds_per_summary(conn, by: tuple[str, str | None] | None = None) -> float | None:
    """The usual time between two local summaries, from the last 200; FALLBACK_SECONDS with fewer than 10. by: only those
    of this model (its name and revision), and None with fewer."""
    model = """AND run_id IN (SELECT id FROM analysis_runs WHERE reader_model = %(name)s
                                AND (reader_revision = %(revision)s) IS NOT FALSE)""" if by else ""
    gaps = [g for (g,) in conn.execute(
        f"""SELECT extract(epoch FROM at - lag(at) OVER (ORDER BY at)) FROM (
               SELECT at FROM llm_usage WHERE job_type = 'session_summary' AND route = 'local' {model}
               ORDER BY at DESC LIMIT 200) recent""", {"name": by[0], "revision": by[1]} if by else None).fetchall()
        if g is not None and 0 < g < 600]
    if len(gaps) < 10:
        return None if by else FALLBACK_SECONDS
    gaps.sort()
    return float(gaps[len(gaps) // 2])


def how_long(seconds: float) -> str:
    """Rough words for a duration: "about 15 hours", "about 40 minutes", "a few minutes"."""
    if seconds < 5 * 60:
        return "a few minutes"
    if seconds < 90 * 60:
        return f"about {round(seconds / 60 / 5) * 5 or 5} minutes"
    hours = round(seconds / 3600)
    return f"about {hours} hour{'s' if hours != 1 else ''}"


SUMMARY_CHATS = """
    SELECT ch.id FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
    WHERE ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.excluded AND ch.deleted_at IS NULL
      AND NOT p.excluded AND p.forgotten_at IS NULL AND (p.tracked OR NOT %(tracked_only)s)"""


def summaries_now(conn, c) -> int:
    """Conversations in the chats that get summaries: what switching what your own model reads rewrites."""
    return conn.execute(
        f"SELECT count(*) FROM sessions WHERE chat_id IN ({SUMMARY_CHATS})",
        {"tracked_only": bool(c.get("analysis.tracked_only_llm", True))}).fetchone()[0]


def conversations_with_gap(conn, c, hours: float) -> tuple[int, int]:
    """(conversations in every chat, those in chats that get summaries) if the gap were this many hours."""
    row = conn.execute(
        f"""WITH m AS (
                SELECT chat_id, sent_at - lag(sent_at) OVER (PARTITION BY chat_id ORDER BY sent_at, id) AS pause
                FROM messages WHERE coalesce(media_type, '') <> 'service')
            SELECT count(*), count(*) FILTER (WHERE chat_id IN ({SUMMARY_CHATS}))
            FROM m WHERE pause IS NULL OR pause > make_interval(secs => %(secs)s)""",
        {"tracked_only": bool(c.get("analysis.tracked_only_llm", True)), "secs": hours * 3600}).fetchone()
    return int(row[0]), int(row[1])


def regroup_all(conn) -> int:
    """Queue every chat to be grouped into conversations again; changed ones get new summaries. Returns the
    number of chats."""
    ids = [r[0] for r in conn.execute("SELECT id FROM chats WHERE deleted_at IS NULL ORDER BY id").fetchall()]
    for i in range(0, len(ids), CHATS_PER_JOB):
        jobs.enqueue(conn, "post_import", {"chat_ids": ids[i:i + CHATS_PER_JOB], "reason": "gap"}, priority=35)
    return len(ids)


# In app state from a switch to real names until no summary from stand-ins is left to write again (#464): {"chats": {id:
# how the last summary job went}}. A job that runs while your own model isn't known to be on your network finds nothing to
# do, so the queue alone can't tell.
NAMES_WAIT_KEY = "summaries_from_names_wait"
AWAY, TRIED, SETTLED = "away", "tried", "settled"  # it couldn't write from names; it began to; nothing is left for it


def after_reads(conn, c) -> int | None:
    """After a change of what your own model reads: resummarise_all, and the number of chats. None when it is to read names
    but isn't known to be on your network: nothing would be written again now, so the worker does it once it is."""
    from .privacy import gate

    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{NAMES_WAIT_KEY}",))
    if c.get("analysis.own_model_reads") != "stand_ins":
        cfg.set_state(conn, NAMES_WAIT_KEY, {"chats": {}})
        if not gate.reader_on_network(c):
            return None
    return resummarise_all(conn, c)


def note_read(conn, chat_id: int, how: str) -> None:
    """The summary job's part, while a switch to real names isn't finished: how it went for this chat."""
    conn.execute("UPDATE settings SET value = jsonb_set(value, ARRAY['chats', %s], to_jsonb(%s::text)) WHERE key = %s",
                 (str(chat_id), how, f"state.{NAMES_WAIT_KEY}"))


def write_from_names(conn, c) -> int:
    """The worker's part, once a minute after a switch to real names, while your own model is on your network (by
    reader_on_network, as the jobs go by it too): queue the chats that still have a summary from stand-ins. Not those with
    a job already, nor those whose job wrote what it could or failed: what is left there waits for their next import.
    With none left, the switch is finished. Returns the number of chats queued."""
    from .analysis import llm_jobs, tiny
    from .privacy import gate

    note = cfg.get_state(conn, NAMES_WAIT_KEY)
    if note is None or not gate.reader_on_network(c):
        return 0
    left = conn.execute(
        f"""SELECT s.chat_id,
                   (SELECT j.status FROM jobs j WHERE j.type = 'session_summary' AND j.scope->>'chat_id' = s.chat_id::text
                    ORDER BY j.status IN ('done', 'failed'), j.id DESC LIMIT 1)
            FROM sessions s JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
            WHERE f.model = %(from_stand_ins)s AND s.chat_id IN ({SUMMARY_CHATS}) AND NOT {tiny.skipped_sql(c)}
            GROUP BY s.chat_id ORDER BY s.chat_id""",
        {"from_stand_ins": llm_jobs.from_stand_ins(c.get("analysis.models.local") or "local-reader"),
         "tracked_only": bool(c.get("analysis.tracked_only_llm", True))}).fetchall()
    how = {chat_id: note["chats"].get(str(chat_id)) for chat_id, _job in left}
    left = [(chat_id, job) for chat_id, job in left
            if how[chat_id] != SETTLED and not (how[chat_id] == TRIED and job in ("failed", None))]
    if not left:
        conn.execute("DELETE FROM settings WHERE key = %s AND value = %s", (f"state.{NAMES_WAIT_KEY}", json.dumps(note)))
        return 0
    again = [chat_id for chat_id, job in left if job in ("done", "failed", None)]
    _queue_summaries(conn, again)
    return len(again)


def resummarise_all(conn, c) -> int:
    """Queue a summary job for every chat that gets summaries. Summaries written the other way no longer match,
    so each one is written again. Returns the number of chats."""
    ids = [r[0] for r in conn.execute(SUMMARY_CHATS + " ORDER BY ch.id",
                                      {"tracked_only": bool(c.get("analysis.tracked_only_llm", True))}).fetchall()]
    _queue_summaries(conn, ids)
    return len(ids)


def _queue_summaries(conn, chat_ids: list[int]) -> None:
    for rank, chat_id in enumerate(chat_ids):
        jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=45 + min(rank, 40))
