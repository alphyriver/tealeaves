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
import re
import time
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

import httpx

from .. import config as cfg
from .. import db, jobs, logs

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


ROLLUPS_SENT = "metrics_rollups_sent"  # state: {"rollups": fingerprint of the series last sent (#124), "to": address}
# state: {address: ids of the people whose figures were sent there, or null when an earlier version sent some and didn't
# note whose}, so that forgetting someone reaches every address that has theirs
SENT_TO = "metrics_sent_to"
LEFT = "metrics_left_behind"  # state: {address: {"ids": whose series couldn't be deleted there, "at": when it last failed}}
LEFT_DAYS = 30  # how long ask_again tries: the server may be gone for good
MAYBE_BUNDLED = "metrics_maybe_sent_to_bundled"  # state: true when figures went out before addresses were noted
BUNDLED = "http://victoriametrics:8428"  # the stack's own (--profile obs): the address up to 0.12.0 when none was set
USES_BUNDLED = "metrics_uses_bundled"  # state: true for an install from before an address had to be set (#430)
ADDRESS = "metrics.victoriametrics_url"


def _plain(url: str) -> str:
    """The address without a name and password in it, to keep and to show, also where the http:// was forgotten."""
    head, sep, rest = url.rpartition("@")
    return (re.match(r"(https?://)?", head, re.I)[0] + rest) if sep else url


def _sent_before(conn, jobs_count: bool = True) -> bool:
    """Whether an install from before addresses were noted ever sent figures: the fingerprint is kept from 0.9.0 on, and
    a finished push before that. Neither says where to. A push with nowhere to go finished too, so where the address is
    set to nothing, finished pushes alone say nothing (jobs_count)."""
    if cfg.get_state(conn, SENT_TO) is not None:
        return BUNDLED in cfg.get_state(conn, SENT_TO)
    return bool(cfg.get_state(conn, ROLLUPS_SENT)) or jobs_count and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM jobs WHERE type = 'metrics_push' AND status = 'done')").fetchone()[0]


