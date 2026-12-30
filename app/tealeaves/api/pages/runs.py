"""Runs, Findings and the comparison reports."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import analysis_log, config as cfg, db, regression, runs
from .. import guard
from .shared import _go, _int_or_none, _paged, render, RowsOf

router = APIRouter()


def _run_back(back: str | None, run_id: int, said: str) -> RedirectResponse:
    """Back to the page a run's form was on, else the run's own page, with what happened."""
    to, _, frag = guard.local_path(back, f"/runs/{run_id}").partition("#")
    return _go(f"{to}{'&' if '?' in to else '?'}msg={quote_plus(said)}" + (f"#{frag}" if frag else ""), "/runs")


@router.get("/runs", response_class=HTMLResponse)
def runs_page(request: Request, show: str = "all"):
    """Every analysis run, newest first; show narrows it to pinned runs or one kind."""
    if show not in runs.RUN_SHOWS:
        show = "all"
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        paged = _paged(request, runs.count_runs(conn, show))
        rows = runs.list_runs(conn, tz, show, paged["size"], paged["offset"])
    return render(request, "runs.html", runs=rows, paged=paged, show=show, kinds=list(runs.RUN_KINDS.items()))


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int):
    from ... import run_export

    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        run = runs.get_run(conn, run_id, tz)
        checks = regression.reports_for(conn, run_id) if run else []
        logged = analysis_log.entries(conn, tz, run_id) if run else []
    if run is None:
        return RedirectResponse("/runs?error=No+such+run.", status_code=303)
    for ch in checks:
        ch["at"] = ch["at"].astimezone(tz)
    runs_dir = c.get("exports.runs_dir") or "/data/runs"
    return render(request, "run.html", r=run, note_max=runs.NOTE_MAX, checks=checks, logged=logged,
                  runs_dir=runs_dir, exported=run_export.exported(runs_dir, run_id))


@router.post("/runs/{run_id}/pin")
def run_pin(run_id: int, pinned: str = Form("yes"), note: str | None = Form(None), back: str | None = Form(None)):
    """Pin or unpin a run. A note sent with it replaces the run's note; without one the note is kept."""
    with db.tx() as conn:
        if note is None:
            row = conn.execute("SELECT notes FROM analysis_runs WHERE id = %s", (run_id,)).fetchone()
            note = row[0] if row else None
        found = runs.set_pin(conn, run_id, pinned == "yes", note)
    if not found:
        return RedirectResponse("/runs?error=No+such+run.", status_code=303)
    said = f"Pinned run {run_id}." if pinned == "yes" else f"Unpinned run {run_id}."
    return _run_back(back, run_id, said)


@router.post("/runs/{run_id}/export")
def run_export_route(run_id: int, back: str | None = Form(None)):
    """Write a pinned run's rollups and findings to Parquet files under exports.runs_dir (#9)."""
    from ... import run_export

    with db.tx() as conn:
        c = cfg.Config.load(conn)
        try:
            out = run_export.export_run(conn, run_id, c.get("exports.runs_dir") or "/data/runs",
                                        cfg.tz(c))
        except run_export.ExportError as e:
            return _go(f"/runs/{run_id}?error={quote_plus(str(e))}", "/runs")
    rows = sum(f["rows"] for f in out["files"].values())
    said = f"Exported run {run_id}: {rows} rows in {Path(out['folder']).name}."
    return _run_back(back, run_id, said)


@router.get("/findings", response_class=HTMLResponse)
def findings_page(request: Request, run: str | None = None, entry: str = ""):
    """Findings (#9): questions with what you expected, written before looking, and what you found. ?entry=<id> opens the
    page of the list which has that one."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        count = analysis_log.counts(conn)
        paged = _paged(request, count["entries"], at=analysis_log.place(conn, _int_or_none(entry)))
        entries = analysis_log.entries(conn, tz, limit=paged["size"], offset=paged["offset"])
        choices = analysis_log.run_choices(conn, tz)
        recent_runs = runs.status_runs(conn, tz)
        runs_total = conn.execute("SELECT count(*) FROM analysis_runs").fetchone()[0]
    return render(request, "findings.html", entries=entries, paged=paged, choices=choices, counts=count, chosen=_int_or_none(run),
                  runs=recent_runs, runs_total=runs_total,
                  limits={"question": analysis_log.QUESTION_MAX, "expectation": analysis_log.EXPECTATION_MAX,
                          "finding": analysis_log.FINDING_MAX})


def _findings_back(said: str, key: str = "msg", entry: int | None = None, rows_of: dict | None = None) -> RedirectResponse:
    """Back to Findings: to the page of the list that has entry, or the one a form came from."""
    keep = {key: said, "entry": entry, **(rows_of or {})}
    return RedirectResponse("/findings?" + urlencode({k: v for k, v in keep.items() if v}) + (f"#entry-{entry}" if entry else ""),
                            status_code=303)


@router.post("/findings")
def findings_add(question: str = Form(""), expectation: str = Form(""), run: str | None = Form(None)):
    try:
        with db.tx() as conn:
            eid = analysis_log.add(conn, question, expectation, _int_or_none(run))
    except analysis_log.LogError as e:
        return _findings_back(str(e), "error")
    return _findings_back("Saved. Write what you found once you have looked.", entry=eid)


@router.post("/findings/{entry_id}/finding")
def findings_found(entry_id: int, rows_of: RowsOf, finding: str = Form(""), run: str | None = Form(None)):
    try:
        with db.tx() as conn:
            found = analysis_log.record_finding(conn, entry_id, finding, _int_or_none(run))
    except analysis_log.LogError as e:
        return _findings_back(str(e), "error", entry_id, rows_of)
    if not found:
        return _findings_back("No such entry.", "error")
    return _findings_back("Finding saved." if finding.strip() else "Finding cleared.", entry=entry_id, rows_of=rows_of)


@router.post("/findings/{entry_id}/delete")
def findings_delete(entry_id: int, rows_of: RowsOf):
    with db.tx() as conn:
        gone = analysis_log.delete(conn, entry_id)
    return _findings_back("Entry deleted." if gone else "No such entry.", "msg" if gone else "error", rows_of=rows_of)


@router.get("/regression/{report_id}", response_class=HTMLResponse)
def regression_page(request: Request, report_id: int):
    """One regression check (#86): a candidate run compared with a pinned baseline run."""
    with db.tx() as conn:
        rep = regression.get_report(conn, report_id)
        if rep is None:
            return RedirectResponse("/findings?error=No+such+regression+check.", status_code=303)
        tz = cfg.tz(cfg.Config.load(conn))
        ids = {x["person_id"] for x in rep["rollups"].get("largest_changes", []) if x.get("person_id")}
        names = dict(conn.execute("SELECT id, display_name FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL",
                                  (sorted(ids),)).fetchall()) if ids else {}
    return render(request, "regression.html", rep=rep, names=names, at=rep["created_at"].astimezone(tz),
                  kind_names=runs.RUN_KINDS)
