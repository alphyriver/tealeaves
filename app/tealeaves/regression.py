"""Regression check (#86): does a candidate analysis run give the same results as a pinned baseline run?

    python -m tealeaves regression --baseline 41 --candidate 70
    python -m tealeaves regression --baseline 40-52 --candidate 60-72,75 --tolerance 'sentiment.*=0.02'

Every speed-up in 0.7.0 states its expected effect before it is built (identical output, or within a tolerance),
and its PR attaches this check against a pinned baseline run. A run here is a row of analysis_runs; since each
job is its own run, either side may name several runs (ranges and commas), compared as one set.

The report compares:
- Agreement with the reviewing model's labels, for both sides: how the summaries each side wrote compare with the
  conversations the reviewing model labelled for the Checks page (#50, #176). It is reported, not a tolerance: a speed-up that changes
  the output already shows in the model's output below.
- Every metric rollup of the newest rollups run on each side: the change per metric and per person, broken when a
  value moves more than its tolerance. Tolerances are exact (0) unless given with --tolerance METRIC=X, where
  METRIC may use * (the longest matching pattern wins). A metric only the candidate has is new and breaks nothing;
  a metric the candidate lost is broken.
- The model's output: per finding kind, the share of subjects (a conversation, a person) whose findings changed,
  the share of model calls whose reply was valid JSON matching the schema, and the share of ratings whose quote
  passed the quote check. --max-changed KIND=SHARE makes a change share above SHARE a break (off by default,
  since a model's wording may vary between runs).
- Time and tokens: seconds per job type, and tokens and seconds per model call.

The report holds counts and scores only, never message text. It is kept with the candidate run (the newest run on
the candidate side) and linked from that run's page, and the command exits 1 when a tolerance is broken.
"""
from __future__ import annotations

import fnmatch
import json
import math
import re
from collections import Counter, defaultdict
from typing import Any

from psycopg.types.json import Jsonb

EPSILON = 1e-9          # float noise allowed even with a tolerance of 0
TOP_CHANGES = 10        # largest rollup changes listed in the report
FINDING_KINDS = ("summary", "topic", "open_loop", "label", "personality", "self_profile")


class CheckError(ValueError):
    """The runs or tolerances given can't be checked."""


# ---------------------------------------------------------------- input

def parse_runs(conn, spec: str) -> list[int]:
    """'41', '40-52' or '40-52,60' -> the ids of those runs that exist, in order."""
    ids: set[int] = set()
    for part in str(spec).replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise CheckError(f"{spec!r} is not a run number, a range like 40-52, or a list of them")
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if hi < lo:
            lo, hi = hi, lo
        if hi - lo > 100_000:
            raise CheckError(f"{part} spans too many runs")
        ids.update(range(lo, hi + 1))
    found = [r[0] for r in conn.execute("SELECT id FROM analysis_runs WHERE id = ANY(%s) ORDER BY id",
                                        (sorted(ids),)).fetchall()]
    if not found:
        raise CheckError(f"no analysis run {spec}")
    return found


def parse_limits(items: list[str] | None, what: str) -> dict[str, float]:
    """['messages.*=0', 'sentiment.mean=0.02'] -> {pattern: limit}."""
    out: dict[str, float] = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        try:
            limit = float(value)
        except ValueError:
            limit = float("nan")
        if not sep or not key.strip() or math.isnan(limit) or limit < 0:
            raise CheckError(f"{what} {item!r} should look like NAME=NUMBER, with a number of 0 or more")
        out[key.strip()] = limit
    return out


def limit_for(name: str, limits: dict[str, float], default: float | None) -> float | None:
    """The limit of the longest pattern that matches name, else default."""
    hits = [(len(p), v) for p, v in limits.items() if fnmatch.fnmatchcase(name, p)]
    return max(hits)[1] if hits else default


# ---------------------------------------------------------------- the runs on each side

def _side(conn, ids: list[int]) -> dict:
    rows = conn.execute(
        """SELECT id, kind, status, pinned, code_version, config_hash, started_at, finished_at
           FROM analysis_runs WHERE id = ANY(%s) ORDER BY id""", (ids,)).fetchall()
    kinds = Counter(r[1] for r in rows)
    return {
        "runs": ids, "kinds": dict(sorted(kinds.items())),
        "not_finished": [r[0] for r in rows if r[2] != "done"],
        "pinned": [r[0] for r in rows if r[3]],
        "code_versions": sorted({r[4] for r in rows}), "config_hashes": sorted({r[5] for r in rows}),
        "rollups_run": max((r[0] for r in rows if r[1] == "rollups" and r[2] == "done"), default=None),
    }