def _bundled_answers() -> bool:
    try:
        return httpx.get(f"{BUNDLED}/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def settle_address(conn, c) -> None:
    """When the worker starts and after each import, until it is settled: note once whether this install sent its
    figures to the stack's own VictoriaMetrics because no address was set, so it keeps doing so. It has to answer: an
    earlier version didn't note where figures went, and they may have gone to a server of your own. Setting an address,
    or none, ends that for good, so taking the line out later sends nothing."""
    if cfg.is_set(c, ADDRESS):
        cfg.set_state(conn, USES_BUNDLED, False)
    elif cfg.get_state(conn, USES_BUNDLED) is None:
        if not _sent_before(conn):
            cfg.set_state(conn, USES_BUNDLED, False)
        elif _bundled_answers():
            cfg.set_state(conn, USES_BUNDLED, True)


def settled(conn, c) -> bool:
    return cfg.is_set(c, ADDRESS) or cfg.get_state(conn, USES_BUNDLED) is not None


def address(conn, c) -> str:
    """Where the figures go: metrics.victoriametrics_url, or "" when none is set and nothing is sent (#430). An install
    that sent figures before an address had to be set keeps using the stack's own VictoriaMetrics (settle_address)."""
    url = (c.get(ADDRESS) or "").rstrip("/")
    if url or cfg.is_set(c, ADDRESS):
        return url
    return BUNDLED if cfg.get_state(conn, USES_BUNDLED) else ""


def _concerned(conn, c, url: str, person_ids: list[int]) -> dict[str, tuple[set[int], bool]]:
    """{address: (whose series to delete there, whether figures of theirs went there)}, for people who are gone. Every
    address that was sent any of theirs counts. An install from before addresses were noted can't say whose went where:
    then it is everyone, at the address in the settings and at the stack's own. The stack's own counts whenever it
    answers, and also when it doesn't if some were surely sent and nothing says that they went elsewhere."""
    ids, known = set(person_ids), cfg.get_state(conn, SENT_TO)
    found = {_plain(url): (ids, False)} if url else {}  # asked in any case, as after an older backup is restored
    found |= {at: (mine, True) for at, there in (known or {}).items() if (mine := ids if there is None else ids & {*there})}
    maybe = _sent_before(conn) if known is None else cfg.get_state(conn, MAYBE_BUNDLED)
    if known is None and url:
        found[_plain(url)] = (ids, bool(maybe))
    surely = known is None and url in ("", BUNDLED) and _sent_before(conn, jobs_count=not cfg.is_set(c, ADDRESS))
    if not found.get(BUNDLED, (0, False))[1] and BUNDLED not in (known or {}) and maybe and (surely or _bundled_answers()):
        found[BUNDLED] = (ids, True)
    return found


def _note_sent(conn, url: str, people: set[int], cleared: bool = False) -> dict | None:
    """Remember whose figures an address has now: these people's too, or nobody's once it is cleared. Committed at once:
    a push that fails later has left some there, and nobody waits for the note while the figures go out. Returns what was
    noted before."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SENT_TO,))
    known, at = cfg.get_state(conn, SENT_TO), _plain(url)
    before = known is None and _sent_before(conn)
    if known is None:
        cfg.set_state(conn, MAYBE_BUNDLED, before)
    unknown = before if known is None else at == BUNDLED and cfg.get_state(conn, MAYBE_BUNDLED)
    there = (known or {}).get(at, None if unknown else [])
    there = [] if cleared else there if there is None else sorted({*there, *people})
    if known is None or at not in known or known[at] != there:
        cfg.set_state(conn, SENT_TO, {**(known or {}), at: there})
    if cleared:
        _keep_left(conn, at, (cfg.get_state(conn, LEFT) or {}).get(at, {}).get("ids", []), [])
        cfg.set_state(conn, ROLLUPS_SENT, None)  # so that a push that stops from here on is sent again
    conn.commit()
    return known


def _take_back(conn, url: str, people: set[int], before: dict | None) -> None:
    """Nothing got there after all: forget what was noted for this push."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SENT_TO,))
    known, at = cfg.get_state(conn, SENT_TO) or {}, _plain(url)
    if before is None:
        cfg.set_state(conn, SENT_TO, None)
    elif at not in before:
        cfg.set_state(conn, SENT_TO, {a: ids for a, ids in known.items() if a != at})
    elif before[at] is not None:
        cfg.set_state(conn, SENT_TO, {**known, at: [i for i in known.get(at, []) if i in before[at] or i not in people]})
    conn.commit()


def _send(conn, http, url: str, lines: list[str], people: set[int] = frozenset()) -> None:
    """people: whose figures the lines hold. They are noted before, as the worker may stop on the way, and again after, as
    forgetting one of them meanwhile takes the note out and may be done before the figures land: then ask_again finds
    them."""
    before = _note_sent(conn, url, people)
    try:
        r = http.post(f"{url}/api/v1/import/prometheus", content="\n".join(lines).encode())
    except (httpx.ConnectError, httpx.ConnectTimeout):  # nothing got there: a mistyped address isn't remembered
        _take_back(conn, url, people, before)
        raise
    except httpx.HTTPError:
        _note_sent(conn, url, people)
        raise
    if 400 <= r.status_code < 500:
        _take_back(conn, url, people, before)
    else:
        _note_sent(conn, url, people)
    r.raise_for_status()


def due(conn, c) -> bool:
    """Whether there are figures that the address has never been sent, as after it was set or changed."""
    url = address(conn, c)
    last = cfg.get_state(conn, ROLLUPS_SENT)
    return bool(url) and (last.get("to") if isinstance(last, dict) else None) != _plain(url) and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM metric_rollups)").fetchone()[0]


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
    """Send the pipeline metrics, and the rollups when they differ from the last ones sent there or force is set. The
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
            sent = {"rollups": fingerprint(c, series), "to": _plain(url)}
            if not force and cfg.get_state(conn, ROLLUPS_SENT) == sent:
                res["rollups"] = "unchanged"
            else:
                r = http.post(f"{url}/api/v1/admin/tsdb/delete_series", params={"match[]": '{job="tealeaves_rollup"}'})
                if r.is_success:  # everyone's, so also those of people whose own couldn't be deleted before
                    _note_sent(conn, url, set(), cleared=True)
                people = {int(who[1:]) for _, labels, _, _ in series if (who := labels["person"]).startswith("p")}
                lines = build_lines(conn, c, series)
                for i in range(0, len(lines), 50_000):
                    _send(conn, http, url, lines[i:i + 50_000], people)
                n += len(lines)
                res["rollups"] = "sent"
        # Per-import and per-day counters are rebuilt from the database each time, so drop their old
        # points first. Gauges read "now" (jobs pending, recall, last import) are only appended,
        # so they build up a history across pushes.
        http.post(f"{url}/api/v1/admin/tsdb/delete_series",
                  params={"match[]": '{job="tealeaves_pipeline",__name__=~"tealeaves_import_messages_new'
                                     '|tealeaves_llm_tokens_total|tealeaves_outbound_payloads_total"}'})
        pl = pipeline_lines(conn)
        _send(conn, http, url, pl)
        n += len(pl)
        if res.get("rollups") == "sent":  # last, as it says that some were sent before addresses were noted
            cfg.set_state(conn, ROLLUPS_SENT, sent)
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


def forget_selector(person_ids: list[int]) -> str:
    """Series to delete when people are forgotten: only tealeaves' own, so a VictoriaMetrics shared with
    other exporters never loses series that happen to carry a person label."""
    if len(person_ids) == 1:
        return f'{{job=~"tealeaves_.*",person="p{person_ids[0]:03d}"}}'
    return '{job=~"tealeaves_.*",person=~"%s"}' % "|".join(f"p{pid:03d}" for pid in person_ids)


MOST_NAMED = 20  # people whose series the message names; more are in the log
MOST_ASKED = 500  # people in one request: a big group can have thousands, and servers and proxies limit its size


def forget_people(c, person_ids: list[int], whose: str = "their figures") -> str:
    """Delete these people's series at every address that figures of theirs were sent to (#430). Returns what is left to do
    where it failed, as a sentence to end the page's message with, or "". That is about these people only, so it is said
    once; ask_again tries later without a word. It raises nothing: the people are forgotten by then, and the page has to
    say so."""
    if not person_ids:
        return ""
    try:
        with db.tx() as conn:
            url = address(conn, c)
            concerned = _concerned(conn, c, url, person_ids)
    except Exception as e:
        log.warning("could not look up where the figures were sent, to delete the series %s: %s", forget_selector(person_ids),
                    logs.what(e))
        return _still_there(whose, person_ids, "the database didn't say where they went", "a VictoriaMetrics with them")
    left: dict[str, list[int]] = {}
    for at, (theirs, sent) in concerned.items():
        deleted = _delete_series(_whole(at, url), sorted(theirs))
        if missed := sorted(theirs - deleted) if sent else []:
            left[at] = missed
        try:
            with db.tx() as conn:
                _keep_left(conn, at, deleted, missed)
        except Exception as e:
            log.warning("could not note which series are left: %s", logs.what(e))
    return _left_at(left, whose)


def _whole(at: str, url: str) -> str:
    """A noted address, or the one in the settings where it is the same: that may have a password, which isn't noted."""
    return url if at == _plain(url) else at


