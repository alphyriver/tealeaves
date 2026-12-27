"""Push rollups to VictoriaMetrics as daily (and weekly) values timestamped with the day they describe,
so a backfill draws history at the right dates.

Labels stay small: platform, person (p017 for tracked people, self for you; never a name), direction and
scope. A push that sends the rollups replaces the earlier ones: the rollup series (job="tealeaves_rollup") are
deleted and written again, so corrected values never sit beside stale ones. The rollups are sent only when the
series would differ from the last ones sent (#124): a fingerprint of them is kept in state, and an unchanged
push skips the delete, the import and the flush, which rewrote every series in VictoriaMetrics for nothing.
`tealeaves push-metrics` sends them anyway, for a VictoriaMetrics that lost them.

VictoriaMetrics drops samples older than its retention period, so set -retentionPeriod long enough for your
whole history (the compose file uses 100y).
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

import httpx

from .. import config as cfg
from .. import db, jobs

log = logging.getLogger(__name__)

# rollup metric -> (VictoriaMetrics name, periods to push)
SERIES = {
    "messages": ("tealeaves_messages_total", ("day",)),
    "words": ("tealeaves_words_total", ("day",)),
    "sessions": ("tealeaves_sessions_total", ("day",)),
    "sentiment_mean": ("tealeaves_sentiment_mean", ("day", "week")),
    "sentiment_p25": ("tealeaves_sentiment_p25", ("week",)),
    "sentiment_p75": ("tealeaves_sentiment_p75", ("week",)),
    "sentiment_negative_share": ("tealeaves_sentiment_negative_share", ("day", "week")),
    "emoji_rate": ("tealeaves_emoji_rate", ("week",)),
    "initiation_ratio": ("tealeaves_initiation_ratio", ("week",)),
    "reply_latency_median": ("tealeaves_reply_latency_median_seconds", ("week",)),
    "word_share": ("tealeaves_word_share", ("week",)),
    "style_matching": ("tealeaves_style_matching", ("week",)),
    # turn by turn (#93), with direction sent (your replies matching them) and received (theirs matching you)
    "style_matching_turn": ("tealeaves_style_matching_turn", ("week",)),
    "active_contacts": ("tealeaves_active_contacts", ("day", "week", "month")),
    "self_disclosure_rate": ("tealeaves_self_disclosure_rate", ("month",)),
    # How your messaging is spread (#91): per person, and for you the top 5, 15 and 50 and group chats.
    "share_of_my_words": ("tealeaves_share_of_my_words", ("month",)),
    "top5_share": ("tealeaves_top5_share", ("month",)),
    "top15_share": ("tealeaves_top15_share", ("month",)),
    "top50_share": ("tealeaves_top50_share", ("month",)),
    "group_share": ("tealeaves_group_share", ("month",)),
}


def person_label(pid: int | None, me: int) -> str:
    if pid is None:
        return "all"
    return "self" if pid == me else f"p{pid:03d}"


def _ts_ms(d: date, tz: ZoneInfo) -> int:
    # noon of the day it describes, but never in the future (VictoriaMetrics would not show it yet)
    return min(int(datetime.combine(d, dtime(12, 0), tzinfo=tz).timestamp() * 1000), int(time.time() * 1000))


def _line(name: str, labels: dict, value: float, ts_ms: int) -> str:
    lab = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return f"{name}{{{lab}}} {value} {ts_ms}"


ROLLUPS_SENT = "metrics_rollups_sent"  # state: the fingerprint of the rollup series last sent (#124)


BUNDLED = "http://victoriametrics:8428"  # the stack's own (--profile obs): the address up to 0.12.0 when none was set


USES_BUNDLED = "metrics_uses_bundled"  # state: true for an install from before an address had to be set (#430)
ADDRESS = "metrics.victoriametrics_url"


def _sent_before(conn) -> bool:
    """Whether figures have ever arrived: the fingerprint is kept from 0.9.0 on, and a finished push before that."""
    return bool(cfg.get_state(conn, ROLLUPS_SENT)) or conn.execute(
        "SELECT EXISTS (SELECT 1 FROM jobs WHERE type = 'metrics_push' AND status = 'done')").fetchone()[0]


def settle_address(conn, c) -> None:
    """At each start of the worker: note once whether this install sent its figures to the stack's own VictoriaMetrics
    because no address was set, so it keeps doing so. Setting an address, or none, ends that for good, so taking the
    line out later sends nothing."""
    if cfg.is_set(c, ADDRESS):
        cfg.set_state(conn, USES_BUNDLED, False)
    elif cfg.get_state(conn, USES_BUNDLED) is None:
        cfg.set_state(conn, USES_BUNDLED, _sent_before(conn))


def address(conn, c) -> str:
    """Where the figures go: metrics.victoriametrics_url, or "" when none is set and nothing is sent (#430). An install
    that sent figures before an address had to be set keeps using the stack's own VictoriaMetrics (settle_address)."""
    url = (c.get(ADDRESS) or "").rstrip("/")
    if url or cfg.is_set(c, ADDRESS):
        return url
    noted = cfg.get_state(conn, USES_BUNDLED)
    return BUNDLED if (_sent_before(conn) if noted is None else noted) else ""


def _tz(c) -> ZoneInfo:
    return cfg.tz(c)


def rollup_series(conn, c) -> list[tuple[str, dict, float, date]]:
    """The rollup series to push, as (name, labels, value, day described)."""
    me = db.me_person_id(conn)
    min_msgs = int(c.get("metrics.min_messages_for_series") or 20)
    allowed = {r[0] for r in conn.execute(
        """SELECT p.id FROM persons p WHERE (p.tracked AND NOT p.excluded)
             AND (SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                  WHERE ch.counterpart_person_id = p.id) >= %s""", (min_msgs,))}
    rows = conn.execute(
        """SELECT scope, person_id, period, period_start, metric, value FROM metric_rollups
           WHERE scope IN ('person', 'all', 'self') AND period IN ('day', 'week', 'month')"""
    ).fetchall()
    series = []
    for scope, pid, period, start, metric, value in rows:
        base, _, direction = metric.partition(".")
        spec = SERIES.get(base)
        if not spec or period not in spec[1]:
            continue
        if scope == "person" and pid not in allowed:
            continue  # untracked people only count in the all-chats totals
        labels = {"job": "tealeaves_rollup", "platform": "telegram", "scope": scope, "period": period,
                  "person": person_label(pid if scope != "all" else None, me)}
        if direction:
            labels["direction"] = direction
        series.append((spec[0], labels, value, start))
    return series


def build_lines(conn, c, series: list | None = None) -> list[str]:
    tz = _tz(c)
    return [_line(name, labels, value, _ts_ms(start, tz))
            for name, labels, value, start in (rollup_series(conn, c) if series is None else series)]


def fingerprint(c, series: list) -> str:
    """Changes when any series sent would change: a value, a day, a label, who is tracked, the time zone. Made from
    the day described, not the timestamp, since today's points are stamped with the time of the push. Sorted in
    memory, so a different row order from Postgres gives the same fingerprint and no sort spills to disk."""
    rows = sorted(f"{name}{sorted(labels.items())} {value!r} {start.isoformat()}"
                  for name, labels, value, start in series)
    h = hashlib.sha256(str(_tz(c)).encode())
    for row in rows:
        h.update(b"\n" + row.encode())
    return h.hexdigest()


def pipeline_lines(conn, anonymiser_recall: float | None = None) -> list[str]:
    now = int(time.time() * 1000)
    lines = []
    for platform, ts in conn.execute(
            "SELECT platform, max(finished_at) FROM imports WHERE status = 'done' GROUP BY platform"):
        if ts:
            lines.append(_line("tealeaves_import_last_success_timestamp", {"job": "tealeaves_pipeline", "platform": platform},
                               ts.timestamp(), now))
    for iid, platform, finished, new in conn.execute(
            """SELECT id, platform, finished_at, messages_new FROM imports
               WHERE status IN ('done', 'duplicate') AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 200"""):
        lines.append(_line("tealeaves_import_messages_new", {"job": "tealeaves_pipeline", "platform": platform}, new,
                           int(finished.timestamp() * 1000)))
    for q, n in jobs.pending_counts(conn).items():
        lines.append(_line("tealeaves_jobs_pending", {"job": "tealeaves_pipeline", "queue": q}, n, now))
    tz = _tz(cfg.Config.load(conn))  # a day is a day where you are, as in the rollups (#240)
    for day, route, n in conn.execute(
            """SELECT (at AT TIME ZONE %s)::date, route, sum(coalesce(prompt_tokens,0) + coalesce(completion_tokens,0))
               FROM llm_usage GROUP BY 1, 2""", (str(tz),)):
        lines.append(_line("tealeaves_llm_tokens_total", {"job": "tealeaves_pipeline", "route": route}, n,
                           _ts_ms(day, tz)))
    for day, dest, n in conn.execute(
            "SELECT (at AT TIME ZONE %s)::date, destination, count(*) FROM outbound_log GROUP BY 1, 2", (str(tz),)):
        lines.append(_line("tealeaves_outbound_payloads_total", {"job": "tealeaves_pipeline", "destination": dest}, n,
                           _ts_ms(day, tz)))
    recall = anonymiser_recall if anonymiser_recall is not None else cfg.get_state(conn, "anonymiser_recall")
    if isinstance(recall, dict):
        recall = recall.get("recall")
    if recall is not None:
        lines.append(_line("tealeaves_anonymiser_recall", {"job": "tealeaves_pipeline"}, float(recall), now))
    return lines


def push(conn, c, rollups: bool = True, force: bool = False) -> dict:
    """Send the pipeline metrics, and the rollups when they differ from the last ones sent or force is set. The
    fingerprint is kept only after VictoriaMetrics took every batch, and with the caller's commit, so a push that
    fails is sent again next time."""
    url = address(conn, c)
    if not url:
        return {"skipped": "no victoriametrics_url"}
    res = {}
    with httpx.Client(timeout=120) as http:
        n = 0
        if rollups:
            series = rollup_series(conn, c)
            fp = fingerprint(c, series)
            if not force and cfg.get_state(conn, ROLLUPS_SENT) == fp:
                res["rollups"] = "unchanged"
            else:
                http.post(f"{url}/api/v1/admin/tsdb/delete_series", params={"match[]": '{job="tealeaves_rollup"}'})
                lines = build_lines(conn, c, series)
                for i in range(0, len(lines), 50_000):
                    r = http.post(f"{url}/api/v1/import/prometheus",
                                  content="\n".join(lines[i:i + 50_000]).encode())
                    r.raise_for_status()
                n += len(lines)
                cfg.set_state(conn, ROLLUPS_SENT, fp)
                res["rollups"] = "sent"
        # Per-import and per-day counters are rebuilt from the database each time, so drop their old
        # points first. Gauges read "now" (jobs pending, recall, last import) are only appended,
        # so they build up a history across pushes.
        http.post(f"{url}/api/v1/admin/tsdb/delete_series",
                  params={"match[]": '{job="tealeaves_pipeline",__name__=~"tealeaves_import_messages_new'
                                     '|tealeaves_llm_tokens_total|tealeaves_outbound_payloads_total"}'})
        pl = pipeline_lines(conn)
        r = http.post(f"{url}/api/v1/import/prometheus", content="\n".join(pl).encode())
        r.raise_for_status()
        n += len(pl)
        _refresh(http, url, flush=res.get("rollups") == "sent")
    return {"samples": n, **res}


def _refresh(http, url: str, flush: bool = True) -> None:
    """Make the new points visible to Grafana straight away.

    VictoriaMetrics caches range-query results, including empty ones from before
    a push, and holds new samples in memory for a few seconds. Both endpoints
    exist on single-node VictoriaMetrics; failures are harmless (data shows up later).
    A flush writes the in-memory samples to disk as a small part that is merged again later, so it is left out when
    only the few pipeline points went in: they show up within seconds anyway (#124).
    """
    for path in ("/internal/force_flush", "/internal/resetRollupResultCache")[0 if flush else 1:]:
        try:
            http.post(f"{url}{path}", timeout=10)
        except httpx.HTTPError:
            pass


def forget_selector(person_id: int) -> str:
    """Series to delete when a person is forgotten: only tealeaves' own, so a VictoriaMetrics shared with
    other exporters never loses series that happen to carry a person label."""
    return f'{{job=~"tealeaves_.*",person="p{person_id:03d}"}}'


def forget_person(c, person_id: int) -> None:
    with db.tx() as conn:
        url = address(conn, c)
    if url:
        with httpx.Client(timeout=60) as http:
            http.post(f"{url}/api/v1/admin/tsdb/delete_series", params={"match[]": forget_selector(person_id)})
            _refresh(http, url)
