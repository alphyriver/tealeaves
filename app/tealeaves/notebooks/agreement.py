# %% [markdown]
# # The local model against the reviewing model (#9)
#
# For each metric a model makes, how far the local model and the reviewing model agree, from the newest check status (#36):
# rank agreement (Spearman's rho) over people or conversations, or Cohen's kappa for a label. Read through the
# dashboards' role only. Run it with `python -m tealeaves.notebooks.agreement` in the app container, or open it
# as a notebook. Write the question and what you expect on the Findings page first.

# %%
from __future__ import annotations

from tealeaves import check_status
from tealeaves.notebooks import _ro

LATEST = """SELECT DISTINCT ON (metric) metric, status, figure, run_id, at FROM grafana.metric_status
            ORDER BY metric, id DESC"""
COMPARED = ("agree", "disagree", "unchecked")  # metrics a model makes; the rest are counts or word lists


def latest(conn) -> list[dict]:
    """The newest status of each metric a model makes, in the order the check status lists them."""
    _ro.check_role(conn)
    got = {m: {"metric": m, "status": s, "figure": f or {}, "run_id": r, "at": a}
           for m, s, f, r, a in conn.execute(LATEST).fetchall()}
    order = [m.key for m in check_status.REGISTRY]
    return [got[k] for k in order if k in got and got[k]["status"] in COMPARED]


def _figure(check: dict) -> str:
    if check.get("kappa") is not None:
        return f"kappa {check['kappa']:.2f}"
    if check.get("rho") is not None:
        return f"rho {check['rho']:.2f}"
    return "too few to compare"


def report(conn) -> str:
    rows = latest(conn)
    names = {m.key: m.name for m in check_status.REGISTRY}
    if not rows:
        return "# The local model against the reviewing model\n\nNo metric a model makes has a check status yet.\n"
    run = max((r["run_id"] for r in rows if r["run_id"]), default=None)
    when = max(r["at"] for r in rows).astimezone(_ro.zone(conn))
    counts = {s: sum(r["status"] == s for r in rows) for s in COMPARED}
    lines = ["# The local model against the reviewing model", "",
             f"Check status as of run {run}, {when:%-d %b %Y}: {counts['agree']} agree, "
             f"{counts['disagree']} disagree, {counts['unchecked']} not checked yet.", "",
             "| Metric | Status | Compared | Figure | Number |", "| --- | --- | --- | --- | --- |"]
    for r in rows:
        checks = r["figure"].get("checks") or [{}]
        for c in checks:
            number = f"{c['n']} {c.get('unit', '')}".strip() if c.get("n") is not None else ""
            lines.append(f"| {names.get(r['metric'], r['metric'])} | {check_status.status_words(r['metric'], r['status'])} | "
                         f"{c.get('field', '')} | {_figure(c) if c else ''} | {number} |")
    return "\n".join(lines) + "\n"


# %%
if __name__ == "__main__":
    with _ro.connect() as conn:
        print(report(conn))
