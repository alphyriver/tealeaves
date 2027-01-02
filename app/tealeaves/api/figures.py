"""Data for the figures drawn into the reading pages (Person, People, Status).

Every figure here is drawn server-side by the macros in templates/_figures.html: small SVG and CSS, no chart
library. The numbers come from metric_rollups (scope 'person': one direct chat, keyed by the other person),
from the messages themselves where a rollup does not hold them (the time-of-day plot), and from findings.
Each function returns plain dicts and lists, and returns empty data rather than raising when nothing has
been computed yet, so a page renders before the first rollup has run.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .. import config as cfg
from .. import eligible, readiness
from .. import follow_ups as decided
from .. import words as vocab
from ..analysis import tiny
from ..analysis.stats import month_start, week_start


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _rollups(conn, pid: int, period: str, metrics: list[str], since: date | None = None) -> dict:
    """{period_start: {metric: value}} for one person."""
    rows = conn.execute(
        """SELECT period_start, metric, value FROM metric_rollups
           WHERE scope = 'person' AND person_id = %s AND period = %s AND metric = ANY(%s)
             AND (%s::date IS NULL OR period_start >= %s::date)""",
        (pid, period, metrics, since, since)).fetchall()
    out: dict = defaultdict(dict)
    for start, metric, value in rows:
        out[start][metric] = value
    return out


def months_back(today: date, n: int = 12) -> list[date]:
    """The first day of each of the last n months, oldest first, this month last."""
    this = month_start(today)
    return [_add_months(this, -i) for i in range(n - 1, -1, -1)]


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 90:
        return "under a minute" if seconds < 45 else "1 min"
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    if seconds < 36 * 3600:
        h = seconds / 3600
        return f"{h:.1f} h".replace(".0 h", " h") if h < 10 else f"{round(h)} h"
    return f"{round(seconds / 86400)} days"


def spark_points(values: list[float | None], width: int = 64, height: int = 16) -> dict | None:
    """Polyline points for a word-sized line; None where there is too little to draw."""
    vals = [v for v in values if v is not None]
    if len(vals) < 3:
        return None
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    pts = []
    n = len(values)
    for i, v in enumerate(values):
        if v is None:
            continue
        x = 2 + i / (n - 1) * (width - 4)
        y = height - 2 - (v - lo) / span * (height - 4)
        pts.append((round(x, 1), round(y, 1)))
    return {"points": " ".join(f"{x},{y}" for x, y in pts), "end": pts[-1], "width": width, "height": height}


REPLY_MONTHS_APART = 3  # two months closer than this aren't compared: from one month to the next, reply times vary anyway


def person_monthly(conn, pid: int, today: date) -> dict:
    """The last 12 months: messages both ways, their typical reply time, and the sparklines for both. The latest reply
    time is compared with the earliest of these months that has one (reply_since), which the page names, as their
    messages may begin later than a year ago (#601)."""
    months = months_back(today)
    data = _rollups(conn, pid, "month",
                    ["messages.sent", "messages.received", "reply_latency_median.received"], months[0])
    msgs = [(data.get(m, {}).get("messages.sent", 0) + data.get(m, {}).get("messages.received", 0)) for m in months]
    reply = [data.get(m, {}).get("reply_latency_median.received") for m in months]
    known = [i for i, r in enumerate(reply) if r is not None]
    recent_reply = reply[known[-1]] if known else None
    trend = None
    if known and known[-1] - known[0] >= REPLY_MONTHS_APART and reply[known[0]] > 0:
        ratio = recent_reply / reply[known[0]]
        trend = "quicker" if ratio < 0.8 else "slower" if ratio > 1.25 else "about the same"
    return {"msgs_spark": spark_points(msgs) if any(msgs) else None,
            "reply_spark": spark_points(reply), "reply_now": duration(recent_reply), "reply_trend": trend,
            "reply_since": months[known[0]] if trend else None}


def bar_height(value: float, peak: float) -> float:
    """A bar's height in percent on a square-root scale. Chat volume is spiky: on a straight scale one busy week
    flattens every other week to a sliver, while the square root keeps ordinary weeks visible and the order of
    every bar intact. The keys under these figures say so."""
    if value <= 0 or peak <= 0:
        return 0
    return round(math.sqrt(value / peak) * 100, 1)


def years_together(conn, pid: int) -> dict | None:
    """Messages per week (or per month past five years), your side and theirs, for the whole history."""
    weeks = _rollups(conn, pid, "week", ["messages.sent", "messages.received"])
    if not weeks:
        return None
    first, last = min(weeks), max(weeks)
    by_month = (last - first).days > 5 * 365
    buckets: dict = defaultdict(lambda: [0.0, 0.0])
    for start, vals in weeks.items():
        key = month_start(start) if by_month else start
        buckets[key][0] += vals.get("messages.sent", 0)
        buckets[key][1] += vals.get("messages.received", 0)
    keys, d = [], (month_start(first) if by_month else first)
    while d <= last:
        keys.append(d)
        d = _add_months(d, 1) if by_month else d + timedelta(days=7)
    peak = max(max(v) for v in buckets.values()) or 1
    cols = [{"start": k, "up": bar_height(buckets[k][0], peak), "down": bar_height(buckets[k][1], peak)}
            for k in keys]
    span = (keys[-1] - keys[0]).days or 1
    years = [{"label": str(y), "left": round((date(y, 1, 1) - keys[0]).days / span * 100, 1)}
             for y in range(keys[0].year + 1, keys[-1].year + 1)]
    if (date(keys[0].year + 1, 1, 1) - keys[0]).days > span * 0.06:
        years.insert(0, {"label": str(keys[0].year), "left": 0})
    return {"cols": cols, "years": years, "unit": "month" if by_month else "week",
            "first": keys[0], "last": keys[-1], "span": span}


def _on_the_left(left: float, text: str) -> bool:
    """Whether a label sits left of its mark: near the end of the strip, or where the narrowest strip has more room."""
    room = (100 - left) / 100 * EVENT_STRIPS[-1][1]
    return left > 70 or left > 50 and len(text) * EVENT_CHAR_PX + EVENT_PAD_PX > room


def life_events(conn, pid: int, first: date, span_days: int, tz: ZoneInfo) -> list[dict]:
    """Life events about this person or about you, placed along the years strip by their day in your time zone."""
    rows = conn.execute(
        """SELECT at, text FROM annotations
           WHERE kind = 'life_event' AND (person_id = %s OR person_id IS NULL) ORDER BY at""", (pid,)).fetchall()
    out = []
    for at, text in rows:
        at = at.astimezone(tz)
        left = (at.date() - first).days / span_days * 100
        if 0 <= left <= 100:
            out.append({"left": round(left, 1), "text": text, "at": at, "flip": _on_the_left(left, text)})
    for key, strip_px in EVENT_STRIPS:
        for e, lane in zip(out, event_lanes(out, strip_px)):
            e[key] = lane
    return out


# Widths used to keep life event labels apart on the years strip: the narrowest the strip gets at each of the
# stylesheet's screen widths (1440px and up, 761px and up with the menu beside it, a phone), and a generous
# width per character of the italic label.
EVENT_STRIPS = (("lane", 860), ("lane_mid", 460), ("lane_narrow", 280))
EVENT_CHAR_PX = 7.5
EVENT_PAD_PX = 12


def event_lanes(events: list[dict], strip_px: float) -> list[int]:
    """A row for each label on the years strip. Row 0 sits on the strip; a label that would cover another label, or
    a higher label's mark, goes a row up, its own mark running down past the rows below. Where it can, a label also
    takes a row whose mark passes no lower label; when no row allows that, its mark crosses the lower label."""
    placed: list[tuple[float, float, float, int]] = []  # (text from, text to, mark, row), in pixels
    lanes = []
    for e in events:
        x = e["left"] / 100 * strip_px
        w = len(e["text"]) * EVENT_CHAR_PX + EVENT_PAD_PX
        a, b = (x - w, x) if e.get("flip") else (x, x + w)

        def fits(lane: int, strict: bool) -> bool:
            for pa, pb, px, row in placed:
                if row == lane and a < pb and pa < b:          # two labels in one row
                    return False
                if row > lane and a <= px <= b:                # a higher label's mark through this one
                    return False
                if strict and row < lane and pa <= x <= pb:    # this mark through a lower label
                    return False
            return True

        rows = range(len(placed) + 1)
        lane = next((r for r in rows if fits(r, True)), None)
        if lane is None:
            lane = next(r for r in rows if fits(r, False))
        placed.append((a, b, x, lane))
        lanes.append(lane)
    return lanes


def clock(conn, pid: int, tz: ZoneInfo, limit: int = 1400) -> dict | None:
    """When you talk: a sample of the messages, placed by date (x) and time of day (y), in your time zone."""
    total = conn.execute(
        f"""SELECT count(*), min(m.sent_at), max(m.sent_at) FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.YOURS}
             AND coalesce(m.media_type, '') <> 'service'""", (pid,)).fetchone()
    n, first, last = total
    if not n or n < 20:
        return None
    step = max(1, math.ceil(n / limit))
    rows = conn.execute(
        f"""SELECT m.sent_at, m.is_me FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.YOURS}
             AND coalesce(m.media_type, '') <> 'service' AND m.id %% %s = 0
           ORDER BY m.sent_at, m.id""", (pid, step)).fetchall()  # which dot lies over another is always the same
    span = (last - first).total_seconds() or 1
    dots = []
    for sent_at, is_me in rows:
        local = sent_at.astimezone(tz)
        dots.append({"x": round((sent_at - first).total_seconds() / span * 100, 2),
                     "y": round((local.hour + local.minute / 60) / 24 * 100, 2), "me": is_me})
    years = []
    for y in range(first.astimezone(tz).year + 1, last.astimezone(tz).year + 1):
        left = (datetime(y, 1, 1, tzinfo=tz) - first).total_seconds() / span * 100
        years.append({"label": str(y), "left": round(left, 1)})
    return {"dots": dots, "years": years, "sampled": step > 1, "total": n}


def give_and_take(conn, pid: int, today: date) -> list[dict]:
    """The last 12 months, you against them, as rows for mirrored bars."""
    since = months_back(today)[0]
    data = _rollups(conn, pid, "month",
                    ["messages.sent", "messages.received", "words.sent", "words.received", "questions.sent",
                     "questions.received", "sessions", "sessions_started_by_me", "unanswered.sent",
                     "unanswered.received", "reply_latency_median.sent", "reply_latency_median.received"], since)
    if not data:
        return []

    def total(metric):
        return sum(v.get(metric, 0) for v in data.values())

    def median(metric):
        vals = [v[metric] for v in data.values() if v.get(metric) is not None]
        return statistics.median(vals) if vals else None

    sessions, mine = total("sessions"), total("sessions_started_by_me")
    rows = [("Messages", total("messages.sent"), total("messages.received"), "{:,.0f}"),
            ("Words", total("words.sent"), total("words.received"), "words"),
            ("Questions asked", total("questions.sent"), total("questions.received"), "{:,.0f}"),
            ("Conversations started", mine, sessions - mine, "{:,.0f}"),
            ("Had the last word", total("unanswered.sent"), total("unanswered.received"), "{:,.0f}")]
    out = []
    for label, you, them, fmt in rows:
        if not you and not them:
            continue
        peak = max(you, them) or 1
        show = (lambda v: f"{v / 1000:.1f}k" if v >= 10000 else f"{v:,.0f}") if fmt == "words" else fmt.format
        out.append({"label": label, "you": show(you), "them": show(them),
                    "you_w": round(you / peak * 100), "them_w": round(them / peak * 100)})
    you_r, them_r = median("reply_latency_median.sent"), median("reply_latency_median.received")
    if you_r is not None and them_r is not None:
        peak = max(you_r, them_r) or 1
        out.append({"label": "Typical reply time", "you": duration(you_r), "them": duration(them_r),
                    "you_w": round(you_r / peak * 100), "them_w": round(them_r / peak * 100)})
    return out


def topic_months(conn, topics: list[dict], today: date) -> list[dict]:
    """Each topic with a 12-month bar of how many of its conversations fell in each month."""
    months = months_back(today)
    ids = sorted({sid for t in topics for sid in (t.get("session_ids") or [])})
    when = dict(conn.execute("SELECT id, started_at FROM sessions WHERE id = ANY(%s)", (ids,)).fetchall()) if ids else {}
    tz = cfg.tz(cfg.Config.load(conn))  # a conversation's month is the month where you are (#240)
    out = []
    for t in topics:
        counts = defaultdict(int)
        for sid in t.get("session_ids") or []:
            if sid in when:
                counts[month_start(when[sid].astimezone(tz).date())] += 1
        series = [counts.get(m, 0) for m in months]
        peak = max(series) or 1
        out.append({**t, "months": [{"h": round(v / peak * 100), "n": v} for v in series],
                    "recent": sum(series)})
    return out


def session_split(conn, session_ids: list[int]) -> dict:
    """{session_id: (yours, theirs)} message counts."""
    if not session_ids:
        return {}
    rows = conn.execute(
        """SELECT s.id, count(m.id) FILTER (WHERE m.is_me), count(m.id) FILTER (WHERE NOT m.is_me)
           FROM sessions s JOIN messages m ON m.chat_id = s.chat_id
             AND m.sent_at BETWEEN s.started_at AND s.ended_at
           WHERE s.id = ANY(%s) GROUP BY s.id""", (session_ids,)).fetchall()
    return {sid: (a, b) for sid, a, b in rows}


def strips(conn, pids: list[int], today: date, weeks: int = 52, flag: bool = True) -> dict:
    """{person_id: {"weeks": [...], "drift": str | None, "active": int}} for the People register. With flag
    off (you have been quieter with everyone), nobody gets a drift note of their own."""
    if not pids:
        return {}
    starts = [week_start(today) - timedelta(days=7 * i) for i in range(weeks - 1, -1, -1)]
    rows = conn.execute(
        """SELECT person_id, period_start, metric, value FROM metric_rollups
           WHERE scope = 'person' AND period = 'week' AND person_id = ANY(%s) AND period_start >= %s
             AND metric IN ('messages.sent', 'messages.received')""", (pids, starts[0])).fetchall()
    data: dict = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for pid, start, metric, value in rows:
        data[pid][start][0 if metric == "messages.sent" else 1] += value
    out = {}
    for pid in pids:
        per = data.get(pid)
        if not per:
            continue
        peak = max(max(v) for v in per.values()) or 1  # each strip to its own scale: the shape is the point
        cols = [{"up": bar_height(per[s][0], peak) if s in per else 0,
                 "down": bar_height(per[s][1], peak) if s in per else 0} for s in starts]
        weekly = [sum(per[s]) if s in per else 0 for s in starts]
        out[pid] = {"weeks": cols, "drift": drift(weekly) if flag else None,
                    "active": sum(1 for w in weekly if w)}
    return out


def _quiet(weekly: list[float]) -> tuple[float, float] | None:
    """(last two weeks, usual two weeks) when the last two weeks fell far below the pace of the year before."""
    if len(weekly) < 12:
        return None
    before, recent = weekly[:-2], sum(weekly[-2:])
    usual = sum(before) / len(before) * 2
    if usual < 20 or recent >= usual * 0.35:
        return None
    return recent, usual


def drift(weekly: list[float]) -> str | None:
    """A plain note when the last two weeks are far below this person's own pace over the year before."""
    q = _quiet(weekly)
    if q is None:
        return None
    recent, usual = q
    return (f"Quieter than usual: {recent:,.0f} message{'s' if recent != 1 else ''} in the last two weeks, "
            f"against about {round(usual):,} every two weeks over the past year.")


def everyone_quieter(conn, today: date, tz: str, weeks: int = 52) -> str | None:
    """When your last two weeks are far below your overall pace (a trip, a busy fortnight), one note for the
    top of People: then a drop with each person says nothing about them."""
    starts = [week_start(today) - timedelta(days=7 * i) for i in range(weeks - 1, -1, -1)]
    per = defaultdict(float)
    for day, n in conn.execute(
            f"""SELECT (m.sent_at AT TIME ZONE %s)::date, count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
               LEFT JOIN persons p ON p.id = ch.counterpart_person_id
               WHERE m.sent_at >= %s::date::timestamp AT TIME ZONE %s AND {eligible.CONVERSATION} GROUP BY 1""",
            (tz, starts[0], tz)).fetchall():
        per[week_start(day)] += n
    q = _quiet([per.get(s, 0) for s in starts])
    if q is None:
        return None
    recent, usual = q
    return (f"You have been quieter with everyone: {recent:,.0f} message{'s' if recent != 1 else ''} in all your "
            f"chats in the last two weeks, against about {round(usual):,} every two weeks over the past year. "
            "While that lasts, nobody is marked quieter than usual on their own.")


PACE_SUMMARIES = 30  # the time left goes by the pace of at most this many of the newest summaries
PAUSE_SECONDS = 600  # no summary being written for longer than this was a pause


def _pace(conn, models: list[str]) -> float:
    """Summaries an hour while the model works, by the newest ones of the last three hours that this model wrote (#430),
    and 0 until there are two.

    Each has the time it was being written: from when its job started, or saved the summary before it, until it was saved
    itself. Those side by side count once. A pause is time when none was being written, because the model was down, had
    other work or had nothing to do, so nothing is guessed from how far apart they are. A short one counts, as it belongs
    to the work. One being written now slows the pace once it takes longer than they usually do, until it is stuck."""
    written = conn.execute(
        """SELECT extract(epoch FROM now() - began)::float, extract(epoch FROM now() - saved)::float FROM (
               SELECT f.model, f.created_at AS saved, coalesce(
                          lag(f.created_at) OVER (PARTITION BY f.run_id ORDER BY f.created_at, f.id), r.started_at) AS began
               FROM findings f JOIN analysis_runs r ON r.id = f.run_id
               WHERE f.kind = 'summary' AND f.run_id IN (
                   SELECT run_id FROM findings WHERE kind = 'summary' AND created_at > now() - interval '3 hours')) w
           WHERE model = ANY(%s) AND saved > now() - interval '3 hours' ORDER BY saved DESC LIMIT %s""",
        (models, PACE_SUMMARIES + 1)).fetchall()
    if len(written) > PACE_SUMMARIES:  # there are earlier ones: count from when the oldest of these was saved
        start = written.pop()[1]
        written = [(min(began, start), saved) for began, saved in written]
    n = len(written)
    if n < 2:
        return 0.0
    usual = sum(began - saved for began, saved in written) / n
    seconds, upto = 0.0, None  # upto: how long ago the time counted so far ends
    for began, saved in sorted(written, reverse=True):  # the earliest first
        if upto is None or upto - began > PAUSE_SECONDS:
            upto = began
        seconds += max(0.0, upto - saved)
        upto = min(upto, saved)
    being_written = [since for (since,) in conn.execute(
        """SELECT DISTINCT ON (j.id) extract(epoch FROM now() - greatest(r.started_at, (
                      SELECT max(created_at) FROM findings WHERE run_id = r.id AND kind = 'summary')))::float
           FROM jobs j JOIN analysis_runs r ON r.job_id = j.id AND r.started_at >= j.started_at
           WHERE j.type = 'session_summary' AND j.status = 'running' ORDER BY j.id, r.id DESC""")]
    late = min(being_written, default=0.0) - usual  # side by side, one late summary doesn't hold up the others
    if 0 < late <= max(PAUSE_SECONDS, 5 * usual):
        seconds += min(late, upto)  # what is newer than the newest summary: the rest is counted
    return n * 3600 / max(seconds, 0.001)


PROFILES = ("open_loops", "topics", "person_labels")  # the jobs of the last step


def pipeline(conn) -> dict:
    """The steps every import goes through, with how far each has got."""
    msgs, sess = conn.execute("SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM sessions)").fetchone()
    # Moods are scored for messages with text, in the chats you analyse (classifier.classify_pending), so only those
    # count here: a photo or a voice message would leave the step short of its total for good (#430).
    texts, scored = conn.execute(
        """SELECT count(*), count(s.message_id) FROM messages m
           JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
           LEFT JOIN (SELECT DISTINCT message_id FROM message_scores) s ON s.message_id = m.id
           WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'""").fetchone()
    from ..analysis.llm_jobs import current_models
    from ..models import writes

    c = cfg.Config.load(conn)
    model, rated = writes(conn, c, "session_summary"), writes(conn, c, *PROFILES)
    models = current_models(c, "session_summary")
    # done: conversations whose summary is by the model in use now. older: those still showing a summary by an
    # earlier model (after a model change), which stays on the page until it is written again. Those without text or too
    # short get none, so they aren't wanted (#89, #599).
    want, done, older, short, no_text = conn.execute(
        f"""WITH t AS MATERIALIZED (  -- each looked at once, however often it is counted
                SELECT s.id, {tiny.has_text_sql(c)} AS has_text, {tiny.skipped_sql(c)} AS skipped
                FROM sessions s JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
                WHERE ch.kind = 'direct' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND p.tracked AND NOT p.excluded)
           SELECT count(*) FILTER (WHERE has_text AND NOT skipped), count(*) FILTER (WHERE has_text AND NOT skipped AND EXISTS (
                      SELECT 1 FROM findings f WHERE f.session_id = t.id AND f.kind = 'summary'
                        AND f.superseded_by IS NULL AND f.model = ANY(%(models)s))),
                  count(*) FILTER (WHERE has_text AND NOT skipped AND EXISTS (
                      SELECT 1 FROM findings f WHERE f.session_id = t.id AND f.kind = 'summary'
                        AND f.superseded_by IS NULL) AND NOT EXISTS (
                      SELECT 1 FROM findings f WHERE f.session_id = t.id AND f.kind = 'summary'
                        AND f.superseded_by IS NULL AND f.model = ANY(%(models)s))),
                  count(*) FILTER (WHERE has_text AND skipped), count(*) FILTER (WHERE NOT has_text)
           FROM t""", {"models": models}).fetchone()
    tracked, profiled, few_words = _profiles(conn, c)
    pending = dict(conn.execute(
        """SELECT type, count(*) FROM jobs WHERE status IN ('pending', 'running') GROUP BY type""").fetchall())
    running = [t for (t,) in conn.execute("SELECT type FROM jobs WHERE status = 'running'").fetchall()]
    # A pull or upload in progress: what it has stored so far (it records its own totals only when it ends).
    importing = None
    row = conn.execute(
        """SELECT id, source, file_name, chats_total, chats_done FROM imports WHERE status = 'running'
           ORDER BY id DESC LIMIT 1""").fetchone()
    if row:
        arrived = conn.execute("SELECT count(*) FROM messages WHERE import_id = %s", (row[0],)).fetchone()[0]
        importing = {"id": row[0], "what": "Telegram pull" if row[1] == "api" else (row[2] or "upload"),
                     "new": arrived, "chats_total": row[3], "chats_done": row[4]}
    per_hour = _pace(conn, models)
    left = want - done
    summaries = bool(pending.get("session_summary"))
    profiles = tuple(t for t in PROFILES if pending.get(t))
    # What holds the jobs of a step up, while they are (#602): then the step isn't running.
    summaries_held = readiness.readings_wait(conn, c, ("session_summary",)) if model and summaries else ""
    profiles_held = readiness.readings_wait(conn, c, profiles) if rated and profiles else ""
    # Those for the outside model can be set aside meanwhile, for your OK, the budget or the privacy checks.
    aside = {t: status for t, status in conn.execute("SELECT type, status FROM jobs WHERE status = ANY(%s) ORDER BY id DESC",
                                                     (list(readiness.HELD),))}
    if model and not summaries and (why := aside.get("session_summary")):
        summaries_held = f"for {readiness.HELD[why]}"
    if rated and not profiles and (why := next((aside[t] for t in PROFILES if t in aside), None)):
        profiles_held = f"for {readiness.HELD[why]}"
    waits = ""
    if summaries_held and left > 0:
        waits = f"Summaries wait {summaries_held}: {done:,} of {want:,} done."
    elif profiles_held:
        waits = f"Profiles wait {profiles_held}."

    def pct(a, b):
        return 100 if not b else min(100, round(a / b * 100))

    steps = [
        {"name": "Imported", "pct": 100 if msgs else 0,
         "note": (f"Pulling from Telegram: {importing['new']:,} new so far" if importing and importing["what"] ==
                  "Telegram pull" else f"Reading an export: {importing['new']:,} new so far" if importing
                  else f"{msgs:,} messages"),
         "busy": bool(pending.get("post_import")) or importing is not None},
        {"name": "Split into conversations", "pct": 100 if sess or not msgs else 0, "note": f"{sess:,} conversations",
         "busy": bool(pending.get("post_import"))},
        {"name": "Moods scored", "pct": pct(scored, texts),
         "note": ("Every message with text" if scored >= texts else f"{scored:,} of {texts:,} messages with text"
                  + ("; the rest once the import ends" if importing else "")),
         "busy": bool(pending.get("classify"))},
        {"name": "Summarised", "pct": pct(done, want) if model else 0,
         "note": "Needs a large language model" if not model else ((f"{done:,} of {want:,}" if want else "Track someone to start")
                  + (f" by the current model; {older:,} by an earlier model show{'s' if older == 1 else ''} until each is written again"
                     if older else "")
                  + (f"; {none}" if (none := tiny.need_none(short, no_text)) else "")),
         "busy": model and not summaries_held and summaries},
        # Someone with too few words so far gets no profile, as is meant, so the step doesn't wait for theirs once it is
        # its turn.
        {"name": "Profiles", "pct": pct(profiled, tracked if summaries else tracked - few_words) if rated else 0,
         "note": "Needs a large language model" if not rated else ("Waits for summaries" if tracked and summaries
                  else f"{profiled} of {tracked} people" + (f"; {few_words} ha{'s' if few_words == 1 else 've'} too few words so far"
                                                            if few_words else "") if tracked else "Nobody tracked yet"),
         "busy": rated and not profiles_held and bool(profiles)},
    ]
    eta = None
    if pending.get("session_summary") and left > 0 and per_hour > 0:
        hours = left / per_hour
        eta = "under an hour" if hours < 1 else f"about {round(hours)} hour{'s' if round(hours) != 1 else ''}" \
            if hours < 48 else f"about {round(hours / 24)} days"
    return {"steps": steps, "running": running, "importing": importing, "summaries_left": left, "summaries_done": done,
            "summaries_older": older, "summaries_want": want, "eta": eta, "per_hour": per_hour, "waits": waits,
            "profiles_wait": f"Profiles wait {profiles_held}." if profiles_held else ""}


def _profiles(conn, c) -> tuple[int, int, int]:
    """How many people you track with a chat you analyse, how many of them have a profile, and how many of the others wrote
    too little for one: fewer words lately than llm_jobs.job_person_labels asks for."""
    return conn.execute(
        f"""SELECT count(*), count(*) FILTER (WHERE profiled), count(*) FILTER (WHERE NOT profiled AND words < %s) FROM (
                SELECT EXISTS (SELECT 1 FROM findings f WHERE f.person_id = p.id AND f.kind = 'label'
                                 AND f.superseded_by IS NULL) AS profiled,
                       (SELECT coalesce(sum(m.word_count), 0) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                        WHERE m.sender_person_id = p.id AND ch.kind = 'direct' AND {eligible.CHAT}
                          AND m.sent_at >= now() - make_interval(days => %s)) AS words
                FROM persons p WHERE p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL AND EXISTS (
                    SELECT 1 FROM chats ch WHERE ch.counterpart_person_id = p.id AND ch.kind = 'direct' AND {eligible.CHAT})) t""",
        (cfg.whole(c, "analysis.label_min_words"), cfg.whole(c, "analysis.label_window_days"))).fetchone()


def coverage(conn, today: date, months: int = 48, chats: int = 6) -> dict:
    """Month squares for the busiest chats that get summaries: summarised, waiting, or no messages."""
    starts = months_back(today, months)
    top = conn.execute(
        """SELECT ch.id, p.display_name FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.kind = 'direct' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND p.tracked
             AND NOT p.excluded
           ORDER BY (SELECT count(*) FROM sessions s WHERE s.chat_id = ch.id) DESC LIMIT %s""",
        (chats,)).fetchall()
    if not top:
        return {"rows": [], "starts": starts}
    conf = cfg.Config.load(conn)
    tz = cfg.tz_name(conf)  # months in your timezone (#240)
    rows = conn.execute(
        f"""WITH t AS MATERIALIZED (
                SELECT s.id, s.chat_id, date_trunc('month', s.started_at AT TIME ZONE %s)::date AS month,
                       {tiny.has_text_sql(conf)} AS has_text, {tiny.skipped_sql(conf)} AS skipped
                FROM sessions s WHERE s.chat_id = ANY(%s) AND s.started_at >= %s::date::timestamp AT TIME ZONE %s)
           SELECT chat_id, month, count(*) FILTER (WHERE has_text AND NOT skipped),
                  count(*) FILTER (WHERE has_text AND NOT skipped AND EXISTS (SELECT 1 FROM findings f
                      WHERE f.session_id = t.id AND f.kind = 'summary' AND f.superseded_by IS NULL)),
                  count(*) FILTER (WHERE has_text AND skipped), count(*) FILTER (WHERE NOT has_text)
           FROM t GROUP BY 1, 2""",
        (tz, [c for c, _ in top], starts[0], tz)).fetchall()
    cells = {(c, m): counted for c, m, *counted in rows}
    out = []
    for chat_id, name in top:
        squares = []
        for m in starts:
            n, d, short, no_text = cells.get((chat_id, m), (0, 0, 0, 0))
            none = tiny.need_none(short, no_text)  # counted as done (#89, #599)
            words = "; ".join(([f"{d} of {n} conversations summarised"] if n else []) + ([none] if none else []))
            squares.append({"state": "none" if not words else "done" if d >= n else "part" if d else "waiting",
                            "title": f"{m.strftime('%b %Y')}: {words or 'no messages'}"})
        out.append({"name": name, "squares": squares})
    labels = [{"label": m.strftime("%b %Y"), "left": round(i / (months - 1) * 100, 1)}
              for i, m in enumerate(starts) if m.month == 1]
    return {"rows": out, "starts": starts, "labels": labels}


CIRCLES = (5, 15, 50, 150)  # Dunbar's layers: the people you write most to, closest first
DUNBAR = ((5, 0.40), (15, 0.60))  # Dunbar 2020: share of social effort held by the closest 5 and 15


def _circle(rank: int) -> int | None:
    return next((c for c in CIRCLES if rank <= c), None)


def _segments(shares: list[float]) -> list[dict]:
    """The bar of where your words went: your closest 5, the next 10, the next 35 and everyone after, left to
    right, each with its share; parts with nobody in them are left out."""
    out, prev, lo = [], 0.0, 1
    for i, hi in enumerate((5, 15, 50, None)):
        if lo > len(shares):
            break
        upto = shares[(min(hi, len(shares)) if hi else len(shares)) - 1]
        label = (f"Closest {hi}" if lo == 1 else f"Next {hi - lo + 1}") if hi else "Everyone else"
        out.append({"label": label, "share": upto - prev, "width": round(100 * (upto - prev), 2), "cls": f"c{i}"})
        prev, lo = upto, (hi or 0) + 1
    return out


def spread(conn, today: date, quarters: int = 8) -> dict | None:
    """How your messaging is spread across people (#91), over the last 12 months, for the top of People.

    People are ranked by the words you sent them in direct chats. Returns the share your top 5, 15 and 50 got,
    the share that went to group chats, the bar of where your words went (closest 5, next 10, next 35, everyone
    else), each person's circle (5, 15, 50, 150 or none) and rank, and sparklines of the top 5 and
    top 15 shares by quarter, and the rank agreement of each person's share with the local model's closeness
    reading of them once enough people are read (#198, #39). None when you sent nothing one to one in those months.
    """
    since = months_back(today)[0]
    per_person = dict(conn.execute(
        """SELECT r.person_id, sum(r.value) FROM metric_rollups r JOIN persons p ON p.id = r.person_id
           WHERE r.scope = 'person' AND r.period = 'month' AND r.metric = 'words.sent' AND r.period_start >= %s
             AND p.forgotten_at IS NULL AND NOT p.excluded
           GROUP BY r.person_id HAVING sum(r.value) > 0""", (since,)).fetchall())
    total = sum(per_person.values())
    if not total:
        return None
    mine = conn.execute(
        """SELECT coalesce(sum(value), 0) FROM metric_rollups
           WHERE scope = 'self' AND period = 'month' AND metric = 'words.sent' AND period_start >= %s""",
        (since,)).fetchone()[0]
    ranked = sorted(per_person.items(), key=lambda kv: (-kv[1], kv[0]))
    cum, shares = 0.0, []
    for _pid, w in ranked:
        cum += w
        shares.append(cum / total)
    top = {n: shares[min(n, len(shares)) - 1] for n in (5, 15, 50)}
    qrows = conn.execute(
        """SELECT period_start, metric, value FROM metric_rollups
           WHERE scope = 'self' AND period = 'quarter' AND metric IN ('top5_share', 'top15_share')
           ORDER BY period_start""").fetchall()
    by_q: dict[date, dict] = defaultdict(dict)
    for start, metric, value in qrows:
        by_q[start][metric] = value
    recent = sorted(by_q)[-quarters:]
    agree, rated = closeness_agreement(conn, {pid: w / total for pid, w in per_person.items()})
    return {
        "people": len(ranked), "top": top, "agreement": agree, "rated": rated, "agreement_from": TIE_AGREEMENT_FROM,
        "groups": max(0.0, mine - total) / mine if mine else 0.0,
        "segments": _segments(shares),
        "dunbar": [{"n": n, "share": s, "left": round(100 * s, 2)} for n, s in DUNBAR],
        "circles": {pid: {"rank": i + 1, "circle": _circle(i + 1)} for i, (pid, _w) in enumerate(ranked)},
        "spark5": spark_points([by_q[q].get("top5_share") for q in recent]),
        "spark15": spark_points([by_q[q].get("top15_share") for q in recent]),
        "quarters": len(recent),
    }


TIE_AGREEMENT_FROM = 10  # people with both a closeness reading and a score before their rank agreement shows
TIE_NAMES = {
    "days_since_last": "Since you last talked",
    "days_known": "Since your first message",
    "words_90d": "Words exchanged, last 90 days",
    "words_all": "Words exchanged, all time",
    "disclosure_share": "Conversations where either of you shared something personal",
    "started_by_me": "Who starts conversations",
}
TIE_MISSING = {"disclosure_share": "Too few summaries", "started_by_me": "Too few conversations"}


def tie_shown(feature: str, v: float | None) -> str:
    """One cue as the person page writes it."""
    if v is None:
        return TIE_MISSING.get(feature, "None")
    if feature in ("days_since_last", "days_known"):
        if v < 1:
            return "Under a day"
        if v < 60:
            return f"{round(v)} day{'s' if round(v) != 1 else ''}"
        if v < 548:
            return f"{round(v / 30.4)} months"
        return f"{v / 365.25:.1f} years"
    if feature in ("words_90d", "words_all"):
        return f"{round(v):,}"
    if feature == "started_by_me":
        return f"You start {round(100 * v)}%"
    return f"{round(100 * v)}%"


def talked(conn) -> dict[int, tuple[datetime, datetime]]:
    """{person: when the first and the newest message of your one-to-one chats with them were sent}, of the messages tie
    strength reads. The one answer for every line of the person page that says how long ago those were (#433, #555)."""
    return {pid: (first, last) for pid, first, last in conn.execute(
        f"""SELECT ch.counterpart_person_id, min(m.sent_at), max(m.sent_at)
           FROM chats ch JOIN messages m ON m.chat_id = ch.id JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.kind = 'direct' AND {eligible.CONVERSATION} AND coalesce(m.media_type, '') <> 'service'
           GROUP BY ch.counterpart_person_id""").fetchall()}


def tie_strength(conn, pid: int, spans: dict[int, tuple[datetime, datetime]], now: datetime) -> dict | None:
    """The tie strength the person page shows beside the models' closeness (#92, #39): where pid ranks among
    everyone you talk to one to one, their cues against the middle of everyone's, the run that wrote it, and, once
    TIE_AGREEMENT_FROM people have both, the rank agreement (Spearman) between the score and the local model's
    closeness reading of each. None before the score has been computed for pid. The score counts days to the newest
    message in the archive (analysis.stats.tie_features); "Since you last talked" and "Since your first message" are
    shown as counted to now, from spans (talked), as the top of the page counts them."""
    from ..analysis.stats import TIE_FEATURES
    from ..traits import rank as _rank
    rows = conn.execute(
        """SELECT r.person_id, r.metric, r.value, r.run_id FROM metric_rollups r JOIN persons p ON p.id = r.person_id
           WHERE r.scope = 'person' AND r.period = 'all' AND r.metric LIKE 'tie\\_%%'
             AND p.forgotten_at IS NULL AND NOT p.excluded""").fetchall()
    scores, cues, run = {}, defaultdict(dict), None
    for person, metric, value, run_id in rows:
        if metric == "tie_strength":
            scores[person] = value
            if person == pid:
                run = run_id
        else:
            cues[person][metric[len("tie_"):]] = value
    if pid not in scores:
        return None
    for person in scores:
        for feat, at in zip(("days_known", "days_since_last"), spans.get(person, ())):
            cues[person][feat] = max((now - at).days, 0)
    features = []
    for feat in TIE_FEATURES:
        everyone = [c[feat] for p, c in cues.items() if feat in c and p in scores]
        middle = statistics.median(everyone) if everyone else None
        features.append({"key": feat, "name": TIE_NAMES[feat], "value": cues[pid].get(feat), "middle": middle,
                         "shown": tie_shown(feat, cues[pid].get(feat)),
                         "middle_shown": tie_shown(feat, middle) if middle is not None else ""})
    agree, rated = closeness_agreement(conn, scores)
    return {"rank": _rank(scores, pid), "n": len(scores), "features": features, "run": run,
            "rated": rated, "agreement": agree, "agreement_from": TIE_AGREEMENT_FROM}


def closeness_agreement(conn, scores: dict[int, float]) -> tuple[float | None, int]:
    """The rank agreement (Spearman) between a score per person and the local model's closeness reading of each
    (1 to 7, person_labels v4, #39), over the people who have both, and how many that is. None until
    TIE_AGREEMENT_FROM people have both."""
    from .. import agreement
    closeness = dict(conn.execute(
        """SELECT person_id, (payload->'closeness'->>'score')::float FROM findings
           WHERE kind = 'label' AND superseded_by IS NULL AND route = 'local' AND person_id IS NOT NULL
             AND jsonb_typeof(payload->'closeness'->'score') = 'number'""").fetchall())
    rated = sorted(p for p in closeness if p in scores)
    agree = (agreement.spearman([scores[p] for p in rated], [float(closeness[p]) for p in rated])
             if len(rated) >= TIE_AGREEMENT_FROM else None)
    return agree, len(rated)


def _score(r, top: float) -> float | None:
    v = r.get("score") if isinstance(r, dict) else None
    return max(1.0, min(top, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# How many conversations' summaries a profile was read from: those that fitted the model (#81), of those picked. None when
# it read notes made from them instead and not every note fitted, as nothing then says how many conversations that leaves,
# or no note was made.
SUMMARIES_READ = """CASE WHEN (input_ref->'fit'->>'notes_kept')::int < (input_ref->'fit'->>'period_notes')::int
                           OR ((input_ref->'fit') ? 'notes_kept' AND (input_ref->'fit'->>'period_notes')::int = 0) THEN NULL
                    ELSE coalesce((input_ref->'fit'->'summaries'->>0)::int, jsonb_array_length(input_ref->'session_ids')) END"""


def _reviewer_row(conn, finding_id: int | None):
    """(answer, model, when) of the newest trait rating the reviewing model gave of one reading, the local model's label
    finding it was made for, or None. A rating of an older reading says nothing of a newer one (#431)."""
    return conn.execute(
        """SELECT i.answer, i.label_model, i.answered_at FROM check_items i JOIN check_batches b ON b.id = i.batch_id
           WHERE b.kind = 'traits' AND i.answered_at IS NOT NULL AND i.finding_id = %s
           ORDER BY i.answered_at DESC, i.id DESC LIMIT 1""", (finding_id,)).fetchone()


def reviewer_rating(conn, finding_id: int | None) -> dict:
    """The reviewing model's ratings of one reading, {} when it hasn't rated it."""
    row = _reviewer_row(conn, finding_id)
    return row[0] if row and isinstance(row[0], dict) else {}


def rated_score(answer: dict, key: str, top: float) -> float | None:
    """One score of a reviewer_rating(), held to its scale; None where it gave none."""
    return _score(answer.get(key), top)


def model_readings(conn, labels: dict | None, finding_id: int | None) -> dict | None:
    """The models' reading of a person for the top of their page (#39): the five traits and closeness from the
    local model's current label finding (labels, finding_id), and the reviewing model's from the trait rating it gave of
    that same finding through the MCP work queue (#37), each naming its rater. None when there is nothing to show."""
    labels = labels if isinstance(labels, dict) else {}
    five_local = labels.get("big_five") or {}
    row = _reviewer_row(conn, finding_id)
    reviewer = row[0] if row and isinstance(row[0], dict) else {}
    five = [{"key": k, "name": name, "local": _score(five_local.get(k), 5), "reviewer": _score(reviewer.get(k), 5),
             "quote": (five_local.get(k) or {}).get("quote") if isinstance(five_local.get(k), dict) else None}
            for k, name in vocab.TRAITS.items()]
    five = [t for t in five if t["local"] is not None or t["reviewer"] is not None]
    close = labels.get("closeness") if isinstance(labels.get("closeness"), dict) else {}
    closeness = {"local": _score(close, 7), "confidence": close.get("confidence"),
                 "cites": len(set(close.get("evidence") or [])),
                 "reviewer": _score(reviewer.get("closeness"), 7)}
    if not five and closeness["local"] is None and closeness["reviewer"] is None:
        return None
    return {"five": five, "closeness": closeness, "reviewer": bool(reviewer),
            "reviewer_model": (row[1] or "").split("/")[-1] if row else None, "reviewer_at": row[2] if row else None}


def wording(conn, pid: int) -> dict | None:
    """Politeness in English messages, values words (#94) and Empath's word categories (#19) for the person page,
    over all time: each side's
    politeness score and how many English messages it covers, the strategies either side used most (share of
    English messages holding each, up to 6), and each side's values per 1,000 words, the most used by the two of you first.
    None when neither has been computed for pid."""
    from ..analysis import empath
    from ..analysis.wording import STRATEGIES, STRATEGY_NAMES, VALUE_NAMES, VALUES
    rows = dict(((m, v) for m, v in conn.execute(
        """SELECT metric, value FROM metric_rollups WHERE scope = 'person' AND person_id = %s AND period = 'all'
             AND (metric LIKE 'politeness%%' OR metric LIKE 'values%%' OR metric LIKE 'empath%%')""",
        (pid,)).fetchall()))
    if not rows:
        return None
    side = {}
    for dirn in ("received", "sent"):
        n = rows.get(f"politeness_messages.{dirn}") or 0
        side[dirn] = {"score": rows.get(f"politeness.{dirn}"), "messages": int(n)}
    used = []
    for s in STRATEGIES:
        them, you = rows.get(f"politeness_{s}.received", 0), rows.get(f"politeness_{s}.sent", 0)
        if them or you:
            used.append({"key": s, "name": STRATEGY_NAMES[s], "rating": STRATEGIES[s],
                         "them": them / side["received"]["messages"] if side["received"]["messages"] else None,
                         "you": you / side["sent"]["messages"] if side["sent"]["messages"] else None,
                         "total": them + you})
    used.sort(key=lambda u: (-u["total"], u["key"]))
    values = [{"key": v, "name": VALUE_NAMES[v], "them": rows.get(f"values_{v}.received"),
               "you": rows.get(f"values_{v}.sent")} for v in VALUES
              if rows.get(f"values_{v}.received") is not None or rows.get(f"values_{v}.sent") is not None]
    values.sort(key=lambda r: (-((r["them"] or 0) + (r["you"] or 0)), r["key"]))  # most used by either first
    # Empath's word categories (#19): hits per 1,000 English words, the categories the two of you use most first.
    words = {d: rows.get(f"empath_words.{d}") or 0 for d in ("received", "sent")}

    def per_k(cat, d):
        return 1000 * rows.get(f"empath_{cat}_count.{d}", 0) / words[d] if words[d] else None

    categories = [{"key": k, "name": empath.NAMES[k], "them": per_k(k, "received"), "you": per_k(k, "sent")}
                  for k in empath.CATEGORIES
                  if rows.get(f"empath_{k}_count.received") or rows.get(f"empath_{k}_count.sent")]
    categories.sort(key=lambda r: (-((r["them"] or 0) + (r["you"] or 0)), empath.CATEGORIES.index(r["key"])))
    from .. import config as cfg
    return {"them": side["received"], "you": side["sent"], "strategies": used[:6], "more": max(0, len(used) - 6),
            "value_rows": values, "values_error": cfg.get_state(conn, "values_dictionary_error"),
            "categories": categories, "category_total": len(empath.CATEGORIES),
            "category_words": {"them": int(words["received"]), "you": int(words["sent"])}}


EMOTION_NAMES = {"anger": "Anger", "contempt": "Contempt", "disgust": "Disgust", "fear": "Fear",
                 "frustration": "Frustration", "gratitude": "Gratitude", "joy": "Joy", "love": "Love",
                 "sadness": "Sadness", "surprise": "Surprise"}


def emotions(conn, pid: int) -> dict | None:
    """The emotion mix (#19) for the person page, over all time: for each side, how many messages the emotion model
    scored and the share of them under each emotion, the emotions the two of you show most first. Neutral is left
    out of the rows and given as its own share. None when no emotions have been counted for pid."""
    rows = dict(conn.execute(
        """SELECT metric, value FROM metric_rollups WHERE scope = 'person' AND person_id = %s AND period = 'all'
             AND metric LIKE 'emotion%%'""", (pid,)).fetchall())
    scored = {d: int(rows.get(f"emotion_scored.{d}") or 0) for d in ("received", "sent")}
    if not any(scored.values()):
        return None

    def share(label, d):
        return rows.get(f"emotion_{label}_count.{d}", 0) / scored[d] if scored[d] else None

    found = [{"key": k, "name": name, "them": share(k, "received"), "you": share(k, "sent")}
             for k, name in EMOTION_NAMES.items()
             if rows.get(f"emotion_{k}_count.received") or rows.get(f"emotion_{k}_count.sent")]
    found.sort(key=lambda r: (-((r["them"] or 0) + (r["you"] or 0)), r["key"]))
    return {"them": scored["received"], "you": scored["sent"], "rows": found,
            "neutral": {"them": share("neutral", "received"), "you": share("neutral", "sent")}}


YOU_ROWS = 8      # rows a section of the You page shows before its link to the full table
STYLE_COLUMNS = ("messages_sent", "msg_length", "msg_length_diff", "emoji_rate_diff", "formality_diff",
                 "style_matching_diff", "reply_latency_median")


def self_style(conn) -> list[dict]:
    """How you write to each person against your own average (#162, the design doc's "style shift by contact"),
    from the self_by_person rollups over all time: people you sent at least five messages to one to one, the most
    messages first. Excluded and forgotten people are left out."""
    rows = conn.execute(
        """SELECT r.person_id, p.display_name, r.metric, r.value FROM metric_rollups r
           JOIN persons p ON p.id = r.person_id
           WHERE r.scope = 'self_by_person' AND r.period = 'all' AND r.metric = ANY(%s)
             AND NOT p.excluded AND p.forgotten_at IS NULL""", (list(STYLE_COLUMNS),)).fetchall()
    people: dict[int, dict] = {}
    for pid, name, metric, value in rows:
        people.setdefault(pid, {"id": pid, "name": name, **dict.fromkeys(STYLE_COLUMNS)})[metric] = value
    ranked = sorted((p for p in people.values() if p.get("messages_sent")),
                    key=lambda p: (-p["messages_sent"], p["name"], p["id"]))
    for p in ranked:
        p["reply"] = duration(p.get("reply_latency_median"))
    return ranked


# Follow-ups that are still open, in the conversations that may be analysed: every page that counts or lists them
# reads this, so a count and the list behind it agree (#279). One you decided about is yours, in follow_ups (#289).
OPEN_LOOPS = f"""FROM findings f JOIN persons p ON p.id = f.person_id LEFT JOIN sessions s ON s.id = f.session_id
                 LEFT JOIN chats ch ON ch.id = s.chat_id
                 WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.follow_up_id IS NULL
                   AND coalesce(f.payload->>'status', 'open') = 'open' AND {eligible.PERSON}
                   AND (ch.id IS NULL OR {eligible.CHAT})"""


def open_totals(conn, today: date, pids: list[int]) -> dict[int, tuple[int, int]]:
    """{person: (how many follow-ups are open for you, how many for them)}: those you kept, and the suggestions. The one
    count for every page that says how much is open with someone."""
    kept = decided.kept_with(conn, today)
    out = {pid: list(kept.get(pid, (0, 0))) for pid in pids}
    for pid, mine, n in conn.execute(
            f"""SELECT f.person_id, coalesce(f.payload->>'owner' = 'me', false), count(*) {OPEN_LOOPS} AND f.person_id = ANY(%s)
                GROUP BY 1, 2""", (pids,)):
        out[pid][0 if mine else 1] += n
    return {pid: (mine, theirs) for pid, (mine, theirs) in out.items()}


def open_with(conn, pid: int, name: str, today: date, limit: int = 20) -> list[dict]:
    """What is open with a person, by who would act next: your next step, then what you're waiting on, each
    {"name", "rows" (those you kept, then the suggestions, newest conversation first), "total", "none" (what to say
    when it is empty)}.
    Empty when nothing is open."""
    out, totals = [], open_totals(conn, today, [pid])[pid]
    for mine, title, none in ((True, vocab.NEXT_STEP, "Nothing for you to follow up was found."),
                              (False, vocab.WAITING_ON, f"Nothing for {name} to follow up was found.")):
        rows = conn.execute(
            f"""SELECT f.payload->>'text', s.started_at, f.input_ref->'read', s.id,
                       coalesce(f.payload->>'kind' = 'plan', false), f.id,
                       (f.payload->'messages'->>0)::bigint {OPEN_LOOPS}
                  AND f.person_id = %s AND coalesce(f.payload->>'owner' = 'me', false) = %s
                ORDER BY s.started_at DESC NULLS LAST, f.id DESC LIMIT %s""", (pid, mine, limit)).fetchall()
        kept = decided.listed(conn, "kept", today, pid, mine, limit)
        out.append({"name": title, "none": none,
                    "total": totals[0 if mine else 1],
                    "rows": (kept + [{"finding": fid, "text": t, "mine": mine, "at": at, "read": read, "sid": sid,
                                      "mid": mid, "plan": plan} for t, at, read, sid, plan, fid, mid in rows])[:limit]})
    return out if any(g["rows"] for g in out) else []


# Suggested follow-ups, by who would act next, as Overview and a person's page group them (#559). A plan neither of you has
# settled is in one of the two like any other, and its row says that it is only a possible plan (#288).
FOLLOW_UPS = {"offered": vocab.NEXT_STEP, "waiting": vocab.WAITING_ON}
# The lists of Your follow-ups: the two groups, and the plans in both on their own.
FOLLOW_UP_LISTS = {**FOLLOW_UPS, "plans": "Possible plans"}
_IN_LIST = {"offered": "coalesce(f.payload->>'owner' = 'me', false)", "waiting": "NOT coalesce(f.payload->>'owner' = 'me', false)",
            "plans": "coalesce(f.payload->>'kind' = 'plan', false)"}
FOLLOW_UP_ROWS = 4  # of each group on the You page


def follow_up_counts(conn) -> dict[str, int]:
    """{list: how many are open}, every list of FOLLOW_UP_LISTS in its order, and all of them under "". A plan counts in its
    group and among the plans."""
    row = conn.execute("SELECT count(*), " + ", ".join(f"count(*) FILTER (WHERE {_IN_LIST[k]})" for k in FOLLOW_UP_LISTS)
                       + f" {OPEN_LOOPS}").fetchone()
    return dict(zip(("", *FOLLOW_UP_LISTS), row))


def follow_ups(conn, show: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
    """What is open between you and others, newest conversation first: the text, the person, whose step is next, whether
    it is a plan, and the conversation it is from (sid, None when it is gone). show narrows it to one of FOLLOW_UP_LISTS.
    What is kept out or forgotten is left out."""
    rows = conn.execute(
        f"""SELECT f.payload->>'text', p.id, p.display_name, f.payload->>'owner' = 'me', s.started_at,
                   f.input_ref->'read', s.id, f.id, (f.payload->'messages'->>0)::bigint, {_IN_LIST["plans"]}
            {OPEN_LOOPS} AND {_IN_LIST.get(show, "true")}
            ORDER BY s.started_at DESC NULLS LAST, f.id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
    return [{"finding": fid, "text": t, "pid": pid, "name": name, "mine": bool(mine), "at": at, "read": read, "sid": sid,
             "mid": mid, "plan": plan} for t, pid, name, mine, at, read, sid, fid, mid, plan in rows]


def loops_read(conn, pid: int) -> dict | None:
    """How much of the conversations with this person the latest search for open loops read
    (sessions.read_totals), whether or not it found any. None before the first one that counted."""
    row = conn.execute(
        """SELECT result->'read' FROM analysis_runs
           WHERE kind = 'open_loops' AND status = 'done' AND result->>'person_id' = %s
           ORDER BY started_at DESC, id DESC LIMIT 1""", (str(pid),)).fetchone()
    return row[0] if row else None


def self_summary(conn, me: int, today: date, tz: ZoneInfo) -> dict:
    """The You page's opening line: what you sent one to one and in groups, to how many people, since when (in tz),
    and a sparkline of the words you sent per month over the last 12 months."""
    sent, people, first = conn.execute(
        f"""SELECT count(*), count(DISTINCT ch.counterpart_person_id) FILTER (WHERE ch.kind = 'direct'), min(m.sent_at)
           FROM messages m JOIN chats ch ON ch.id = m.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE m.is_me AND {eligible.CONVERSATION}
             AND coalesce(m.media_type, '') <> 'service'""").fetchone()
    months = months_back(today)
    monthly = dict(conn.execute(
        """SELECT period_start, value FROM metric_rollups WHERE scope = 'self' AND period = 'month'
             AND metric = 'words.sent' AND period_start >= %s""", (months[0],)).fetchall())
    return {"sent": sent, "people": people, "first": first and first.astimezone(tz),
            "spark": spark_points([monthly.get(m) for m in months]) if monthly else None}