# ---------------------------------------------------------------- The reviewing model's labels

def label_agreement(conn, base: list[int], cand: list[int]) -> dict:
    """Agreement with the conversations the reviewing model labelled for the Checks page (#50), for the summaries each side wrote.
    A side that wrote no summaries of labelled conversations has no figure."""
    from . import agreement
    labels = agreement.session_labels(conn)
    if not labels:
        return {"available": False, "note": "The reviewing model hasn't labelled any conversations yet."}
    sides = {"baseline": agreement.session_agreement(labels, agreement.summaries_from_runs(conn, base)),
             "candidate": agreement.session_agreement(labels, agreement.summaries_from_runs(conn, cand))}
    if not any(s.get("score") is not None for s in sides.values()):
        return {"available": False, "labelled": len(labels),
                "note": "Neither side summarised enough of the conversations the reviewing model labelled to compare."}
    b, c = sides["baseline"].get("score"), sides["candidate"].get("score")
    out = {"available": True, "labelled": len(labels), **sides,
           "whose": agreement.whose(agreement.label_sources(conn))}
    if b is not None and c is not None:
        out["change"] = round(c - b, 3)
    out["note"] = labels_note(out)
    return out


def _side_words(side: dict) -> str:
    if side.get("score") is None:
        return f"no figure ({side['compared']} of the labelled conversations summarised)"
    return f"{side['score']:.2f} over {side['compared']} conversations"


def labels_note(labels: dict) -> str:
    """One line on agreement: the average rank agreement (Spearman) of the four counts, 1 being the same order as
    the labels."""
    who = labels.get("whose") or "the reviewing model's labels"
    words = (f"Rank agreement with {who} for {labels['labelled']} conversations (1 is the same order as the labels): "
             f"baseline {_side_words(labels['baseline'])}, candidate {_side_words(labels['candidate'])}")
    if "change" in labels:
        words += f", a change of {labels['change']:+.2f}"
    return words + "."


# ---------------------------------------------------------------- rollups

def _rollup_rows(conn, run_id: int) -> dict[tuple, float | None]:
    """Every figure as run run_id left it (#103): the rows written then or earlier that are still current, the
    history rows from then or earlier that a later run replaced, and, for runs from before #103, the full copy the
    history kept of that run."""
    rows = conn.execute(
        """SELECT scope, person_id, chat_id, period, period_start, metric, value FROM metric_rollups
           WHERE run_id <= %(r)s
           UNION ALL
           SELECT scope, person_id, chat_id, period, period_start, metric, value FROM metric_rollups_history
           WHERE run_id <= %(r)s AND replaced_by > %(r)s
           UNION ALL
           SELECT scope, person_id, chat_id, period, period_start, metric, value FROM metric_rollups_history
           WHERE run_id = %(r)s AND replaced_by IS NULL""", {"r": run_id}).fetchall()
    return {r[:6]: r[6] for r in rows}