def ask_again(conn, c) -> None:
    """Delete what is left of people who are gone, each time figures are counted: the series that forget_people couldn't
    delete, for LEFT_DAYS, and those of anyone forgotten or merged away while a push with theirs was on its way. The page
    said once what is left, so nothing is said here."""
    left = cfg.get_state(conn, LEFT) or {}
    if expired := [at for at, was in left.items() if time.time() - was["at"] > LEFT_DAYS * 86400]:
        for at in expired:
            _keep_left(conn, at, left.pop(at)["ids"], [])
    sent = {at: {*there} for at, there in (cfg.get_state(conn, SENT_TO) or {}).items() if there}
    here = {r[0] for r in conn.execute("SELECT id FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL",
                                       ([*set().union(*sent.values())],))}
    url = address(conn, c)
    conn.commit()  # nobody waits while a server is asked
    for at in {**left, **sent}:
        gone = sent.get(at, set()) - here
        if ids := gone | {*left.get(at, {}).get("ids", [])}:
            deleted = _delete_series(_whole(at, url), sorted(ids))
            _keep_left(conn, at, deleted, gone - deleted)
            conn.commit()


def _delete_series(url: str, ids: list[int]) -> set[int]:
    """Delete these people's series at an address, MOST_ASKED people at a time, and return whose are gone. A batch that is
    refused doesn't hold up the next one, but an address that doesn't answer isn't asked again."""
    deleted: set[int] = set()
    asked = 0
    try:
        with httpx.Client(timeout=httpx.Timeout(60, connect=5)) as http:
            while batch := ids[asked:asked + MOST_ASKED]:
                try:
                    # In the body, as an address has less room
                    http.post(f"{url}/api/v1/admin/tsdb/delete_series",
                              data={"match[]": forget_selector(batch)}).raise_for_status()
                    deleted |= {*batch}
                except httpx.HTTPStatusError as e:
                    log.warning("could not delete the series %s at %s: %s", forget_selector(batch), _plain(url),
                                e.response.status_code)
                asked += len(batch)
    except Exception as e:  # a wrong address raises more than httpx's own
        log.warning("could not delete the series %s at %s: %s", forget_selector(ids[asked:]), _plain(url), type(e).__name__)
    if deleted:
        with httpx.Client(timeout=httpx.Timeout(60, connect=5)) as http:
            _refresh(http, url)
    return deleted


def _left_at(left: dict[str, list[int]], whose: str) -> str:
    if not left:
        return ""
    return _still_there(whose, sorted(set().union(*left.values())), f"{' and '.join(left)} didn't answer or refused",
                        "that VictoriaMetrics")


def _keep_left(conn, at: str, deleted, left) -> None:
    """Remember whose series are left at an address, for ask_again: ids only. From then on they aren't
    among those it was sent. By difference and one at a time, so two at once lose none."""
    if not deleted and not left:
        return
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SENT_TO,))
    before = cfg.get_state(conn, LEFT) or {}
    was = before.get(at) or {"ids": []}
    ids = sorted(({*was["ids"]} - {*deleted}) | {*left})
    now = ({**before, at: {"ids": ids, "at": time.time() if left else was["at"]}} if ids
           else {a: w for a, w in before.items() if a != at})
    if now != before:
        cfg.set_state(conn, LEFT, now)
    known = cfg.get_state(conn, SENT_TO) or {}
    if known.get(at) and (now := sorted({*known[at]} - {*deleted, *left})) != known[at]:
        cfg.set_state(conn, SENT_TO, {**known, at: now})


def _still_there(whose: str, person_ids: list[int], why: str, where: str) -> str:
    # The message travels in the page's address, which has room for a few people only.
    series = (f"the series {forget_selector(person_ids)}" if len(person_ids) <= MOST_NAMED
              else "the series that the api container's log names")
    return (f" Still there: {whose} for the Grafana dashboards, because {why}. If you still have {where}, delete "
            f"{series} in it, as the dashboards guide shows.")
