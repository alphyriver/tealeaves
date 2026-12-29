"""Tiny conversations (#89): sessions too short to be worth a model call.

A session with fewer messages than analysis.summary_min_messages gets no summary, unless one of its messages asks a
question or names a day or a time, which may hold a plan or a promise. It keeps every count and mood score; only
the model call is saved. Pages count such sessions as skipped, not as waiting.
"""
from __future__ import annotations

from .. import config as cfg

# A question mark, a day, or a time: "?", "tmr", "sat", "3pm", "7:30", "明天", "星期六" and the like. No quotes, so it can
# sit inside the SQL below.
KEEP_RE = (r"[?？]|\m(today|tonight|tmr|tmrw|tomorrow|mon|tues?|wed|thur?s?|fri|sat|sun|monday|tuesday|wednesday|"
           r"thursday|friday|saturday|sunday|weekend|next week)\M|\d{1,2}[:.]\d{2}|\d{1,2} ?(am|pm)\M|"
           r"今天|明天|后天|星期|周末|礼拜|点钟")


def min_messages(c) -> int:
    """The setting, or 1 (summarise everything) when unset or nonsense."""
    try:
        return max(1, int(c.get("analysis.summary_min_messages") or 1))
    except (TypeError, ValueError):
        return 1


def skipped_sql(c, alias: str = "s") -> str:
    """A SQL condition, true for a session that gets no summary. The minimum is a whole number, so it can be
    written into the SQL."""
    n = min_messages(c)
    if n <= 1:
        return "false"
    return (f"({alias}.message_count < {n} AND NOT EXISTS (SELECT 1 FROM messages km WHERE km.chat_id = {alias}.chat_id"
            f" AND km.sent_at BETWEEN {alias}.started_at AND {alias}.ended_at AND km.body ~* '{KEEP_RE}'))")


def has_text_sql(c, alias: str = "s") -> str:
    """A SQL condition, true for a session with text in what a summary reads of it: all of it, or the start and the end of
    a very long one (sessions.ends). One of photos or voice messages alone gives a model nothing to read, so it gets no
    summary (#599)."""
    messages = (f"FROM messages tm WHERE tm.chat_id = {alias}.chat_id AND coalesce(tm.media_type, '') <> 'service'"
                f" AND tm.sent_at BETWEEN {alias}.started_at AND {alias}.ended_at")
    anywhere, limit = f"EXISTS (SELECT 1 {messages} AND tm.body <> '')", cfg.whole(c, "analysis.max_session_messages")
    if limit < 2:
        return anywhere
    start, end = (f"(SELECT tm.body {messages} ORDER BY tm.sent_at {way}, tm.id {way} LIMIT {limit // 2})" for way in ("ASC", "DESC"))
    return (f"({anywhere} AND ({alias}.message_count <= {limit}"
            f" OR EXISTS (SELECT 1 FROM ({start} UNION ALL {end}) read WHERE read.body <> '')))")


def to_read_sql(c, alias: str = "s") -> str:
    """A SQL condition, true for a session that gets a summary once its turn comes, when its person's are made at all:
    it isn't skipped and has text in it."""
    return f"(NOT {skipped_sql(c, alias)} AND {has_text_sql(c, alias)})"


def need_none(short: int, no_text: int) -> str:
    """How many sessions get no summary, in words: "2 short ones and 1 without text need none", or "" when there are none."""
    said = ([f"{short:,} short one{'s' if short != 1 else ''}"] if short else []) + ([f"{no_text:,} without text"] if no_text else [])
    return f"{' and '.join(said)} need{'s' if short + no_text == 1 else ''} none" if said else ""


WANTED = """FROM sessions s JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE ch.kind = 'direct' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND NOT p.excluded
              AND p.forgotten_at IS NULL AND (p.tracked OR NOT %s)"""

DEFAULT_SECONDS = 13.0  # a summary's time on the old model, when no call has been timed yet


def effect(conn, c, n: int | None = None) -> dict:
    """What a minimum of n (the setting when None) skips among the conversations that get summaries, and the model
    time that saves, from the average time of the summaries made so far."""
    n = min_messages(c) if n is None else n
    probe = {"analysis.summary_min_messages": n}
    tracked_only = bool(c.get("analysis.tracked_only_llm", True))
    total, skipped = conn.execute(
        f"SELECT count(*), count(*) FILTER (WHERE {skipped_sql(probe)}) {WANTED}", (tracked_only,)).fetchone()
    seconds = conn.execute(
        """SELECT avg(seconds) FROM llm_usage WHERE job_type = 'session_summary' AND seconds IS NOT NULL""").fetchone()[0]
    each = float(seconds) if seconds is not None else DEFAULT_SECONDS
    return {"min": n, "total": total, "skipped": skipped, "seconds_each": round(each, 1),
            "hours_saved": round(skipped * each / 3600, 1)}


SUGGESTED = 4  # the issue's suggestion, used to show what raising the setting would save


def effect_words(conn, c) -> str:
    """One line for the Settings page: what the setting skips now, or what the suggested minimum would skip."""
    now = min_messages(c)
    e = effect(conn, c, now if now > 1 else SUGGESTED)
    if not e["total"]:
        return "No conversations to summarise yet."
    what = (f"{e['skipped']:,} of {e['total']:,} conversations get no summary"
            f", about {e['hours_saved']:g} hours of model time at {e['seconds_each']:g} s each")
    return f"Now: {what}." if now > 1 else f"At {SUGGESTED} messages, {what.replace('get no', 'would get no')}."