def _num(v) -> float | None:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def compare_rollups(conn, base_run: int | None, cand_run: int | None, tolerances: dict[str, float]) -> dict:
    if base_run is None or cand_run is None:
        side = "baseline" if base_run is None else "candidate"
        return {"compared": False, "note": f"No finished count of messages (rollups run) on the {side} side."}
    b, c = _rollup_rows(conn, base_run), _rollup_rows(conn, cand_run)
    if not b:
        return {"compared": False, "note": f"Run {base_run} has no rollups kept. Pin a run before a later count "
                                           "replaces its rollups, or raise analysis.rollup_history_runs."}
    base_metrics, cand_metrics = {k[5] for k in b}, {k[5] for k in c}
    per: dict[str, dict] = {}
    changes: list[dict] = []
    for key in sorted(set(b) | set(c), key=lambda k: tuple("" if x is None else str(x) for x in k)):
        metric = key[5]
        if metric not in base_metrics:
            continue  # a new metric: nothing to compare it with
        tol = limit_for(metric, tolerances, 0.0) or 0.0
        m = per.setdefault(metric, {"metric": metric, "rows": 0, "changed": 0, "missing": 0, "added": 0,
                                    "max_change": 0.0, "tolerance": tol})
        m["rows"] += 1
        if key not in c:
            m["missing"] += 1
            continue
        if key not in b:
            m["added"] += 1
            continue
        bv, cv = _num(b[key]), _num(c[key])
        if bv == cv:
            continue
        diff = math.inf if bv is None or cv is None else abs(cv - bv)
        if diff <= EPSILON:
            continue
        m["max_change"] = max(m["max_change"], diff)
        if diff > tol + EPSILON:
            m["changed"] += 1
        changes.append({"metric": metric, "scope": key[0], "person_id": key[1], "chat_id": key[2],
                        "period": key[3], "period_start": str(key[4]), "baseline": bv, "candidate": cv,
                        "change": None if diff == math.inf else diff, "broken": diff > tol + EPSILON})
    for m in per.values():
        m["broken"] = bool(m["changed"] or m["missing"] or m["added"])
        if m["max_change"] == math.inf:
            m["max_change"] = None
    changes.sort(key=lambda x: (not x["broken"], -(x["change"] if x["change"] is not None else math.inf)))
    return {
        "compared": True, "baseline_run": base_run, "candidate_run": cand_run, "rows": sum(m["rows"] for m in per.values()),
        "metrics": sorted(per.values(), key=lambda m: (not m["broken"], m["metric"])),
        "new_metrics": sorted(cand_metrics - base_metrics), "lost_metrics": sorted(base_metrics - cand_metrics),
        "largest_changes": changes[:TOP_CHANGES],
    }


# ---------------------------------------------------------------- model output

def _canonical(payload) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _ratings(obj) -> tuple[int, int]:
    """(ratings, ratings with a quote) anywhere in a payload: a rating is a dict with a score."""
    if isinstance(obj, dict):
        if "score" in obj and not isinstance(obj["score"], (dict, list)):
            return 1, int(bool(obj.get("quote")))
        n = q = 0
        for v in obj.values():
            a, b = _ratings(v)
            n, q = n + a, q + b
        return n, q
    if isinstance(obj, list):
        n = q = 0
        for v in obj:
            a, b = _ratings(v)
            n, q = n + a, q + b
        return n, q
    return 0, 0


def _findings(conn, ids: list[int]) -> dict[str, dict[tuple, Counter]]:
    """{kind: {subject: Counter of canonical payloads}}; a subject is the conversation, person or chat a finding
    is about."""
    out: dict[str, dict[tuple, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for kind, sid, pid, cid, window, payload in conn.execute(
            """SELECT kind, session_id, person_id, chat_id, window_start, payload FROM findings
               WHERE run_id = ANY(%s)""", (ids,)).fetchall():
        out[kind][(sid, pid, cid, str(window) if window else None)][_canonical(payload)] += 1
    return out


def _quotes(found: dict[str, dict[tuple, Counter]]) -> dict:
    n = q = 0
    for subjects in found.values():
        for payloads in subjects.values():
            for text, times in payloads.items():
                a, b = _ratings(json.loads(text))
                n, q = n + a * times, q + b * times
    return {"ratings": n, "with_quote": q, "share": round(q / n, 4) if n else None}


def _validity(conn, ids: list[int]) -> dict:
    total, valid = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE valid) FROM llm_usage WHERE run_id = ANY(%s) AND valid IS NOT NULL",
        (ids,)).fetchone()
    return {"calls": total, "valid": valid, "share": round(valid / total, 4) if total else None}


def compare_findings(conn, base: list[int], cand: list[int], max_changed: dict[str, float]) -> dict:
    b, c = _findings(conn, base), _findings(conn, cand)
    kinds = []
    for kind in sorted(set(b) | set(c)):
        bs, cs = b.get(kind, {}), c.get(kind, {})
        matched = set(bs) & set(cs)
        changed = sum(1 for s in matched if bs[s] != cs[s])
        share = round(changed / len(matched), 4) if matched else None
        limit = limit_for(kind, max_changed, None)
        kinds.append({"kind": kind, "baseline": len(bs), "candidate": len(cs), "matched": len(matched),
                      "changed": changed, "share_changed": share, "only_baseline": len(set(bs) - set(cs)),
                      "only_candidate": len(set(cs) - set(bs)), "max_changed": limit,
                      "broken": limit is not None and share is not None and share > limit + EPSILON})
    return {"kinds": kinds, "json_valid": {"baseline": _validity(conn, base), "candidate": _validity(conn, cand)},
            "quotes": {"baseline": _quotes(b), "candidate": _quotes(c)},
            "traits": trait_agreement(conn, base, cand), "topics": topic_overlap(conn, base, cand)}


