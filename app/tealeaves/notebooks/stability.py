# %% [markdown]
# # Stability across halves and repeat passes (#9)
#
# Two ways a metric can hold up without a second rater. Halves: how alike it ranks people in the earlier and
# later halves of each history (#38). Repeat passes: how alike the trait ratings and topics come out when the
# same jobs run again, from the regression checks (#86). Read through the dashboards' role only. Run it with
# `python -m tealeaves.notebooks.stability` in the app container, or open it as a notebook.

# %%
from __future__ import annotations

from tealeaves import check_status
from tealeaves.notebooks import _ro

HALVES = """SELECT DISTINCT ON (metric) metric, status, figure, run_id, at FROM metric_status
            ORDER BY metric, id DESC"""
CHECKS = """SELECT id, baseline, candidate, passed, report->'findings'->'traits', report->'findings'->'topics',
                   created_at
            FROM regression_reports ORDER BY id DESC LIMIT %s"""
RECENT_CHECKS = 10


def halves(conn) -> list[dict]:
    _ro.check_role(conn)
    return [{"metric": m, "status": s, "figure": f or {}, "run_id": r, "at": a}
            for m, s, f, r, a in conn.execute(HALVES).fetchall() if s in ("stable", "unstable")]


def repeat_passes(conn, limit: int = RECENT_CHECKS) -> list[dict]:
    _ro.check_role(conn)
    return [{"id": i, "baseline": b, "candidate": c, "passed": p, "traits": t or {}, "topics": tp or {}, "at": a}
            for i, b, c, p, t, tp, a in conn.execute(CHECKS, (limit,)).fetchall()]


def _num(v, digits: int = 2) -> str:
    return "" if v is None else f"{v:.{digits}f}"


def report(conn) -> str:
    names = {m.key: m.name for m in check_status.REGISTRY}
    lines = ["# Stability across halves and repeat passes", "", "## Halves", ""]
    held = halves(conn)
    if held:
        lines += ["| Metric | Status | Checked | rho | People | Run |", "| --- | --- | --- | --- | --- | --- |"]
        for h in held:
            for c in h["figure"].get("checks") or [{}]:
                lines.append(f"| {names.get(h['metric'], h['metric'])} | {check_status.STATUSES[h['status']]} | "
                             f"{c.get('field', '')} | {_num(c.get('rho'))} | {c.get('n', '')} | {h['run_id'] or ''} |")
    else:
        lines.append("No metric has a halves check yet: it needs a count of messages with enough people.")
    lines += ["", "## Repeat passes", ""]
    passes = repeat_passes(conn)
    if passes:
        lines += ["| Check | Baseline | Candidate | Passed | Trait rho | Mean gap | People | Topic overlap |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for p in passes:
            t, tp = p["traits"], p["topics"]
            lines.append(f"| {p['id']} | {p['baseline']} | {p['candidate']} | {'yes' if p['passed'] else 'no'} | "
                         f"{_num(t.get('spearman'))} | {_num(t.get('mean_gap'))} | {t.get('people', '')} | "
                         f"{_num(tp.get('overlap'))} |")
    else:
        lines.append("No regression check yet: run `tealeaves regression --baseline N --candidate M` first.")
    return "\n".join(lines) + "\n"


# %%
if __name__ == "__main__":
    with _ro.connect() as conn:
        print(report(conn))