def _scores(conn, ids: list[int]) -> dict[tuple, float]:
    """{(kind, person, trait): score} from the ratings (person labels, your profile) these runs wrote."""
    out = {}
    for kind, pid, payload in conn.execute(
            """SELECT kind, person_id, payload FROM findings WHERE run_id = ANY(%s)
                 AND kind IN ('label', 'self_profile') ORDER BY id""", (ids,)).fetchall():
        for trait, v in ((payload or {}).get("big_five") or {}).items():
            if isinstance(v, dict) and isinstance(v.get("score"), (int, float)) and not isinstance(v["score"], bool):
                out[(kind, pid, trait)] = float(v["score"])
    return out


def trait_agreement(conn, base: list[int], cand: list[int]) -> dict:
    """How the trait ratings of the same people compare between the sides (#87): rank agreement (Spearman) over
    every person and trait both rated, and the average gap."""
    from .agreement import spearman
    b, c = _scores(conn, base), _scores(conn, cand)
    both = sorted(set(b) & set(c))
    if len(both) < 2:
        return {"compared": len(both)}
    xs, ys = [b[k] for k in both], [c[k] for k in both]
    rho = spearman(xs, ys)
    return {"compared": len(both), "people": len({k[:2] for k in both}),
            "spearman": round(rho, 3) if rho is not None else None,
            "mean_gap": round(sum(abs(x - y) for x, y in zip(xs, ys)) / len(both), 3)}


def topic_overlap(conn, base: list[int], cand: list[int]) -> dict:
    """For each person with topics on both sides, the share of topic names in common (Jaccard), averaged (#87)."""
    def names(ids):
        out: dict[int, set[str]] = defaultdict(set)
        for pid, name in conn.execute(
                "SELECT person_id, payload->>'name' FROM findings WHERE run_id = ANY(%s) AND kind = 'topic'",
                (ids,)).fetchall():
            if name:
                out[pid].add(name)
        return out
    b, c = names(base), names(cand)
    people = sorted(set(b) & set(c))
    if not people:
        return {"people": 0}
    shares = [len(b[p] & c[p]) / len(b[p] | c[p]) for p in people]
    return {"people": len(people), "overlap": round(sum(shares) / len(shares), 3)}


# ---------------------------------------------------------------- time and tokens

def _time(conn, ids: list[int]) -> dict:
    by_kind = {}
    for kind, n, total in conn.execute(
            """SELECT kind, count(*), sum(extract(epoch FROM finished_at - started_at))
               FROM analysis_runs WHERE id = ANY(%s) AND status = 'done' AND finished_at IS NOT NULL
               GROUP BY kind ORDER BY kind""", (ids,)).fetchall():
        total = float(total or 0)
        by_kind[kind] = {"runs": n, "seconds": round(total, 1), "seconds_per_run": round(total / n, 2) if n else None}
    calls, prompt, completion, seconds = conn.execute(
        """SELECT count(*), avg(prompt_tokens), avg(completion_tokens), avg(seconds)
           FROM llm_usage WHERE run_id = ANY(%s)""", (ids,)).fetchone()
    per_call = {"calls": calls,
                "prompt_tokens": round(float(prompt), 1) if prompt is not None else None,
                "completion_tokens": round(float(completion), 1) if completion is not None else None,
                "seconds": round(float(seconds), 2) if seconds is not None else None}
    return {"by_kind": by_kind, "per_call": per_call}


def compare_status(conn, base: list[int], cand: list[int]) -> dict:
    """How far each metric had been checked (#36) as of the newest run on each side, and which statuses changed.
    Reported, never a break: a status moves with the checks, not with the analysis."""
    from . import check_status
    before, after = check_status.as_of(conn, max(base)), check_status.as_of(conn, max(cand))
    def said(key, statuses):
        return check_status.status_words(key, statuses[key]) if key in statuses else "none stored"

    changed = [{"metric": m.key, "name": m.name, "before": said(m.key, before), "after": said(m.key, after)}
               for m in check_status.REGISTRY if before.get(m.key) != after.get(m.key)]
    return {"metrics": len(check_status.REGISTRY), "baseline": len(before), "candidate": len(after),
            "changed": changed}


# ---------------------------------------------------------------- the check

def check(conn, baseline: str, candidate: str, tolerances: dict[str, float] | None = None,
          max_changed: dict[str, float] | None = None) -> dict:
    tolerances, max_changed = tolerances or {}, max_changed or {}
    base, cand = parse_runs(conn, baseline), parse_runs(conn, candidate)
    if set(base) & set(cand):
        raise CheckError("the baseline and the candidate share runs " + ", ".join(map(str, sorted(set(base) & set(cand)))))
    bside, cside = _side(conn, base), _side(conn, cand)
    report: dict[str, Any] = {
        "baseline": {"given": str(baseline), **bside}, "candidate": {"given": str(candidate), **cside},
        "tolerances": tolerances, "max_changed": max_changed,
        "labels": label_agreement(conn, base, cand),
        "rollups": compare_rollups(conn, bside["rollups_run"], cside["rollups_run"], tolerances),
        "findings": compare_findings(conn, base, cand, max_changed),
        "time": {"baseline": _time(conn, base), "candidate": _time(conn, cand)},
        "status": compare_status(conn, base, cand),
    }
    notes = []
    if not bside["pinned"]:
        notes.append("The baseline isn't pinned, so a later run may already have replaced some of its output.")
    if bside["not_finished"] or cside["not_finished"]:
        notes.append("Some runs didn't finish: " + ", ".join(map(str, bside["not_finished"] + cside["not_finished"])) + ".")
    if bside["config_hashes"] != cside["config_hashes"]:
        notes.append("The two sides ran with different settings.")
    report["notes"] = notes
    broken = []
    for m in report["rollups"].get("metrics", []):
        if m["broken"]:
            parts = []
            if m["changed"]:
                parts.append(f"{m['changed']:,} of {m['rows']:,} values moved more than {m['tolerance']:g}"
                             + (f" (largest {m['max_change']:g})" if m["max_change"] is not None else ""))
            if m["missing"]:
                parts.append(f"{m['missing']:,} missing")
            if m["added"]:
                parts.append(f"{m['added']:,} added")
            broken.append(f"{m['metric']}: " + ", ".join(parts))
    for metric in report["rollups"].get("lost_metrics", []):
        broken.append(f"{metric}: the candidate has none")
    for k in report["findings"]["kinds"]:
        if k["broken"]:
            broken.append(f"{k['kind']}: {k['share_changed']:.1%} of subjects changed, limit {k['max_changed']:.1%}")
    report["broken"] = broken
    report["passed"] = not broken
    return report


def save(conn, report: dict) -> int:
    """Keep the report with the candidate run: the newest run on the candidate side."""
    return conn.execute(
        """INSERT INTO regression_reports (baseline, candidate, baseline_runs, candidate_runs, candidate_run, passed,
                                           tolerances, report)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (report["baseline"]["given"], report["candidate"]["given"], report["baseline"]["runs"],
         report["candidate"]["runs"], max(report["candidate"]["runs"]), report["passed"],
         Jsonb({"tolerances": report["tolerances"], "max_changed": report["max_changed"]}),
         Jsonb(json.loads(json.dumps(report, default=str)))),
    ).fetchone()[0]


def reports_for(conn, run_id: int) -> list[dict]:
    """Reports that checked a run as the candidate, newest first."""
    rows = conn.execute(
        """SELECT id, baseline, candidate, passed, created_at, jsonb_array_length(report->'broken')
           FROM regression_reports WHERE %s = ANY(candidate_runs) ORDER BY id DESC""", (run_id,)).fetchall()
    return [{"id": r[0], "baseline": r[1], "candidate": r[2], "passed": r[3], "at": r[4], "broken": r[5]} for r in rows]


def get_report(conn, report_id: int) -> dict | None:
    row = conn.execute("SELECT report, created_at, id FROM regression_reports WHERE id = %s", (report_id,)).fetchone()
    if row is None:
        return None
    return {**row[0], "created_at": row[1], "id": row[2]}


# ---------------------------------------------------------------- text

def _runs_text(ids: list[int], given: str) -> str:
    return f"run {ids[0]}" if len(ids) == 1 else f"runs {given} ({len(ids)} runs)"


def _pct(share) -> str:
    return "n/a" if share is None else f"{share:.1%}"


def format_text(report: dict) -> str:
    b, c = report["baseline"], report["candidate"]
    lines = [f"Regression check: {_runs_text(c['runs'], c['given'])} against {_runs_text(b['runs'], b['given'])}"
             + (" (pinned)" if b["pinned"] and len(b["pinned"]) == len(b["runs"]) else ""),
             ("Passed: every tolerance held." if report["passed"]
              else f"Failed: {len(report['broken'])} tolerance{'s' if len(report['broken']) != 1 else ''} broken."), ""]
    lines += [f"Note: {n}" for n in report["notes"]] + ([""] if report["notes"] else [])
    lines += [f"The reviewing model's labels: {report['labels']['note']}", ""]
    r = report["rollups"]
    if r["compared"]:
        lines.append(f"Counts (rollups run {r['baseline_run']} against {r['candidate_run']}), {r['rows']:,} values:")
        for m in r["metrics"]:
            if m["broken"] or m["max_change"]:
                lines.append(f"  {m['metric']}: {m['changed']:,} of {m['rows']:,} beyond {m['tolerance']:g}"
                             f", largest change {m['max_change'] if m['max_change'] is not None else 'a value appeared or went'}"
                             + (f", {m['missing']:,} missing" if m["missing"] else "")
                             + (f", {m['added']:,} added" if m["added"] else "") + (" BROKEN" if m["broken"] else ""))
        same = sum(1 for m in r["metrics"] if not m["broken"] and not m["max_change"])
        lines.append(f"  {same} of {len(r['metrics'])} metrics identical.")
        if r["new_metrics"]:
            lines.append("  New in the candidate: " + ", ".join(r["new_metrics"]))
        if r["lost_metrics"]:
            lines.append("  Missing from the candidate: " + ", ".join(r["lost_metrics"]))
    else:
        lines.append(f"Counts: {r['note']}")
    lines.append("")
    f = report["findings"]
    if f["kinds"]:
        lines.append("Model output (subjects are conversations or people):")
        for k in f["kinds"]:
            lines.append(f"  {k['kind']}: {k['matched']:,} on both sides, {k['changed']:,} changed ({_pct(k['share_changed'])})"
                         f", {k['only_baseline']:,} only in the baseline, {k['only_candidate']:,} only in the candidate"
                         + (" BROKEN" if k["broken"] else ""))
    else:
        lines.append("Model output: neither side wrote any.")
    jv, q = f["json_valid"], f["quotes"]
    lines.append(f"  Valid JSON: baseline {_pct(jv['baseline']['share'])} of {jv['baseline']['calls']:,} calls, "
                 f"candidate {_pct(jv['candidate']['share'])} of {jv['candidate']['calls']:,}")
    lines.append(f"  Quotes kept: baseline {_pct(q['baseline']['share'])} of {q['baseline']['ratings']:,} ratings, "
                 f"candidate {_pct(q['candidate']['share'])} of {q['candidate']['ratings']:,}")
    tr, tp = f.get("traits", {}), f.get("topics", {})
    if tr.get("spearman") is not None:
        lines.append(f"  Trait ratings: rank agreement {tr['spearman']:.2f} over {tr['compared']:,} ratings of "
                     f"{tr['people']} people, off by {tr['mean_gap']:g} on average")
    if tp.get("people"):
        lines.append(f"  Topics: {tp['overlap']:.0%} of names in common, averaged over {tp['people']} people")
    st = report.get("status")
    if st:
        lines += ["", f"Check status: {len(st['changed'])} of {st['metrics']} metrics changed"
                  + (":" if st["changed"] else ".")]
        lines += [f"  {x['name']}: {x['before']} to {x['after']}" for x in st["changed"]]
    lines += ["", "Time and tokens:"]
    t = report["time"]
    for kind in sorted(set(t["baseline"]["by_kind"]) | set(t["candidate"]["by_kind"])):
        bk, ck = t["baseline"]["by_kind"].get(kind), t["candidate"]["by_kind"].get(kind)
        fmt = lambda x: f"{x['seconds']:g} s over {x['runs']} run{'s' if x['runs'] != 1 else ''}" if x else "none"  # noqa: E731
        lines.append(f"  {kind}: baseline {fmt(bk)}, candidate {fmt(ck)}")
    for side in ("baseline", "candidate"):
        pc = t[side]["per_call"]
        if pc["calls"]:
            lines.append(f"  Per model call, {side}: {pc['prompt_tokens']} prompt tokens, {pc['completion_tokens']} "
                         f"reply tokens, {pc['seconds']} s, over {pc['calls']:,} calls")
    if report["broken"]:
        lines += ["", "Broken:"] + [f"  - {x}" for x in report["broken"]]
    return "\n".join(lines)
