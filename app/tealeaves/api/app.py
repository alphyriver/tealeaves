"""Small web UI (FastAPI + HTMX): import status, people to track or exclude, skipped chats, settings,
The reviewing model payload approvals, the outbound log and life-event annotations.

Every page needs a signed-in session (signin.py, #6): the built-in admin, or an OIDC account an admin has let
in. With API_TRUSTED_PROXIES and API_AUTH_HEADER set, requests that skip the proxy are also refused (see guard.py).
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlencode
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from .. import config as cfg
from .. import chats as chat_store
from .. import logs, people_actions, people_merge
from ..privacy import forget as forget_store
from .. import checks as check_store
from .. import ask as ask_store
from .. import llm as llm_client
from .. import analysis_log, auth, check_status, db, eligible, health, jobs, photos, rebuild, regression, runs, traits
from ..analysis import tiny
from ..analysis.sessions import SUMMARY_READ
from ..mcp_server import tokens
from ..metrics import push
from ..privacy import gate, outbound
from ..privacy.anonymiser import TOKEN_RE, Anonymiser
from . import chats_page, errors, figures, guard, overview, settings_page, signin
from .. import telegram_account as tg

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
app = FastAPI(title="tealeaves", docs_url=None, redoc_url=None)
app.add_middleware(signin.SignInGate)          # innermost: runs after the two checks below
app.add_middleware(guard.SameOriginPosts)
app.add_middleware(guard.ProxyGuard, **guard.from_env())
app.add_middleware(guard.SecurityHeaders)       # outermost: every response gets them, refusals included
app.include_router(signin.router)


class Assets(StaticFiles):
    """Static files with explicit caching. Pages link the stylesheet and script as /static/<path>?v=<content
    hash> (see asset()), so a versioned URL never changes meaning and can be kept for a year. Anything fetched
    without ?v= is revalidated on every use (the ETag makes that a 304), so a deploy is never hidden behind a
    copy the browser kept from the last release."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


@functools.cache
def asset(path: str) -> str:
    """The URL of a static file, carrying a hash of its contents so each release's copy has its own address."""
    digest = hashlib.sha256((HERE / "static" / path).read_bytes()).hexdigest()[:12]
    return f"/static/{path}?v={digest}"


app.mount("/static", Assets(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["asset"] = asset
errors.install(app, templates, {k.decode(): v.decode() for k, v in guard.HEADERS})


def highlight(text: str) -> Markup:
    """Escape text and mark every pseudonym token so you can see what was replaced."""
    out = escape(text)
    return Markup(TOKEN_RE.sub(lambda m: f'<mark class="tok">{m.group(0)}</mark>', str(out)))


templates.env.filters["highlight"] = highlight
templates.env.filters["initials"] = photos.initials
templates.env.filters["pretty"] = lambda v: json.dumps(v, ensure_ascii=False, indent=2)


# The people you track: your own row is tracked too (it carries your side of every chat), so it is left out,
# with anyone excluded or forgotten.
TRACKED_PEOPLE = """SELECT count(*) FROM persons
    WHERE tracked AND NOT excluded AND forgotten_at IS NULL
      AND id IS DISTINCT FROM (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')"""


def render(request: Request, name: str, **ctx):
    with db.tx() as conn:
        pending, tracked, events = conn.execute(
            f"""SELECT (SELECT count(*) FROM outbound_pending WHERE status = 'pending'),
                      ({TRACKED_PEOPLE}),
                      (SELECT count(*) FROM annotations WHERE kind = 'life_event')""").fetchone()
        new = overview.new_chats(conn, cfg.Config.load(conn))
    nav = {"tracked": tracked, "new_chats": new, "events": events}
    return templates.TemplateResponse(request, name, {"pending_approvals": pending, "nav": nav, **ctx})


@app.on_event("startup")
def startup():
    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        auth.ensure_builtin(conn)
        if auth.builtin_on(conn) and auth.builtin_password() is None:
            log.warning("the built-in admin can't sign in: secrets/admin_password is missing or too short")


@app.get("/healthz")
def healthz():
    return {"ok": True}


def _problems(conn, tz) -> list[dict]:
    """What has paused work and needs saying (#56): Telegram signed out, Telegram asking to wait, a one-off job
    holding the GPU (#78), the model server not answering."""
    out = []
    now = datetime.now(tz)
    if tg.signed_out_at(conn) and tg.state(tg.DbStore(conn)) != "logged_in":
        out.append({"kind": "signed_out"})
    flood = cfg.get_state(conn, "telegram_flood_wait")
    if flood:
        try:
            until = datetime.fromisoformat(flood["until"]).astimezone(tz)
        except (KeyError, TypeError, ValueError):
            until = None
        if until and until > now:
            out.append({"kind": "flood", "until": _since_day(until, now),  # after midnight, with its date
                        "minutes": max(1, round((until - now).total_seconds() / 60))})
    hold = _gpu_paused(conn, tz)
    if hold:
        out.append(hold)
    ms = health.state(conn)
    if ms["down_since"]:
        out.append({"kind": "model", "since": ms["down_since"].astimezone(tz),
                    "last_ok": _since_day(ms["last_ok"].astimezone(tz), now) if ms["last_ok"] else None})
    return out


def _gpu_paused(conn, tz) -> dict | None:
    """The notice for a one-off job holding the GPU queue (#78), or None while nothing holds it."""
    hold = jobs.gpu_hold(conn)
    if not hold:
        return None
    return {"kind": "gpu_hold", "by": hold["by"], "until": _since_day(hold["until"].astimezone(tz), datetime.now(tz))}


BACKUP_STALE_DAYS = 2      # a backup older than this is a warning on Status (#4)
BACKUP_STUCK_HOURS = 6     # a backup still marked running after this was stopped before it finished


def _size(n: int) -> str:
    """Bytes as the Status page says them: 1.2 GB, 340 MB, 12 KB."""
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2)):
        if n >= size:
            return f"{n / size:.1f} {unit}" if n < 10 * size else f"{n / size:,.0f} {unit}"
    return f"{max(1, round(n / 1024)):,} KB"


def _backup(conn, tz) -> dict:
    """Where the nightly backups stand (#4): the newest good one, and whether the newest try failed or it is too old.
    kind is none (no backup has ever been tried), ok, failed or stale."""
    rows = conn.execute(
        """SELECT status, started_at, finished_at, bytes, error,
                  status = 'running' AND started_at < now() - make_interval(hours => %s)
           FROM backups ORDER BY started_at DESC, id DESC LIMIT 50""", (BACKUP_STUCK_HOURS,)).fetchall()
    if not rows:
        return {"kind": "none"}
    now = datetime.now(tz)
    good = next((r for r in rows if r[0] == "done"), None)
    out = {"last_ok": _day_and_time(good[2].astimezone(tz), now) if good else None,
           "size": _size(good[3] or 0) if good else None}
    newest = next((r for r in rows if r[0] != "running" or r[5]), None)  # a try that has ended
    if newest and newest is not good and (good is None or newest[1] > good[1]):
        error = "it stopped before it finished" if newest[5] else (newest[4] or "no reason was recorded")
        return {**out, "kind": "failed", "error": error}
    if good is None:
        return {**out, "kind": "running"}
    days = (now - good[2].astimezone(tz)).days
    if days >= BACKUP_STALE_DAYS:
        return {**out, "kind": "stale", "days": days}
    return {**out, "kind": "ok"}


def _day_and_time(then: datetime, now: datetime) -> str:
    """today at 02:30, yesterday at 02:30, or 18 Dec at 02:30."""
    days = (now.date() - then.date()).days
    day = "today" if days == 0 else "yesterday" if days == 1 else f"{then:%-d %b}"
    return f"{day} at {then:%H:%M}"


def _since_day(then: datetime, now: datetime) -> str:
    """A time today as 20:31, one on another day, earlier or later, as 18 Dec, 20:31."""
    return f"{then:%H:%M}" if then.date() == now.date() else f"{then:%-d %b, %H:%M}"


@app.post("/model-server/check")
def model_server_check():
    """Ask the worker to try the model server at once instead of waiting out the minute."""
    with db.tx() as conn:
        health.check_now(conn)
    return RedirectResponse("/status?msg=" + quote_plus("Asked the worker to try the model server now. This page "
                                                   "updates when it answers."), status_code=303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    """The Overview (#222): what waits for you and what changed since your last visit."""
    account = request.state.account if hasattr(request.state, "account") else None
    live = request.headers.get("x-tealeaves-live") == "1" or "hx-request" in request.headers
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        now = datetime.now(tz)
        since = None if live else overview.visit(conn, account and account.get("id"), now)
        view = overview.build(conn, c, tz, since, now)
        paused = _problems(conn, tz)
    return render(request, "overview.html", o=view, paused=paused)


@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request):
    """The worker's steps, problems, backups, coverage and the job queue: Status, under System."""
    with db.tx() as conn:
        q = conn.execute(
            """SELECT queue, status, count(*) FROM jobs WHERE status <> 'done' OR finished_at > now() - interval '1 day'
               GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
        # A failed job whose same work (its dedupe key) has finished since needs no look: it was redone.
        failed = conn.execute(
            """SELECT id, type, scope, attempts, last_error FROM jobs f WHERE status = 'failed'
               AND NOT EXISTS (SELECT 1 FROM jobs d WHERE d.dedupe_key = f.dedupe_key AND d.id > f.id
                                 AND d.status = 'done')
               ORDER BY id DESC LIMIT 20""").fetchall()
        counts = conn.execute(
            f"""SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM chats WHERE skipped_reason IS NULL AND NOT excluded AND deleted_at IS NULL),
                      (SELECT count(*) FROM chats WHERE skipped_reason IS NOT NULL),
                      ({TRACKED_PEOPLE}), (SELECT count(*) FROM sessions),
                      (SELECT count(*) FROM findings WHERE superseded_by IS NULL)""").fetchone()
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        pictures = photos.status(conn, c)
        steps = figures.pipeline(conn)
        cover = figures.coverage(conn, datetime.now(tz).date())
        whose = _job_people(conn, failed)
        imports_any = conn.execute("SELECT EXISTS (SELECT 1 FROM imports)").fetchone()[0]
        paused = _problems(conn, tz)
        creds = tg.api_credentials() is not None
        backup = _backup(conn, tz)
        collation = [f"{n}: set up with {old}, the server has {new}" for n, old, new in db.collation_mismatches(conn)]
    problems = [{"id": f[0], "what": JOB_WHAT.get(f[1], f[1].replace("_", " ").capitalize()), "who": whose.get(f[0]),
                 "tries": f[3], "error": (f[4] or "").strip().splitlines()[0][:240] if f[4] else ""} for f in failed]
    return render(request, "status.html", queues=q, failed=problems, counts=counts, steps=steps, cover=cover,
                  paused=paused, creds=creds, backup=backup, collation=collation, imports_any=imports_any,
                  pictures=pictures, env=cfg.from_env())


def _go(to: str, default: str) -> RedirectResponse:
    """Open a page after a form, where part of its address came with the request: default if that isn't on this site."""
    return RedirectResponse(guard.local_path(to, default), status_code=303)


def _run_back(back: str | None, run_id: int, said: str) -> RedirectResponse:
    """Back to the page a run's form was on, else the run's own page, with what happened."""
    to, _, frag = guard.local_path(back, f"/runs/{run_id}").partition("#")
    return _go(f"{to}{'&' if '?' in to else '?'}msg={quote_plus(said)}" + (f"#{frag}" if frag else ""), "/runs")


@app.get("/runs", response_class=HTMLResponse)
def runs_page(request: Request, page: int = 1, show: str = "all"):
    """Every analysis run, newest first, 50 to a page; show narrows it to pinned runs or one kind."""
    if show not in runs.RUN_SHOWS:
        show = "all"
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        total = runs.count_runs(conn, show)
        pages = max(1, -(-total // runs.RUNS_PAGE))
        page = min(max(page, 1), pages)
        rows, total = runs.list_runs(conn, tz, show, runs.RUNS_PAGE, (page - 1) * runs.RUNS_PAGE)
    return render(request, "runs.html", runs=rows, total=total, page=page, pages=pages, show=show,
                  kinds=list(runs.RUN_KINDS.items()), first=(page - 1) * runs.RUNS_PAGE + 1,
                  last=(page - 1) * runs.RUNS_PAGE + len(rows))


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int):
    from .. import run_export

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


@app.post("/runs/{run_id}/pin")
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


@app.post("/runs/{run_id}/export")
def run_export_route(run_id: int, back: str | None = Form(None)):
    """Write a pinned run's rollups and findings to Parquet files under exports.runs_dir (#9)."""
    from .. import run_export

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


def _int_or_none(value: str | None) -> int | None:
    """A number from a form or an address, or None. Plain digits only, since isdigit() alone also takes characters
    int() doesn't, such as a superscript two, and few enough to fit an id (#365)."""
    value = (value or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 18 else None


@app.get("/findings", response_class=HTMLResponse)
def findings_page(request: Request, run: str | None = None):
    """Findings (#9): questions with what you expected, written before looking, and what you found."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        entries = analysis_log.entries(conn, tz)
        choices = analysis_log.run_choices(conn, tz)
        count = analysis_log.counts(conn)
        recent_runs = runs.status_runs(conn, tz)
        runs_total = conn.execute("SELECT count(*) FROM analysis_runs").fetchone()[0]
    return render(request, "findings.html", entries=entries, choices=choices, counts=count, chosen=_int_or_none(run),
                  runs=recent_runs, runs_total=runs_total,
                  limits={"question": analysis_log.QUESTION_MAX, "expectation": analysis_log.EXPECTATION_MAX,
                          "finding": analysis_log.FINDING_MAX})


def _findings_back(said: str, key: str = "msg", entry: int | None = None) -> RedirectResponse:
    return RedirectResponse(f"/findings?{key}={quote_plus(said)}" + (f"#entry-{entry}" if entry else ""), status_code=303)


@app.post("/findings")
def findings_add(question: str = Form(""), expectation: str = Form(""), run: str | None = Form(None)):
    try:
        with db.tx() as conn:
            eid = analysis_log.add(conn, question, expectation, _int_or_none(run))
    except analysis_log.LogError as e:
        return _findings_back(str(e), "error")
    return _findings_back("Saved. Write what you found once you have looked.", entry=eid)


@app.post("/findings/{entry_id}/finding")
def findings_found(entry_id: int, finding: str = Form(""), run: str | None = Form(None)):
    try:
        with db.tx() as conn:
            found = analysis_log.record_finding(conn, entry_id, finding, _int_or_none(run))
    except analysis_log.LogError as e:
        return _findings_back(str(e), "error", entry_id)
    if not found:
        return _findings_back("No such entry.", "error")
    return _findings_back("Finding saved." if finding.strip() else "Finding cleared.", entry=entry_id)


@app.post("/findings/{entry_id}/delete")
def findings_delete(entry_id: int):
    with db.tx() as conn:
        gone = analysis_log.delete(conn, entry_id)
    return _findings_back("Entry deleted." if gone else "No such entry.", "msg" if gone else "error")


@app.get("/regression/{report_id}", response_class=HTMLResponse)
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


def _check_page(request: Request, conn, batch: dict | None, error: str | None = None):
    from .. import check_jobs
    every = check_store.batches(conn)
    c = cfg.Config.load(conn)
    result = None
    # a pairs result shows once every pair is judged (The reviewing model judges blind, so only its progress shows meanwhile)
    if batch and batch["kind"] == "pairs" and batch["finished"]:
        result = check_store.pair_result(conn, batch)
    elif batch and batch["kind"] != "pairs" and batch["done"]:
        result = check_store.label_result(conn, batch)
    judged = (check_store.judged_pairs(conn, batch["id"])
              if result is not None and batch["kind"] == "pairs" and batch["finished"] else [])
    return render(request, "checks.html", batch=batch, result=result, batches=every, judged=judged,
                  not_started=check_store.not_started(conn), error=error, session_fields=check_store.SESSION_FIELDS,
                  words=check_store.unit_words, session_count=check_store.SESSION_COUNT,
                  short_fields=check_store.SHORT_FIELDS,
                  short_count=check_store.SHORT_COUNT,
                  chance=lambda k, n: check_store.chance_words(check_store.chance_at_least(k, n)),
                  needed=check_store.needed, agree_at=check_store.AGREE_AT, agree_from=check_store.AGREE_FROM,
                  kappa_agree=check_status.KAPPA_AGREE,
                  reviewer_state=check_jobs.state(conn, c, batch) if batch else None,
                  reviewer_models=[m.split("/")[-1] for m in check_store.label_models(conn, batch["id"])]
                  if batch else [],
                  reviewer_on=check_jobs.on(c),
                  reviewer_waiting=check_jobs.waiting(conn, c), reviewer_prompt=check_jobs.PASTE_PROMPT,
                  status_table=check_status.table(check_status.latest(conn)))


@app.get("/checks", response_class=HTMLResponse)
def checks_page(request: Request):
    """The reviewing model's checks of the local model (#50, #176): blind pairs, labels and ratings. Shows the first unfinished
    one. Your own labels from before #39 aren't listed: they stay on this server until you delete them."""
    with db.tx() as conn:
        every = check_store.batches(conn)
        open_ones = [b for b in every if not b["finished"]]
        return _check_page(request, conn, open_ones[0] if open_ones else None)


@app.get("/checks/{bid}", response_class=HTMLResponse)
def check_page(request: Request, bid: int):
    with db.tx() as conn:
        batch = check_store.get_batch(conn, bid)
        if batch is None:
            return RedirectResponse("/checks?error=No+such+check.", status_code=303)
        return _check_page(request, conn, batch, request.query_params.get("error"))


LIST_PAGE = 50  # rows a page of every long list (#269), as the paged tables already have


def _page_of(items: list, page: int, size: int | None = None) -> dict:
    """One page of a long list, for the pager in _pager.html (#269): a page past either end shows the first or the
    last. A list that can grow past one page is paged this way; it never opens whole in place."""
    size = size or LIST_PAGE
    pages = max(1, -(-len(items) // size))
    page = min(max(page, 1), pages)
    rows = items[(page - 1) * size:page * size]
    return {"rows": rows, "page": page, "pages": pages, "first": (page - 1) * size + 1 if rows else 0,
            "last": (page - 1) * size + len(rows), "total": len(items)}


CHATS_IMPORTS = 6  # rows of the imports table on Chats (#222); the rest are on /import/history
IMPORTS_PAGE = 50
IMPORT_SHOWS = {"all": "", "pulls": "WHERE i.source = 'api'", "uploads": "WHERE i.source <> 'api'"}


def _imports(conn, limit: int, offset: int = 0, show: str = "all") -> list[dict]:
    """Imports newest first, as dicts. A running import carries what it has stored so far (its own totals are
    written only when it ends) and, for a Telegram pull, the name of the chat it is on."""
    cur = conn.execute(
        f"""SELECT i.id, i.source, i.file_name, i.started_at, i.finished_at, i.messages_new, i.messages_updated,
                   i.chats_skipped, i.status, i.error, i.started_by, i.chats_total, i.chats_done, d.title AS chat, i.current_chat AS current,
                   CASE WHEN i.status = 'running'
                        THEN (SELECT count(*) FROM messages m WHERE m.import_id = i.id) END AS arrived
            FROM imports i LEFT JOIN telegram_dialogs d ON d.platform_chat_id = i.current_chat
            {IMPORT_SHOWS[show]} ORDER BY i.id DESC LIMIT %s OFFSET %s""", (limit, offset))
    names = [c.name for c in cur.description]
    tz = cfg.tz(cfg.Config.load(conn))
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    for r in rows:  # shown in the configured timezone, not the database's
        r["started_at"] = r["started_at"] and r["started_at"].astimezone(tz)
    return rows


def _pull_waiting(conn) -> bool:
    """Whether a pull was asked for that the importer hasn't started yet."""
    requested = cfg.get_state(conn, "telegram_pull_requested_at")
    return bool(requested and requested != cfg.get_state(conn, "telegram_pull_started_for"))


@app.get("/import/history", response_class=HTMLResponse)
def import_history(request: Request, page: int = 1, show: str = "all"):
    """Every import and Telegram pull, 50 to a page; show narrows it to pulls or uploads."""
    if show not in IMPORT_SHOWS:
        show = "all"
    with db.tx() as conn:
        total = conn.execute(f"SELECT count(*) FROM imports i {IMPORT_SHOWS[show]}").fetchone()[0]
        pages = max(1, -(-total // IMPORTS_PAGE))
        page = min(max(page, 1), pages)
        rows = _imports(conn, IMPORTS_PAGE, (page - 1) * IMPORTS_PAGE, show)
        last_pull = conn.execute("SELECT max(id) FROM imports WHERE source = 'api'").fetchone()[0]
        pull_waiting = _pull_waiting(conn)
    return render(request, "import_history.html", imports=rows, total=total, page=page, pages=pages, show=show,
                  first=(page - 1) * IMPORTS_PAGE + 1, last=(page - 1) * IMPORTS_PAGE + len(rows),
                  last_pull=last_pull, pull_waiting=pull_waiting)


JOB_WHAT = {
    "session_summary": "Summarising conversations", "topics": "Finding topics", "open_loops": "Finding open loops",
    "person_labels": "Describing how someone writes", "self_profile": "Your own profile",
    "post_import": "Reading an import", "classify": "Scoring moods", "rollups": "Counting messages",
    "embed_sessions": "Indexing conversations for search", "metrics_push": "Sending figures to Grafana",
    "track_changed": "Starting on a newly tracked person", "ask": "Answering a question",
}


def _job_people(conn, failed) -> dict:
    """{job id: the person a failed job was about}, from a person_id or a direct chat in its scope."""
    out = {}
    for job_id, _type, scope, *_ in failed:
        scope = scope or {}
        row = None
        if scope.get("person_id"):
            row = conn.execute("SELECT display_name FROM persons WHERE id = %s AND forgotten_at IS NULL",
                               (scope["person_id"],)).fetchone()
        elif scope.get("chat_id"):
            row = conn.execute(
                """SELECT p.display_name FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
                   WHERE ch.id = %s AND ch.kind = 'direct' AND p.forgotten_at IS NULL""", (scope["chat_id"],)).fetchone()
        if row:
            out[job_id] = row[0]
    return out


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: int):
    """Try a failed job again. If the same work has been queued again since, the failed copy is cleared instead."""
    with db.tx() as conn:
        row = conn.execute("SELECT status, dedupe_key FROM jobs WHERE id = %s", (job_id,)).fetchone()
        if row is None or row[0] != "failed":
            return RedirectResponse("/status?msg=" + quote_plus("That job isn't waiting to be tried again."), status_code=303)
        if row[1] and conn.execute(
                """SELECT 1 FROM jobs WHERE dedupe_key = %s AND id <> %s
                   AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate')""",
                (row[1], job_id)).fetchone():
            conn.execute("DELETE FROM jobs WHERE id = %s", (job_id,))
            return RedirectResponse("/status?msg=" + quote_plus("The same work is already queued again, so the failed "
                                                         "copy was cleared."), status_code=303)
        conn.execute("""UPDATE jobs SET status = 'pending', attempts = 0, run_after = now(), last_error = NULL,
                               finished_at = NULL WHERE id = %s""", (job_id,))
    return RedirectResponse("/status", status_code=303)


@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request, msg: str | None = None, error: str | None = None):
    """What you do once to bring chats in (#223): connect Telegram and pull, or upload an export."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        now = datetime.now(tz)
        store = tg.DbStore(conn)
        account = store.load()
        step = tg.state(store)
        latest = _imports(conn, 1, show="pulls")
        running = latest[0] if latest and latest[0]["status"] == "running" else None
        pulled = _last_pull(conn, tz)
        picked = tg.pulled_count(conn, c.get("import.platforms.telegram.selection") or "ask",
                                 int(c.get("filters.group_size_limit") or 50))
        new_chats = overview.new_chats(conn, c)
        listed = conn.execute("SELECT EXISTS (SELECT 1 FROM telegram_dialogs)").fetchone()[0]
        paused = [p for p in _problems(conn, tz) if p["kind"] in ("signed_out", "flood")]
        pull_waiting = _pull_waiting(conn)
    nightly = bool(c.get("import.platforms.telegram.api_pull"))
    next_pull = None
    if nightly:
        from croniter import croniter
        next_pull = croniter(c.get("import.schedule") or "0 3 * * *", now).get_next(datetime)
    return render(request, "import.html", creds=tg.api_credentials() is not None, step=step, account=account,
                  running=running, pulled=pulled, next_pull=next_pull, picked=picked, listed=listed, paused=paused,
                  new_chats=new_chats, pull_waiting=pull_waiting, tz=tz, msg=msg, error=error)


@app.post("/import")
async def upload(file: UploadFile):
    """Save an uploaded export (result.json, a .zip of a JSON or HTML export, or one messages.html) into the
    inbox, after checking that it is a Telegram export that hasn't been imported already."""
    from ..importers import upload_check

    with db.tx() as conn:
        c = cfg.Config.load(conn)
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    inbox.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", file.filename or "result.json")
    suffix = Path(name).suffix.lower()
    if suffix not in (".json", ".zip", ".html"):
        return RedirectResponse("/import?upload_error=not_export#upload", status_code=303)
    tmp = inbox / f".upload-{datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(4)}.part"  # two at once don't meet
    with open(tmp, "wb") as f:
        shutil.copyfileobj(file.file, f, 1 << 20)
    try:
        with db.tx() as conn:
            verdict, when = upload_check.check(conn, tmp, suffix)
    except Exception:
        tmp.unlink(missing_ok=True)  # a check that fails leaves no half-checked upload in the inbox
        raise
    if verdict != "ok":
        tmp.unlink()
        if verdict == "duplicate":
            tz = cfg.tz(c)
            day = when.astimezone(tz).strftime("%-d %b %Y") if when else ""
            return RedirectResponse(f"/import?duplicate={quote_plus(day)}#upload", status_code=303)
        return RedirectResponse(f"/import?upload_error={verdict}#upload", status_code=303)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    if suffix == ".html":  # the importer reads an HTML export as a folder of messages*.html pages
        folder = inbox / f".{stamp}-{Path(name).stem}.part"
        folder.mkdir()
        tmp.rename(folder / "messages.html")
        folder.rename(inbox / f"{stamp}-{Path(name).stem}")
    else:
        tmp.rename(inbox / f"{stamp}-{name}")
    return RedirectResponse("/import?uploaded=1#upload", status_code=303)


# ---------------------------------------------------------------- dates in the configured timezone

def _tz_name(conn) -> str:
    return cfg.tz_name(cfg.Config.load(conn))


def _today(conn):
    return datetime.now(ZoneInfo(_tz_name(conn))).date()


# ---------------------------------------------------------------- ask (#68)

def _ask_people(conn) -> list[tuple[int, str]]:
    """People a question can be narrowed to: the ones you track (only their conversations have summaries)."""
    return conn.execute(
        """SELECT id, display_name FROM persons WHERE tracked AND NOT excluded AND forgotten_at IS NULL
             AND id IS DISTINCT FROM %s ORDER BY lower(display_name), id""", (db.me_person_id(conn),)).fetchall()


def _ask_coverage(conn) -> tuple[int, int, int]:
    """(conversations a question can reach, summarised conversations that may be searched, summarised ones left out
    because their chat or person is kept out): a summary is reachable once embedded."""
    embed = llm_client.embed_alias(cfg.Config.load(conn))
    return conn.execute(
        f"""SELECT count(e.id) FILTER (WHERE {eligible.CONVERSATION}), count(*) FILTER (WHERE {eligible.CONVERSATION}),
                   count(*) FILTER (WHERE NOT {eligible.CONVERSATION})
           FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           LEFT JOIN embeddings e ON e.scope = 'session' AND e.ref_id = f.session_id AND e.model = %s
                AND e.finding_id = f.id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL""", (embed,)).fetchone()


@app.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request, error: str | None = None, deleted: str | None = None):
    return _ask_form(request, error=error, deleted=deleted)


def _ask_form(request: Request, error: str | None = None, deleted: str | None = None, draft: dict | None = None,
              status: int = 200):
    """The Ask page; draft fills the form with what was typed when a question couldn't be asked."""
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        rows, total = ask_store.recent(conn), ask_store.count(conn)
        people = _ask_people(conn)
        reachable, summarised, kept_out = _ask_coverage(conn)
        # questions run on the GPU queue: while a one-off job holds it, say so where a question waits
        hold = _gpu_paused(conn, tz) if any(r["state"] == "waiting" for r in rows) else None
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    page = render(request, "ask.html", rows=rows, total=total, people=people, reachable=reachable,
                  summarised=summarised, kept_out=kept_out, error=error, deleted=deleted, hold=hold,
                  form=draft or {"q": "", "person": "", "date_from": "", "date_to": ""})
    page.status_code = status
    return page


@app.post("/ask")
def ask_submit(request: Request, question: str = Form(""), person: str = Form(""), date_from: str = Form(""),
               date_to: str = Form("")):
    """A question that can't be asked comes back in this answer with what was typed, never through an address: those
    are kept in the browser's history and in access logs (#280)."""
    problem = None
    with db.tx() as conn:
        try:
            qid = ask_store.ask(conn, question, person, date_from, date_to)
        except ask_store.QuestionError as e:
            conn.rollback()
            problem = str(e)
    if problem:
        return _ask_form(request, error=problem, status=422,
                         draft={"q": question, "person": person, "date_from": date_from, "date_to": date_to})
    return RedirectResponse(f"/ask/{qid}", status_code=303)


@app.get("/ask/all", response_class=HTMLResponse)
def ask_all(request: Request, page: int = 1):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        total = ask_store.count(conn)
        pages = max(1, -(-total // ask_store.PAGE))
        page = min(max(page, 1), pages)
        rows = ask_store.recent(conn, ask_store.PAGE, (page - 1) * ask_store.PAGE)
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    return render(request, "ask_all.html", rows=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * ask_store.PAGE + 1 if total else 0, last=min(page * ask_store.PAGE, total))


@app.get("/ask/{qid}", response_class=HTMLResponse)
def ask_question(request: Request, qid: int):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        q = ask_store.get(conn, qid)
        if q is None:
            return RedirectResponse("/ask?error=" + quote_plus("That question was deleted."), status_code=303)
        convs = ask_store.conversations(conn, q["read"])
        ahead = ask_store.jobs_ahead(conn, q["job_id"]) if q["state"] == "waiting" else 0
        hold = _gpu_paused(conn, tz) if q["state"] == "waiting" else None
        hours = cfg.Config.load(conn).get("analysis.llm_hours")
    q["asked"] = q["asked"].astimezone(tz)
    if q["answered"]:
        q["answered"] = q["answered"].astimezone(tz)
    for c in convs.values():
        c["started"] = c["started"].astimezone(tz)
    cited = [convs[s] for s in q["cited"] if s in convs]
    others = sorted((c for s, c in convs.items() if s not in q["cited"]), key=lambda c: c["started"])
    return render(request, "ask_question.html", q=q, cited=cited, others=others,
                  missing=len(q["read"]) - len(convs), ahead=ahead, hold=hold, llm_hours=hours)


@app.post("/ask/{qid}/delete")
def ask_delete(qid: int):
    with db.tx() as conn:
        gone = ask_store.delete(conn, qid)
    return RedirectResponse("/ask?deleted=" + ("1" if gone else "0"), status_code=303)


@app.post("/ask/delete-all")
def ask_delete_all():
    with db.tx() as conn:
        n = ask_store.delete_all(conn)
    return RedirectResponse(f"/ask?deleted=all-{n}", status_code=303)


@app.get("/conversations/{sid}", response_class=HTMLResponse)
def conversation_page(request: Request, sid: int, page: int = 1):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        conv = ask_store.conversation(conn, sid, page)
    if conv is None:
        return RedirectResponse("/ask?error=" + quote_plus(
            "That conversation is gone: its chat was deleted, or it was regrouped after a later import."),
            status_code=303)
    conv["started"] = conv["started"].astimezone(tz)
    for line in conv["lines"]:
        line["at"] = line["at"].astimezone(tz)
    return render(request, "conversation.html", conv=conv)


# ---------------------------------------------------------------- telegram

def _telegram_redirect(msg: str | None = None, error: str | None = None) -> RedirectResponse:
    """Back to the Telegram section of Import, with what happened."""
    from urllib.parse import urlencode
    q = {k: v for k, v in (("msg", msg), ("error", error)) if v}
    return RedirectResponse("/import" + (f"?{urlencode(q)}" if q else ""), status_code=303)


@app.post("/import/nightly")
def telegram_nightly(on: str = Form("0")):
    with db.tx() as conn:
        cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", on == "1")
    return _telegram_redirect(msg="Nightly pulls are on." if on == "1" else "Nightly pulls are off.")


async def _telegram_call(fn, *args) -> tuple[object, str | None]:
    """Run one Telegram action in a transaction that commits even when the action fails, so state it
    saved on the way (an expired code clears the pending login) is kept."""
    with db.tx() as conn:
        try:
            return await fn(conn, *args), None
        except tg.LoginError as e:
            return None, str(e)
        except Exception as e:  # anything unexpected from Telegram: say what, not the request's details
            log.error("Telegram action failed: %s\n%s", logs.what(e), logs.where(e))
            return None, f"Telegram returned an error: {type(e).__name__}"


async def _telegram_step(fn, *args, done: str | None = None):
    step, error = await _telegram_call(lambda conn, *a: fn(tg.DbStore(conn), tg.telethon_client, *a), *args)
    if step == "logged_in":
        with db.tx() as conn:
            cfg.set_state(conn, "telegram_signed_out", None)  # pulls carry on
    return _telegram_redirect(msg=done if step == "logged_in" else None, error=error)


# Tries per 15 minutes (#6). Each phone number sent makes Telegram send a code, and too many codes can get the
# account limited by Telegram; codes and the two-step password share one count, so neither can be guessed at.
TELEGRAM_TRIES = {"phone": 3, "answer": 8}


def _telegram_wait(kind: str) -> str | None:
    with db.tx() as conn:
        until = auth.use_try(conn, f"telegram:{kind}", TELEGRAM_TRIES[kind])
    if until is None:
        return None
    minutes = max(1, -(-int((until - auth._now()).total_seconds()) // 60))
    return f"Too many tries. Try again in {minutes} minute{'s' if minutes != 1 else ''}."


@app.post("/import/login/phone")
async def telegram_phone(phone: str = Form(...)):
    if wait := _telegram_wait("phone"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.start_login, phone)


@app.post("/import/login/code")
async def telegram_code(code: str = Form(...)):
    if wait := _telegram_wait("answer"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.submit_code, code, done="Connected. Get your chat list, then choose what to pull.")


@app.post("/import/login/password")
async def telegram_password(password: str = Form(...)):
    if wait := _telegram_wait("answer"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.submit_password, password,
                                done="Connected. Get your chat list, then choose what to pull.")


@app.post("/import/login/cancel")
def telegram_cancel():
    with db.tx() as conn:
        tg.cancel(tg.DbStore(conn))
    return _telegram_redirect()


@app.post("/import/logout")
async def telegram_logout():
    _, error = await _telegram_call(lambda conn: tg.logout(tg.DbStore(conn), tg.telethon_client))
    return _telegram_redirect(msg=None if error else "Disconnected. The session is gone from Telegram's device list too.",
                              error=error)


@app.post("/import/dialogs/refresh")
async def telegram_refresh():
    n, error = await _telegram_call(lambda conn: tg.refresh_dialogs(conn, tg.telethon_client))
    if error:
        return _telegram_redirect(error=error)
    return RedirectResponse("/chats?msg=" + quote_plus(f"Telegram lists {n:,} chat{'s' if n != 1 else ''}. Choose which "
                                                       "to pull."), status_code=303)


@app.post("/import/pull")
def telegram_pull():
    with db.tx() as conn:
        if not tg.DbStore(conn).load().get("session_enc"):
            return _telegram_redirect(error="Log in to Telegram first.")
        from ..importer_service import request_pull
        request_pull(conn, "pull_now")
    return _telegram_redirect(msg="Pull queued: the importer starts it within a minute.")


@app.post("/import/resume")
def resume_pull():
    """Resume, from the Chats page, a Telegram pull that stopped midway: a new pull carries on from the last
    message each chat stored."""
    with db.tx() as conn:
        if not tg.DbStore(conn).load().get("session_enc"):
            return _telegram_redirect(error="Log in to Telegram first.")
        from ..importer_service import request_pull
        request_pull(conn, "resume")
    return RedirectResponse("/chats#imports", status_code=303)


# ---------------------------------------------------------------- people

PEOPLE_PAGE = 50
TRACKED_FIRST_ROWS = 4
PEOPLE_WHO = {"all": "Everyone", "direct": "One to one", "groups": "Only in groups", "excluded": "Kept out"}
PEOPLE_SORTS = {"messages": "Most messages", "circle": "Closest circle first", "recent": "Talked most recently",
                "name": "Name"}


def _rhythm(active_weeks: int) -> str:
    """How often you talk, from the weeks with any message out of the last 52."""
    if active_weeks >= 40:
        return "Most weeks"
    if active_weeks >= 20:
        return "Many weeks"
    if active_weeks >= 8:
        return "Every few weeks"
    return "Now and then"


def _when(then: datetime | None, now: datetime) -> str:
    """Last talked, in the words people use: Today, Yesterday, Last week, 2 Dec, Oct, Oct 2024."""
    if then is None:
        return ""
    days = (now.date() - then.date()).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return f"{then:%A}"
    if days < 14:
        return "Last week"
    if days < 60:
        return f"{then:%-d %b}"
    return f"{then:%b}" if then.year == now.year else f"{then:%b %Y}"


def _people_rows(conn, me: int | None, tz) -> list[dict]:
    """Everyone you have messages with (not you, not forgotten): their messages in any chat plus yours in your
    one-to-one chat with them, when you last talked, and the chats they are in. A chat that was skipped isn't
    counted (#312), but someone who is only in one stays on the list with no messages: this is where you forget them."""
    rows = conn.execute(
        """WITH live AS (SELECT id, kind, title, counterpart_person_id, skipped_reason IS NULL AS counted FROM chats
                         WHERE NOT excluded AND deleted_at IS NULL),
                theirs AS (SELECT m.sender_person_id AS pid, m.chat_id, count(*) AS n, max(m.sent_at) AS last
                           FROM messages m JOIN live ON live.id = m.chat_id
                           WHERE m.sender_person_id IS NOT NULL AND NOT m.is_me GROUP BY 1, 2),
                mine AS (SELECT live.counterpart_person_id AS pid, live.id AS chat_id, count(*) AS n, max(m.sent_at) AS last
                         FROM messages m JOIN live ON live.id = m.chat_id
                         WHERE live.kind = 'direct' AND m.is_me AND live.counterpart_person_id IS NOT NULL GROUP BY 1, 2),
                both_ AS (SELECT pid, chat_id, n, 0 AS mine_n, last FROM theirs
                          UNION ALL SELECT pid, chat_id, 0, n, last FROM mine)
           SELECT p.id, p.display_name, p.tracked, p.excluded, p.nicknames,
                  coalesce(sum(b.n) FILTER (WHERE live.counted), 0)::int,
                  coalesce(sum(b.mine_n) FILTER (WHERE live.counted), 0)::int, max(b.last) FILTER (WHERE live.counted),
                  bool_or(live.kind = 'direct'),
                  array_agg(DISTINCT live.title || CASE WHEN live.counted THEN '' ELSE ' (not analysed)' END)
                      FILTER (WHERE live.kind <> 'direct' AND live.title <> ''),
                  (count(DISTINCT b.chat_id) FILTER (WHERE live.counted))::int
           FROM both_ b JOIN persons p ON p.id = b.pid JOIN live ON live.id = b.chat_id
           WHERE p.id IS DISTINCT FROM %s AND p.forgotten_at IS NULL
           GROUP BY p.id""", (me,)).fetchall()
    return [{"id": r[0], "name": r[1], "tracked": r[2], "excluded": r[3], "nicknames": r[4] or [],
             "theirs": r[5], "mine": r[6], "messages": r[5] + r[6], "last": r[7].astimezone(tz) if r[7] else None,
             "direct": bool(r[8]), "groups": [t for t in (r[9] or []) if t], "chats": r[10]} for r in rows]


@app.get("/people", response_class=HTMLResponse)
def people(request: Request, q: str = "", who: str = "all", sort: str = "messages", page: int = 1,
           tracked: str = "", tracked_page: int = 1):
    """The people you track first (the 4 that changed most since your last visit), then everyone else in a table of
    50 a page that you can search, filter and sort. ?tracked=all pages through every tracked person instead, 50 a
    page (?tracked_page=N). Rows are selected with a checkbox and acted on together (#227, people.js); ?done= and the
    rest say what an action did."""
    account = getattr(request.state, "account", None)
    q, who = q.strip(), who if who in PEOPLE_WHO else "all"
    sort = sort if sort in PEOPLE_SORTS else "messages"
    with db.tx() as conn:
        me = db.me_person_id(conn)
        c = cfg.Config.load(conn)
        tzname = cfg.tz_name(c)
        tz = ZoneInfo(tzname)
        now = datetime.now(tz)
        rows = _people_rows(conn, me, tz)
        everyone = figures.everyone_quieter(conn, now.date(), tzname)
        spread = figures.spread(conn, now.date())
        circles = spread["circles"] if spread else {}
        for r in rows:
            r["circle"] = (circles.get(r["id"]) or {}).get("circle")
            r["rank"] = (circles.get(r["id"]) or {}).get("rank")
        followed = [r for r in rows if r["tracked"] and not r["excluded"]]
        seen = {r["id"] for r in followed}
        followed += [{"id": pid, "name": name, "tracked": True, "excluded": False, "nicknames": nick or [],
                      "theirs": 0, "mine": 0, "messages": 0, "last": None, "direct": False, "groups": [], "chats": 0,
                      "circle": None, "rank": None}
                     for pid, name, nick in conn.execute(
                         f"SELECT id, display_name, nicknames FROM persons p WHERE id IN ({TRACKED_PEOPLE.replace('count(*)', 'id')})"
                     ).fetchall() if pid not in seen]
        strips = figures.strips(conn, [r["id"] for r in followed], now.date(), flag=everyone is None)
        pictures = photos.shown(conn, c, [r["id"] for r in rows + followed])
        topics = dict(conn.execute(
            """SELECT DISTINCT ON (person_id) person_id, payload->>'name' FROM findings
               WHERE kind = 'topic' AND superseded_by IS NULL AND person_id = ANY(%s)
               ORDER BY person_id, (payload->>'count')::int DESC NULLS LAST""",
            ([r["id"] for r in followed],)).fetchall())
        since = overview.last_visit(conn, account and account.get("id"), now)
        changed = {} if tracked == "all" or not followed else {m["pid"]: m for m in overview.changed_most(
            conn, since or now - overview.FIRST_LOOK, {i: st["drift"] for i, st in strips.items() if st["drift"]},
            {r["id"]: r["last"] for r in followed}, TRACKED_FIRST_ROWS)}
        talks = dict(conn.execute(
            f"""SELECT ch.counterpart_person_id, count(*) FROM sessions s JOIN chats ch ON ch.id = s.chat_id
               WHERE ch.kind = 'direct' AND {eligible.CHAT}
                 AND ch.counterpart_person_id = ANY(%s) GROUP BY 1""", (list(changed),)).fetchall())
        note = _people_note(conn, c, request)
    for r in followed:
        st = strips.get(r["id"]) or {}
        r["strip"], r["drift"] = st.get("weeks"), st.get("drift")
        r["about"] = (_rhythm(st.get("active", 0)) + (f", mostly about {topics[r['id']]}" if topics.get(r["id"]) else "")
                      if r["messages"] else "Only in chats that aren't analysed" if r["groups"] else "No messages yet")
    followed.sort(key=lambda r: (r["drift"] is None, -(r["last"].timestamp() if r["last"] else 0)))
    others = [r for r in rows if not r["tracked"] and not r["excluded"]]
    counts = {"all": len(others), "direct": sum(1 for r in others if r["direct"]),
              "groups": sum(1 for r in others if not r["direct"]),
              "excluded": sum(1 for r in rows if r["excluded"])}
    pool = [r for r in rows if r["excluded"]] if who == "excluded" else [
        r for r in others if who == "all" or (who == "direct") == r["direct"]]
    if q:
        ql = q.casefold()
        pool = [r for r in pool if ql in r["name"].casefold() or any(ql in n.casefold() for n in r["nicknames"])]
    if sort == "recent":
        pool.sort(key=lambda r: (r["last"] is None, -(r["last"].timestamp() if r["last"] else 0), r["name"].casefold()))
    elif sort == "circle":
        pool.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0, -r["messages"], r["name"].casefold()))
    elif sort == "name":
        pool.sort(key=lambda r: r["name"].casefold())
    else:
        pool.sort(key=lambda r: (-r["messages"], r["name"].casefold()))
    pages = max(1, -(-len(pool) // PEOPLE_PAGE))
    page = min(max(page, 1), pages)
    shown = pool[(page - 1) * PEOPLE_PAGE:page * PEOPLE_PAGE]
    peak = max((r["messages"] for r in pool), default=0) or 1
    for r in shown:
        r["when"] = _when(r["last"], now)
        r["bar_mine"], r["bar_theirs"] = 100 * r["mine"] / peak, 100 * r["theirs"] / peak
    tracked_paged = _page_of(followed, tracked_page) if tracked == "all" else None
    by_id = {r["id"]: r for r in followed}
    most = [{**by_id[pid], "lately": m, "talks": talks.get(pid, 0), "when": _when(by_id[pid]["last"], now)}
            for pid, m in changed.items()]
    back = {"tracked": "all", "tracked_page": tracked_paged["page"]} if tracked_paged else {
        "q": q, "who": who if who != "all" else "", "sort": sort if sort != "messages" else "", "page": page}
    return render(request, "people.html", note=note, back=urlencode({k: v for k, v in back.items() if v and v != 1}),
                  view="tracked" if tracked_paged else "excluded" if who == "excluded" else "everyone",
                  since=since and since.astimezone(tz), can_edit=not (account and account.get("access") == "user"),
                  tracked_rows=tracked_paged["rows"] if tracked_paged else most,
                  tracked_total=len(followed), all_tracked=tracked == "all", tracked_paged=tracked_paged, everyone=everyone, spread=spread,
                  with_messages=len(rows) - counts["excluded"], people=shown, total=len(pool), page=page,
                  pages=pages, first=(page - 1) * PEOPLE_PAGE + 1, last=(page - 1) * PEOPLE_PAGE + len(shown),
                  pictures=pictures, q=q, who=who, sort=sort, whos=PEOPLE_WHO, sorts=PEOPLE_SORTS, counts=counts)


def _ids(values) -> list[int]:
    """People's ids from a form or an address, each once; anything that isn't one is dropped."""
    return list(dict.fromkeys(n for n in map(_int_or_none, values) if n is not None))


def _people_note(conn, c: cfg.Config, request: Request) -> dict | None:
    """What an action on people did (#227), from the address it led to. Counts and ids only: names never go in an
    address."""
    q = request.query_params
    count = lambda key: next(iter(_ids([q.get(key, "")])), 0)  # noqa: E731
    return people_actions.note(conn, c, q.get("done", ""), _ids(q.get("ids", "").split(".")),
                               _ids(q.get("tracked_before", "").split(".")), count("same"), count("out"),
                               count("missing"))


def _people_back(back: str, **said) -> str:
    """Where an action on people returns to: a person's page, or People as it was (search, filter, sort and page).
    back is read, never followed, so it can't lead to another site."""
    if pid := _ids([back]):
        path, params = f"/people/{pid[0]}", {}
    else:
        given = parse_qs(back)
        path = "/people"
        params = {k: given[k][0] for k in ("q", "who", "sort", "page", "tracked", "tracked_page") if k in given}
    params |= {k: ".".join(map(str, v)) if isinstance(v, list) else v for k, v in said.items() if v}
    return path + ("?" + urlencode(params) if params else "") + ("#done" if said else "")


@app.post("/people/act")
def act_on_people(action: str = Form(""), id: list[str] = Form([]), back: str = Form("")):
    """Track, stop tracking, keep out or include again everyone selected on People, or one person from their page."""
    ids = _ids(id)
    if action not in people_actions.SETS:
        return HTMLResponse("No such action.", status_code=400)
    if not ids or len(ids) > people_actions.MOST:
        return RedirectResponse(_people_back(back, done="many" if ids else "nobody"), status_code=303)
    with db.tx() as conn:
        res = people_actions.act(conn, action, ids)
    return RedirectResponse(_people_back(back, done=action, ids=res["changed"], same=res["same"], out=res["out"],
                                         missing=res["missing"],
                                         tracked_before=res["tracked"] if action == "exclude" else []),
                            status_code=303)


@app.post("/people/undo")
def undo_on_people(action: str = Form(""), ids: str = Form(""), tracked: str = Form(""), back: str = Form("")):
    """Undo, from the line that says what an action did."""
    if action not in people_actions.UNDO:
        return HTMLResponse("No such action.", status_code=400)
    with db.tx() as conn:
        res = people_actions.undo(conn, action, _ids(ids.split(".")), _ids(tracked.split(".")))
    return RedirectResponse(_people_back(back, done=people_actions.UNDO[action], ids=res["changed"], same=res["same"],
                                         out=res["out"], missing=res["missing"]), status_code=303)


@app.get("/people/merge", response_class=HTMLResponse)
def merge_selected(request: Request, back: str = "", changed: int = 0):
    """The people selected on People, about to become one: who stays, who goes, and what goes with them. Anyone no
    longer here is left out and said so."""
    ids = _ids(request.query_params.getlist("id"))
    if len(ids) > people_actions.MOST:
        return RedirectResponse(_people_back(back, done="many"), status_code=303)
    with db.tx() as conn:
        here = [r[0] for r in conn.execute(
            "SELECT id FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL AND id IS DISTINCT FROM %s",
            (ids, db.me_person_id(conn))).fetchall()]
        info = people_merge.preview(conn, *here)
    if info is None:
        return RedirectResponse(_people_back(back, done="few"), status_code=303)
    return render(request, "person_merge_confirm.html", m=info, action="/people/merge", back=back, changed=changed,
                  cancel=_people_back(back), missing=len(ids) - len(here))


@app.post("/people/merge")
def merge_selected_now(id: list[str] = Form([]), keep: int = Form(0), name: str = Form(""), back: str = Form("")):
    ids = _ids(id)
    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            if len(ids) > people_actions.MOST or db.me_person_id(conn) in ids:
                raise ValueError("not these people")
            res = people_merge.merge_all(conn, ids, keep, name or None)
    except (LookupError, ValueError):  # someone changed since the page was drawn: nothing is merged, look again
        return RedirectResponse("/people/merge?" + urlencode({"id": ids, "back": back, "changed": 1}, doseq=True),
                                status_code=303)
    _forget_series(c, res["gone"])
    return RedirectResponse(_people_back(back, done="merge", ids=[res["kept"]]), status_code=303)


def _forget_series(c: cfg.Config, gone: list[int]) -> None:
    """Delete the VictoriaMetrics series of people merged into someone else, once that is saved."""
    for pid in gone:
        try:
            push.forget_person(c, pid)
        except Exception as e:
            log.warning("could not delete VictoriaMetrics series: %s", e)


TRAIT_NAMES = {
    "openness": "Open to new ideas", "conscientiousness": "Conscientious", "extraversion": "Outgoing",
    "agreeableness": "Agreeable", "emotional_stability": "Even-keeled",
    "directness": "Direct", "warmth": "Warm", "formality": "Formal", "verbosity": "Writes at length",
    "humour_frequency": "Jokes often", "question_asking": "Asks questions",
    "responsiveness": "Responsive", "politeness": "Polite", "self_disclosure": "Shares about themselves",
}


def _traits(labels: dict) -> list[dict]:
    """Flatten the label payload's writing-style ratings into named 1-5 ratings, in reading order. The Big Five
    are left out: the "How the models read them" section shows them with the reviewing model's (figures.model_readings)."""
    out = []
    groups = [labels.get("communication_style") or {},
              {k: labels[k] for k in ("responsiveness", "politeness", "self_disclosure") if isinstance(labels.get(k), dict)}]
    for group in groups:
        for key, r in group.items():
            if isinstance(r, dict) and isinstance(r.get("score"), (int, float)):
                out.append({"name": TRAIT_NAMES.get(key, key.replace("_", " ").capitalize()),
                            "score": max(1, min(5, round(r["score"]))), "confidence": r.get("confidence"),
                            "quote": r.get("quote")})
    return out


def _ago(then: datetime | None, now: datetime) -> str:
    if then is None:
        return ""
    days = (now - then).days
    if days < 1:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 45:
        return f"{days} days ago"
    if days < 548:
        return f"{round(days / 30.4)} months ago"
    return f"{round(days / 365.25)} years ago"


@app.get("/people/{pid}", response_class=HTMLResponse)
def person(request: Request, pid: int):
    with db.tx() as conn:
        me = db.me_person_id(conn)
        row = conn.execute(
            "SELECT id, display_name, tracked, excluded, nicknames FROM persons WHERE id = %s AND forgotten_at IS NULL",
            (pid,)).fetchone()
        if row is None or pid == me:
            return RedirectResponse("/people?error=No+such+person.", status_code=303)
        stats = conn.execute(
            """SELECT count(m.id), count(m.id) FILTER (WHERE m.sender_person_id = %s),
                      min(m.sent_at), max(m.sent_at)
               FROM chats ch JOIN messages m ON m.chat_id = ch.id
               WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct'""", (pid, pid)).fetchone()
        sess = conn.execute(
            """SELECT count(*), count(*) FILTER (WHERE s.initiator_is_me)
               FROM sessions s JOIN chats ch ON ch.id = s.chat_id
               WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct'""", (pid,)).fetchone()
        topics = [p for (p,) in conn.execute(
            """SELECT payload FROM findings WHERE kind = 'topic' AND person_id = %s AND superseded_by IS NULL
               ORDER BY (payload->>'count')::int DESC, payload->>'name' LIMIT 12""", (pid,)).fetchall()]
        loops, loops_total = figures.open_with(conn, pid)
        label = conn.execute(
            """SELECT payload, confidence, created_at FROM findings
               WHERE kind = 'label' AND person_id = %s AND superseded_by IS NULL
               ORDER BY created_at DESC LIMIT 1""", (pid,)).fetchone()
        recent = conn.execute(
            f"""SELECT s.started_at, s.message_count, f.payload, s.id, {SUMMARY_READ} FROM findings f
               JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
               WHERE f.kind = 'summary' AND f.superseded_by IS NULL
                 AND ch.counterpart_person_id = %s AND ch.kind = 'direct'
               ORDER BY s.started_at DESC LIMIT 8""", (pid,)).fetchall()
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        picture = photos.shown(conn, c, [pid]).get(pid)
        today = datetime.now(tz).date()
        monthly = figures.person_monthly(conn, pid, today)
        together = figures.years_together(conn, pid)
        events = figures.life_events(conn, pid, together["first"], together["span"]) if together else []
        when = figures.clock(conn, pid, tz)
        give = figures.give_and_take(conn, pid, today)
        topics = figures.topic_months(conn, topics, today)
        loops_read = figures.loops_read(conn, pid)
        split = figures.session_split(conn, [r[3] for r in recent])
        made = runs.person_provenance(conn, pid, [r[3] for r in recent], tz)
        readings = figures.model_readings(conn, pid, label[0] if label else None)
        tie = figures.tie_strength(conn, pid)
        words = figures.wording(conn, pid)
        emotions = figures.emotions(conn, pid)
        checked = check_status.person_lines(conn)
        note = _people_note(conn, c, request)
    now = datetime.now(stats[3].tzinfo) if stats[3] else datetime.now()
    total, theirs, first, last = stats
    profile = {
        "id": row[0], "name": row[1], "tracked": row[2], "excluded": row[3], "nicknames": row[4] or [],
        "picture": picture, "messages": total, "theirs": theirs, "first": first, "last": last, "last_ago": _ago(last, now),
        "sessions": sess[0], "i_started": sess[1],
        "topics": topics, "loops": loops, "loops_total": loops_total, "loops_read": loops_read,
        "recent": recent,
        "labels": label[0] if label else None, "label_confidence": label[1] if label else None,
        "label_made": label[2] if label else None,
        "traits": _traits(label[0]) if label else [],
        "monthly": monthly, "together": together, "events": events, "clock": when, "give": give,
        "split": split, "today": today, "made": made, "readings": readings, "tie": tie, "wording": words,
        "emotions": emotions, "checked": checked,
    }
    return render(request, "person.html", p=profile, note=note)


@app.get("/people/{pid}/photo")
def person_photo(request: Request, pid: int):
    """A person's profile picture (#156), yours included. The pages link it with ?v=<Telegram photo id>, so a new
    picture has a new address; the browser keeps its copy to itself (private). A picture kept in S3 (#270) is fetched
    and decrypted here, after the database connection is given back: the browser never talks to S3. One that S3 has
    lost is marked for the next pull to fetch again (#281)."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        found = photos.load(conn, pid) if photos.on(c) else None
    if found is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    headers = {"Cache-Control": f"private, max-age={photos.BROWSER_SECONDS}", "ETag": f'"{found.photo_id}"'}
    if headers["ETag"] in re.split(r"\s*,\s*", request.headers.get("if-none-match", "").replace("W/", "")):
        return Response(status_code=304, headers=headers)
    try:
        data = photos.image(c, found)
    except photos.S3Error as e:
        log.warning("a profile picture could not be read from S3 (%s)", e)
        return Response(status_code=503, headers={"Cache-Control": "no-store"})
    except photos.Lost as e:
        with db.tx() as conn:
            if photos.delete_lost(conn, pid, found):
                log.warning("%s; the next pull fetches it again", e)
        data = None
    if data is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return Response(data, media_type=found.mime, headers=headers)


@app.get("/you", response_class=HTMLResponse)
def you(request: Request):
    """Your own page (#162): what you sent, the app's profile of you (the self_profile job), how you write to each
    person against your own average, and what you owe. The questionnaire it once planned is out of scope."""
    with db.tx() as conn:
        me = db.me_person_id(conn)
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        name = conn.execute("SELECT display_name FROM persons WHERE id = %s", (me,)).fetchone()
        self_ = {"id": me, "name": name[0], "picture": photos.shown(conn, c, [me]).get(me)} if name else None
        today = datetime.now(tz).date()
        prof = conn.execute(
            """SELECT payload, confidence, created_at FROM findings
               WHERE kind = 'self_profile' AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1""").fetchone()
        made = runs._made(conn, """WHERE f.id = (SELECT id FROM findings WHERE kind = 'self_profile'
                                    AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1)""", (), tz)
        summary = figures.self_summary(conn, me, today) if me else None
        style, style_total = figures.self_style(conn)
        owe, owe_total = figures.owed(conn)
    labels = prof[0] if prof else None
    big_five = [{"name": traits.TRAIT_NAMES[t], "score": v} for t, v in traits.model_big_five(labels).items()]
    return render(request, "you.html", self_=self_, labels=labels, confidence=prof[1] if prof else None,
                  made_at=prof[2] if prof else None, made=made, summary=summary,
                  traits=_traits(labels) if labels else [], big_five=big_five,
                  by_contact=[x for x in (labels or {}).get("style_by_contact") or [] if isinstance(x, dict)][:8],
                  style=style, style_total=style_total, owe=owe, owe_total=owe_total, rows=figures.YOU_ROWS)


def _you_list(request: Request, which: str, page: int):
    fetch = figures.self_style if which == "style" else figures.owed
    with db.tx() as conn:
        _, total = fetch(conn, 1, 0)
        pages = max(1, -(-total // figures.YOU_PAGE))
        page = min(max(page, 1), pages)
        rows, total = fetch(conn, figures.YOU_PAGE, (page - 1) * figures.YOU_PAGE)
    return render(request, "you_list.html", which=which, rows=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * figures.YOU_PAGE + 1, last=(page - 1) * figures.YOU_PAGE + len(rows))


@app.get("/you/style", response_class=HTMLResponse)
def you_style(request: Request, page: int = 1):
    """Every person's line of the style table, 50 to a page."""
    return _you_list(request, "style", page)


@app.get("/you/owed", response_class=HTMLResponse)
def you_owed(request: Request, page: int = 1):
    """Every open loop that is yours to follow up, 50 to a page."""
    return _you_list(request, "owed", page)


@app.post("/people/{pid}/nicknames")
def set_nicknames(pid: int, nicknames: str = Form("")):
    names = [n.strip() for n in nicknames.split(",") if n.strip()]
    with db.tx() as conn:
        conn.execute("UPDATE persons SET nicknames = %s WHERE id = %s", (names, pid))
    return _go(f"/people/{pid}?msg=Nicknames+saved.", "/people")


@app.post("/people/{pid}/forget")
def forget(pid: int, confirm: str = Form("")):
    if confirm.strip().lower() != "forget":
        return _go(f"/people/{pid}?error=Type+forget+in+the+box+to+confirm.", "/people")
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        try:
            res = forget_store.forget(conn, pid)
        except ValueError:
            return _go(f"/people/{pid}?error=You+can%27t+forget+yourself.", "/people")
        except LookupError:
            return RedirectResponse("/people?error=No+such+person.", status_code=303)
    try:
        push.forget_person(c, pid)
    except Exception as e:
        log.warning("could not delete VictoriaMetrics series: %s", e)
    msg = (f"Forgotten. {res['messages']} messages and everything made from them are deleted, "
           "and later imports leave this person out.")
    return RedirectResponse("/people?msg=" + quote_plus(msg), status_code=303)


@app.get("/people/{pid}/merge", response_class=HTMLResponse)
def merge_pick(request: Request, pid: int, q: str = ""):
    """Pick who to merge this person with: people with the same name first, or a search."""
    q = q.strip()
    with db.tx() as conn:
        me = db.me_person_id(conn)
        row = conn.execute("SELECT id, display_name FROM persons WHERE id = %s AND forgotten_at IS NULL",
                           (pid,)).fetchone()
        if row is None or pid == me:
            return RedirectResponse("/people?error=No+such+person.", status_code=303)
        tz = cfg.tz(cfg.Config.load(conn))
        others = [r for r in _people_rows(conn, me, tz) if r["id"] != pid]
    name = row[1].casefold()
    if q:
        ql = q.casefold()
        found = [r for r in others if ql in r["name"].casefold() or any(ql in n.casefold() for n in r["nicknames"])]
    else:
        found = [r for r in others if r["name"].casefold() == name
                 or name in (n.casefold() for n in r["nicknames"])]
    found.sort(key=lambda r: (r["name"].casefold() != name, -r["messages"]))
    return render(request, "person_merge.html", person={"id": row[0], "name": row[1]}, q=q,
                  found=found[:20], more=max(0, len(found) - 20))


@app.get("/people/{pid}/merge/{other}", response_class=HTMLResponse)
def merge_confirm(request: Request, pid: int, other: int):
    with db.tx() as conn:
        info = people_merge.preview(conn, pid, other)
    if info is None:
        return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
    return render(request, "person_merge_confirm.html", m=info, action=f"/people/{pid}/merge/{other}",
                  pick=f"/people/{pid}/merge", cancel=f"/people/{pid}")


@app.post("/people/{pid}/merge/{other}")
def merge_people(pid: int, other: int, name: str = Form("")):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if people_merge.preview(conn, pid, other) is None:
            return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
        keep, gone = people_merge.which_stays(conn, pid, other)
        try:
            res = people_merge.merge(conn, keep, gone, name or None)
        except (LookupError, ValueError):
            return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
    _forget_series(c, [gone])
    msg = f"Merged into {res['name']}. Figures are counted again{', and the profile is rebuilt' if res.get('rebuild') else ''}."
    return RedirectResponse(f"/people/{keep}?msg=" + quote_plus(msg), status_code=303)


# ---------------------------------------------------------------- chats

KEPT_PEOPLE_FIRST_ROWS = 8


def _last_pull(conn, tz) -> dict | None:
    """The last pull that finished: when, in words, how many messages it brought and from how many chats."""
    row = conn.execute("""SELECT finished_at, messages_new, chats_total FROM imports WHERE source = 'api' AND status = 'done'
                            AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
    return row and {"when": _day_and_time(row[0].astimezone(tz), datetime.now(tz)), "new": row[1] or 0, "chats": row[2]}


def _recent_imports(conn) -> dict:
    """The latest imports and pulls for the section on Chats, and whether a pull is waiting to start."""
    return {"imports": _imports(conn, limit=CHATS_IMPORTS),
            "imports_total": conn.execute("SELECT count(*) FROM imports").fetchone()[0],
            "last_pull": conn.execute("SELECT max(id) FROM imports WHERE source = 'api'").fetchone()[0],
            "pull_waiting": _pull_waiting(conn)}


@app.get("/chats/imports", response_class=HTMLResponse)
def chats_imports(request: Request):
    """The imports section of Chats on its own, which it asks for while a pull runs."""
    with db.tx() as conn:
        recent = _recent_imports(conn)
    return templates.TemplateResponse(request, "_chats_imports.html", recent)


def _kept_people(conn, tz) -> list[dict]:
    """The people you kept out or forgot, the forgotten first."""
    return [{"id": pid, "name": name, "forgotten": at.astimezone(tz) if at else None} for pid, name, at in conn.execute(
        """SELECT id, display_name, forgotten_at FROM persons WHERE excluded OR forgotten_at IS NOT NULL
           ORDER BY forgotten_at DESC NULLS LAST, display_name""")]


@app.get("/chats", response_class=HTMLResponse)
def chats(request: Request, q: str = "", show: str = "all", page: int = 1, done: str = "", at: str = ""):
    """The one list of chats, 50 to a page (#223): how far each is stored and whether it is pulled, with new chats
    asked about first and the latest imports last. ?done=<choice>&at=<row> says what a change to one chat did."""
    q, show = q.strip(), show if show in chats_page.SHOWS else "all"
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        limit = int(c.get("filters.group_size_limit") or 50)
        mode = c.get("import.platforms.telegram.selection") or "ask"
        nightly = bool(c.get("import.platforms.telegram.api_pull"))
        rows = chats_page.rows(conn, c, tz)
        waiting = {pid for pid, _ in tg.waiting_new_chats(conn, limit)} if mode == "ask" else set()
        recent = _recent_imports(conn)
        paged = _page_of(chats_page.narrow(rows, show, q), page)
        pictures = photos.shown(conn, c, [r["person"] for r in paged["rows"] if r["person"]])
        people = _kept_people(conn, tz) if show == "out" else []
        connected = tg.state(tg.DbStore(conn)) == "logged_in"
        last_pull = _last_pull(conn, tz)
    now = datetime.now(tz)
    for r in paged["rows"]:
        r["when"] = "Uploaded once" if r["once"] and r["pull"] != "night" else chats_page.latest(r["last"], now)
    asked = [r for r in rows if r["pid"] in waiting and r["pull"] == "no"]
    return render(request, "chats.html", rows=paged["rows"], paged=paged, q=q, show=show,
                  shows=chats_page.shows(nightly), choices=chats_page.choices(nightly),
                  counts={k: len(chats_page.narrow(rows, k, "")) for k in chats_page.SHOWS},
                  can_pull=sum(1 for r in chats_page.narrow(rows, show, q) if r["pullable"] and r["pull"] in ("night", "no")),
                  asked=asked, listed=any(r["pullable"] for r in rows), pulled=last_pull, connected=connected, nightly=nightly,
                  creds=tg.api_credentials() is not None, answer=tg.policy(mode), limit=limit, pictures=pictures,
                  said=chats_page.said(next((r for r in rows if r["key"] == at), None), done, nightly),
                  people=people[:KEPT_PEOPLE_FIRST_ROWS], people_total=len(people), **recent)


def _chats_back(q: str = "", show: str = "", page: str = "", **more) -> RedirectResponse:
    """Back to Chats with the search, filter and page a form came from."""
    from urllib.parse import urlencode
    keep = {"q": q.strip(), "show": show if show in chats_page.SHOWS[1:] else "", "page": page if page != "1" else "", **more}
    keep = {k: v for k, v in keep.items() if v}
    return RedirectResponse("/chats" + (f"?{urlencode(keep)}" if keep else ""), status_code=303)


def _choose(conn, c, choice: str, chat_id: int | None, pid: str | None) -> bool:
    """Set what happens to one chat from now on: pulled, not pulled, or kept out. False if it isn't there."""
    row = conn.execute(
        """SELECT id, platform, platform_chat_id, excluded, skipped_reason FROM chats
           WHERE deleted_at IS NULL AND (id = %s OR (%s::text IS NOT NULL AND platform = 'telegram' AND platform_chat_id = %s))""",
        (chat_id, pid, pid)).fetchone()
    if row is None and pid is None:
        return False
    if row:
        pid = row[2] if row[1] == "telegram" else None
        if choice == "out":
            chat_store.keep_out(conn, row[0])
        elif row[3]:
            chat_store.let_in(conn, row[0])
    elif choice == "out" and chat_store.keep_out_unstored(conn, pid) is None:
        return False
    if pid is not None:
        found = conn.execute("SELECT 1 FROM telegram_dialogs WHERE platform_chat_id = %s", (pid,)).fetchone()
        if found:
            tg.set_pull(conn, [pid], choice == "night", c.get("import.platforms.telegram.selection") or "ask")
        elif row is None:
            return False
    return True


@app.post("/chats/pulling")
def chats_pulling(pull: str = Form(""), chat: str = Form(""), pid: str = Form(""), which: str = Form(""),
                  q: str = Form(""), show: str = Form(""), page: str = Form(""), back: str = Form("")):
    """Choose what happens to one chat, to every chat a filter and a search show, or to the new chats asked about."""
    if pull not in chats_page.CHOICES or (which and pull == "out"):
        return _chats_back(q, show, page, error="Choose whether to pull the chat or keep it out.")
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        nightly = bool(c.get("import.platforms.telegram.api_pull"))
        if which:
            limit = int(c.get("filters.group_size_limit") or 50)
            if which == "waiting":
                pids = [p for p, _ in tg.waiting_new_chats(conn, limit)]
            else:
                shown = chats_page.narrow(chats_page.rows(conn, c, cfg.tz(c)), show or "all", q.strip())
                pids = [r["pid"] for r in shown if r["pullable"] and r["pull"] in ("night", "no")]
            tg.set_pull(conn, pids, pull == "night", c.get("import.platforms.telegram.selection") or "ask")
        else:
            found = _choose(conn, c, pull, _int_or_none(chat), pid or None)
            row = conn.execute("SELECT id FROM chats WHERE id = %s OR (platform = 'telegram' AND platform_chat_id = %s)",
                               (_int_or_none(chat), pid)).fetchone()
    if which:
        n = f"{len(pids):,} chat{'s' if len(pids) != 1 else ''}"
        are = "are" if len(pids) != 1 else "is"
        return _chats_back(q, show, msg=f"{n} {are} pulled {'each night, ' if nightly else ''}from the next pull on."
                           if pull == "night" else f"{n} {are}n't pulled. What is stored stays.")
    if not found:
        return _chats_back(q, show, page, error="That chat no longer exists.")
    key = f"c{row[0]}" if row else f"t{pid}"
    if back == "chat" and row:
        return _go(f"/chats/{row[0]}?done={pull}", "/chats")
    return _chats_back(q, show, page, done=pull, at=key)


@app.post("/chats/new-chats")
def chats_new_chats(answer: str = Form(...)):
    """What happens when a chat appears in Telegram that wasn't there before."""
    if answer not in tg.NEW_CHAT_POLICIES:
        return _chats_back(error="Pick one of the three answers for new chats.")
    with db.tx() as conn:
        tg.set_policy(conn, answer)
    return _chats_back(msg={"pull": "New chats are pulled from the next pull on.",
                            "ask": "New chats are listed first here, for you to answer.",
                            "skip": "New chats aren't pulled unless you choose them."}[answer])


@app.post("/chats/people/{pid}/include")
def include_person(pid: int):
    """Let someone you kept out back in, from the list of people kept out."""
    with db.tx() as conn:
        row = conn.execute("""UPDATE persons SET excluded = false WHERE id = %s AND forgotten_at IS NULL
                              RETURNING display_name""", (pid,)).fetchone()
        if row:
            jobs.enqueue(conn, "rollups", {}, priority=30)
    return _chats_back(show="out", msg="Included again. The figures count them from the next update." if row else "That person can't be included again.")


@app.post("/chats/{chat_id}/include-again")
def include_deleted_chat(chat_id: int):
    """Let a deleted chat back in: the next import that includes it fills it again. A forgotten person's
    chats stay out (their messages are left out of every import anyway)."""
    with db.tx() as conn:
        conn.execute(
            """UPDATE chats SET deleted_at = NULL, excluded = false, skipped_reason = NULL
               WHERE id = %s AND skipped_reason = 'deleted'""", (chat_id,))
    return _chats_back(show="out", msg="Included again. The next import that has this chat brings it back.")


@app.get("/chats/{chat_id}", response_class=HTMLResponse)
def chat_page(request: Request, chat_id: int, done: str = ""):
    """One chat's own page (#223): what is stored from it, whether it is pulled, and Delete."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        row = next((r for r in chats_page.rows(conn, c, tz) if r["id"] == chat_id), None)
        if row is None or row["deleted"]:
            return _chats_back(error="That chat no longer exists." if row is None else
                               "That chat is deleted, so it has no page. Allow it again to let imports bring it back.")
        first, sessions = conn.execute("""SELECT (SELECT min(sent_at) FROM messages WHERE chat_id = %(c)s),
                                                 (SELECT count(*) FROM sessions WHERE chat_id = %(c)s)""",
                                       {"c": chat_id}).fetchone()
        pictures = photos.shown(conn, c, [row["person"]]) if row["person"] else {}
        nightly = bool(c.get("import.platforms.telegram.api_pull"))
    return render(request, "chat.html", c=row, first=first.astimezone(tz) if first else None, sessions=sessions,
                  choices=chats_page.choices(nightly), pictures=pictures, said=chats_page.said(row, done, nightly))


@app.get("/chats/{chat_id}/delete", response_class=HTMLResponse)
def delete_chat_page(request: Request, chat_id: int):
    with db.tx() as conn:
        info = chat_store.preview(conn, chat_id)
        gone = conn.execute("SELECT deleted_at IS NOT NULL FROM chats WHERE id = %s", (chat_id,)).fetchone()
    if info is None:
        return RedirectResponse("/chats?error=That+chat+no+longer+exists.", status_code=303)
    if gone and gone[0]:  # already deleted: what is left only keeps it out of imports
        return _chats_back(show="out", error="That chat is already deleted. Allow it again to let imports bring it back.")
    return render(request, "chat_delete.html", chat=info)


@app.post("/chats/{chat_id}/delete")
def delete_chat(chat_id: int, confirm: str = Form(""), keep_out: str = Form("")):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        row = conn.execute("SELECT title FROM chats WHERE id = %s", (chat_id,)).fetchone()
        if row and confirm.strip().casefold() != (row[0] or "delete").strip().casefold():
            return _go(f"/chats/{chat_id}/delete?error=" + quote_plus(
                "Type the chat's name exactly to confirm." if row[0] else "Type delete to confirm."), "/chats")
        try:
            res = chat_store.delete(conn, chat_id, keep_out=bool(keep_out))
        except LookupError:
            return RedirectResponse("/chats?error=That+chat+no+longer+exists.", status_code=303)
    for pid in res["people"]:
        try:
            push.forget_person(c, pid)
        except Exception as e:
            log.warning("could not delete VictoriaMetrics series: %s", e)
    people = len(res["people"])
    msg = f"Deleted {res['messages']:,} message{'s' if res['messages'] != 1 else ''}"
    if people:
        msg += f" and {people} {'person' if people == 1 else 'people'} found only in that chat"
    msg += ". Later imports skip it." if res["kept_out"] else ". A later import can bring it back."
    return RedirectResponse("/chats?msg=" + quote_plus(msg), status_code=303)


@app.post("/chats/{chat_id}/confirm-size")
def confirm_size(chat_id: int, members: int = Form(...)):
    """The group's real size: over the limit it is left out; under it, an earlier size skip is lifted (#239)."""
    if members < 1:
        return RedirectResponse("/chats?error=" + quote_plus("A group has at least one member."), status_code=303)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        limit = int(c.get("filters.group_size_limit") or 50)
        conn.execute(
            """UPDATE chats SET member_count = %s, member_count_source = 'confirmed', size_confirm_needed = false,
                      skipped_reason = CASE WHEN %s > %s THEN 'group_size>' || %s
                                            WHEN skipped_reason LIKE 'group\\_size>%%' THEN NULL
                                            ELSE skipped_reason END
               WHERE id = %s""", (members, members, limit, limit, chat_id))
        jobs.enqueue(conn, "rollups", {}, priority=30)
    return RedirectResponse("/chats", status_code=303)


# ---------------------------------------------------------------- settings

def _settings(request: Request, section: str, index: bool):
    sec = settings_page.SIGN_IN if section == "signin" else settings_page.BY_ID[section]
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        sources = dict(conn.execute("SELECT key, source FROM settings").fetchall())
        telegram = tg.state(tg.DbStore(conn)) == "logged_in"
        signin_ctx = signin.settings_context(request, conn, cfg.tz(c)) if section == "signin" else None
        ctx = {"approved": len(outbound.approved_types(conn)), "used": outbound.month_tokens(conn),
               "short_effect": tiny.effect_words(conn, c) if section == "analysis" else "",
               "signin_now": signin.summary(conn) if section == "account" else ""}
    fields = {f.key: f for r in sec.rows for f in r.fields}
    changed = {key: {"label": fields[key].label, "here": settings_page.words(fields[key], settings_page.current(c, fields[key])),
                     "yaml": settings_page.words(fields[key], theirs)}
               for key, theirs in settings_page.changed_here(c, cfg.load_yaml(), sources, sec).items()}
    r = render(request, "settings.html", sections=settings_page.SECTIONS, sec=sec, index=index, sp=settings_page,
               values={key: settings_page.current(c, f) for key, f in fields.items()}, changed=changed, telegram=telegram,
               summaries={s.id: settings_page.summary(s, c, telegram) for s in settings_page.SECTIONS},
               signin=signin_ctx, nightly=bool(c.get("import.platforms.telegram.api_pull")),
               server=settings_page.server_rows(c) if section == "server" else [], tz=cfg.tz_name(c), env=c.env, **ctx)
    if signin_ctx and (to := signin.origin(signin_ctx["oidc"]["issuer"] or "")):
        # Test sign-in posts here and is sent on to the provider; the page's form-action has to allow it
        r.headers["content-security-policy"] = guard.csp((to,))
    return r


@app.get("/settings", response_class=HTMLResponse)
def settings_index(request: Request):
    """The list of sections; on a computer the first section opens beside it."""
    return _settings(request, settings_page.SECTIONS[0].id, index=True)


@app.get("/settings/{section}", response_class=HTMLResponse)
def settings_section(request: Request, section: str):
    if section in settings_page.MOVED:
        return RedirectResponse(f"/settings/{settings_page.MOVED[section]}", status_code=308)
    if section not in settings_page.BY_ID and section != "signin":
        return RedirectResponse("/settings", status_code=303)
    return _settings(request, section, index=False)


REBUILDS_FIGURES = {"importing", "analysis", "server"}
LEAVES_FIGURES = {photos.SETTING, "import.schedule", "analysis.llm_hours"}  # of those sections, what no figure reads


def _after_settings(conn, section: str, changed) -> str:
    """Start the work a section's changed settings call for; says what was started."""
    after, notes = cfg.Config.load(conn), ""
    if section in REBUILDS_FIGURES and set(changed) - LEAVES_FIGURES:
        jobs.enqueue(conn, "rollups", {}, priority=30)
        notes += " The figures are being rebuilt."
    if photos.SETTING in changed and not photos.on(after):
        photos.keep_only(conn, [])
    if "analysis.session_gap_hours" in changed:
        notes += f" {rebuild.regroup_all(conn):,} chats are being grouped into conversations again."
    if "analysis.own_model_reads" in changed:
        notes += f" Summaries in {rebuild.resummarise_all(conn, after):,} chats are being written again."
    return notes


@app.post("/settings/{section}")
async def save_settings(request: Request, section: str):
    """Save one section. Nothing is stored unless every value in it is valid."""
    if section in settings_page.MOVED:  # a form left open over the upgrade, whose fields are in other sections now
        return RedirectResponse(f"/settings/{settings_page.MOVED[section]}?error=" + quote_plus(
            "Settings moved while that page was open, so nothing was saved. Make the change here."), status_code=303)
    sec = settings_page.BY_ID.get(section)
    if sec is None:
        return RedirectResponse("/settings", status_code=303)
    form = await request.form()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        changes = {}
        try:
            for row in sec.rows:
                for f in row.fields:
                    now = settings_page.current(c, f)
                    if f.key in c.env:  # set in the server's environment, which wins: its control is disabled
                        continue
                    if f.kind not in ("bool", "tick") and f.key not in form:  # a control the page left out or disabled
                        continue
                    val = settings_page.parse(f, form.get(f.key), now)
                    if val != now:
                        changes[f.key] = val
        except settings_page.Invalid as e:
            return _go(f"/settings/{section}?error={quote_plus(str(e))}", "/settings")
        rewrites = [k for k in settings_page.CONFIRM if k in changes]
        if rewrites and form.get("confirmed") != "1":
            return _settings_confirm(request, conn, c, sec, form, changes, rewrites)
        for key, val in changes.items():
            cfg.set_ui_setting(conn, key, val)
        msg = "Saved." + _after_settings(conn, section, changes) if changes else "Nothing changed."
    return _go(f"/settings/{section}?msg={quote_plus(msg)}", "/settings")


def _settings_confirm(request, conn, c, sec, form, changes, rewrites, action=""):
    """Before a change that rewrites summaries: what it does and how long it takes, with the form kept. action is
    where the answer goes when it isn't the section's own save."""
    secs = rebuild.seconds_per_summary(conn)
    hours = rebuild.parse_hours(c.get("analysis.llm_hours"))
    items = []
    for key in rewrites:
        f = settings_page.FIELDS[key]
        if key == "analysis.session_gap_hours":
            now = conn.execute("SELECT count(*) FROM sessions").fetchone()[0]
            total, summarised = rebuild.conversations_with_gap(conn, c, float(changes[key]))
            items.append({"title": f"Conversation gap: {settings_page.words(f, settings_page.current(c, f))} "
                                   f"to {settings_page.words(f, changes[key])}",
                          "lines": [f"Conversations now: {now:,}. With the new gap: {total:,}, of which "
                                    f"{summarised:,} are in chats that get summaries.",
                                    f"Every conversation that changes gets a new summary: up to {summarised:,}, "
                                    f"{rebuild.how_long(summarised * secs)} on your own model."],
                          "seconds": summarised * secs})
        else:
            n = rebuild.summaries_now(conn, c)
            items.append({"title": f"What your own model reads: {settings_page.words(f, changes[key]).lower()}",
                          "lines": [f"Every summary is written again: {n:,} conversations, "
                                    f"{rebuild.how_long(n * secs)} on your own model.",
                                    "Until each one is rewritten, its old summary stays."],
                          "seconds": n * secs})
    total = sum(i["seconds"] for i in items)
    window = None
    if hours:
        span = (datetime.combine(date.today(), hours[1]) - datetime.combine(date.today(), hours[0])).seconds
        nights = max(1, -(-int(total) // max(span, 1)))
        window = (f"Summaries run only {hours[0]:%H:%M} to {hours[1]:%H:%M}, so this takes about {nights} "
                  f"night{'s' if nights != 1 else ''}.")
    fields = [(k, v) for k, v in form.multi_items() if k != "confirmed"]
    return render(request, "settings_confirm.html", sec=sec, action=action or f"/settings/{sec.id}", items=items, fields=fields, window=window,
                  each=round(secs), measured=secs != rebuild.FALLBACK_SECONDS)


@app.post("/settings/{section}/reset")
@app.post("/settings/{section}/reset/{key}")
async def reset_settings(request: Request, section: str, key: str = ""):
    """Go back to config.yaml, for one setting or for every one changed in the section: drop what the page stored.
    It asks first where that writes summaries again, as saving the same value would. Going back for every setting never
    switches sending to an outside model on: that takes its own button, or Yes on the page."""
    sec = settings_page.BY_ID.get(section)
    if sec is None or (key and all(key != f.key for r in sec.rows for f in r.fields)):
        return RedirectResponse("/settings", status_code=303)
    form = await request.form()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        sources = dict(conn.execute("SELECT key, source FROM settings").fetchall())
        changes = settings_page.changed_here(c, cfg.load_yaml(), sources, sec)
        if key:
            changes = {k: v for k, v in changes.items() if k == key}
        stays_off = not key and changes.get("analysis.outside.enabled") is True
        if stays_off:
            del changes["analysis.outside.enabled"]
        rewrites = [k for k in settings_page.CONFIRM if k in changes]
        if rewrites and form.get("confirmed") != "1":
            return _settings_confirm(request, conn, c, sec, form, changes, rewrites, action=request.url.path)
        conn.execute("DELETE FROM settings WHERE key = ANY(%s) AND source = 'ui'", (list(changes),))
        cfg.sync_yaml_to_settings(conn)
        notes = _after_settings(conn, section, changes) if changes else ""
    n = len(changes)
    msg = (f"{settings_page.FIELDS[key].label} uses the config.yaml value again." if key else
           f"{n} setting{'s use' if n != 1 else ' uses'} the config.yaml value again." if n else "Nothing changed.")
    if stays_off:
        notes += (" Sending to an outside model stays No here, though config.yaml says Yes. To switch it on, choose Yes, "
                  "or use its own button under See what differs.")
    return RedirectResponse(f"/settings/{sec.id}?msg={quote_plus(msg + notes)}", status_code=303)


@app.post("/settings/revoke/{job_type}")
def revoke(job_type: str):
    with db.tx() as conn:
        outbound.revoke_type(conn, job_type)
    return RedirectResponse("/requests#approved", status_code=303)


# ---------------------------------------------------------------- requests

SENT_FIRST_ROWS = 8
SENT_PAGE = 50


def _sent_rows(conn, tz, limit: int, offset: int = 0) -> list[dict]:
    """What left this server, the newest first: requests to the outside model and answers to connected apps alike."""
    rows = conn.execute(
        """SELECT o.at, o.destination, o.purpose, o.what, o.size_bytes, o.token_count, o.approved_by, o.caught, t.name
           FROM outbound_log o LEFT JOIN mcp_tokens t ON t.id = o.token_id
           ORDER BY o.at DESC, o.id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
    now = datetime.now(tz)
    out = []
    for at, dest, purpose, what, size, n_tokens, approved_by, caught, token_name in rows:
        local = at.astimezone(tz)
        day = ("Today" if local.date() == now.date() else "Yesterday" if (now.date() - local.date()).days == 1
               else f"{local:%-d %b}" if local.year == now.year else f"{local:%-d %b %Y}")
        out.append({"when": f"{day} {local:%H:%M}",
                    "to": "Outside model" if dest == "outside" else "Connected app", "token": token_name,
                    "what": what or outbound.purpose_label(purpose),
                    "ok": {"preview": "Approved by you", "job_type_approval": "Approved for 30 days"}.get(approved_by or "", ""),
                    "size": n_tokens if n_tokens is not None else (size or 0) // 4, "caught": caught})
    return out


def _waiting(conn, tz, pid: int | None = None) -> list[dict]:
    """The requests waiting for your OK, the oldest first, or just one of them."""
    rows = conn.execute(
        """SELECT id, job_type, destination, payload, replacements, created_at FROM outbound_pending
           WHERE status = 'pending' AND (%s::bigint IS NULL OR id = %s) ORDER BY id""", (pid, pid)).fetchall()
    out = []
    for pid, job_type, dest, payload, reps, created in rows:
        body = payload.get("body", payload) if isinstance(payload, dict) else payload
        out.append({"id": pid, "title": outbound.purpose_label(job_type), "what": outbound.counts(body),
                    "to": "the reviewing model, through a connected app" if dest == "mcp" else "the outside model",
                    "tokens": max(1, len(json.dumps(body, ensure_ascii=False, default=str)) // 4),
                    "asked": created.astimezone(tz), "replacements": len(reps or []), "body": body})
    return out


def _sample(conn, c, text: str):
    """(stored, sent out) for the anonymiser section: your own text, or a message picked from your chats."""
    if not text:
        row = conn.execute(
            """SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id
               LEFT JOIN persons p ON p.id = m.sender_person_id
               WHERE NOT ch.excluded AND ch.deleted_at IS NULL AND coalesce(NOT p.excluded, true)
                 AND m.media_type IS NULL AND length(m.body) BETWEEN 40 AND 280
               ORDER BY random() LIMIT 1""").fetchone()
        if not row:
            return None
        text = row[0]
    clean = Anonymiser(conn, c).pseudonymise(text, purpose="preview", sweep=False)
    return {"stored": text, "sent": clean.payload, "replaced": len(clean.replacements)}


def _held_kinds(conn, status: str, also: str = "", args: tuple = ()) -> dict | None:
    """The requests waiting in a status, by kind: {"kinds": in words, "total", "tokens": the most one needs of the
    budget}, or None when none wait. also narrows them (SQL, with args)."""
    rows = conn.execute(f"""SELECT type, count(*), max(budget_tokens) FROM jobs WHERE status = %s {also}
                            GROUP BY type ORDER BY count(*) DESC, type""", (status, *args)).fetchall()
    if not rows:
        return None
    kinds = [outbound.purpose_label(t) + (f" ({n:,} requests)" if n > 1 else "") for t, n, _k in rows]
    return {"kinds": " and ".join(filter(None, [", ".join(kinds[:-1]), kinds[-1]])),
            "total": sum(n for _t, n, _k in rows), "tokens": max((k or 0 for _t, _n, k in rows))}


def _budget_wait(conn, c, tz) -> dict | None:
    """Requests waiting for the outside model budget, by kind and in two groups: those that wait for the next month,
    with when it starts, and those larger than the whole budget, which only a higher one lets out (#283)."""
    budget = int(c.get("analysis.outside.monthly_token_budget") or 0)
    if not budget:  # no limit any more: the worker lets them go within a minute
        return None
    later = _held_kinds(conn, "waiting_budget", "AND coalesce(budget_tokens, 0) <= %s", (budget,))
    never = _held_kinds(conn, "waiting_budget", "AND budget_tokens > %s", (budget,))
    if not (later or never):
        return None
    return {"later": later, "never": never, "resets": overview.budget_resets(datetime.now(tz)), "budget": budget,
            "left": max(budget - outbound.month_tokens(conn), 0)}


def _gate_rows(st: dict, tz) -> list[dict]:
    """The privacy gate's checks (#3) in words: {"ok", "what", "detail"} each, with no names from the chats."""
    rows = []
    for ch in st["checks"]:
        key, state = ch["key"], ch["state"]
        if key == "recall":
            what = "Names caught on your own chats"
            again = " On the server, train it again with names-train --replace --groups, then restart the names service."
            if state == "not_measured" and ch.get("groups"):
                detail = ("The name model was trained in groups, but what it caught then isn't in this database." + again)
            elif state == "not_measured":
                detail = ("Not measured yet with the extra check and the name model on. On the server, run "
                          "anonymiser-eval --archive with both on.")
            elif state in ("other_archive", "unknown_archive"):
                why = ("The name model was trained on another archive, or on this one before its database was wiped"
                       if state == "other_archive" else "It isn't known which archive the name model was trained on")
                detail = (f"{why}, so how many names it catches on your own chats can't be measured. On the server, "
                          "train it again with names-train --replace, or set anonymiser.name_model.kind: gliner in "
                          "config.yaml. Then restart the names service and run anonymiser-eval --archive.")
            elif state == "unknown_names":
                detail = ("It isn't known which names the name model never saw, so how many it catches on your own chats "
                          "can't be measured. If you have just trained it again, restart the names service; if not, "
                          "train it again on the server with names-train --replace and then restart it. Then run "
                          "anonymiser-eval --archive.")
            else:
                when = ch["at"].astimezone(tz).strftime("%-d %b")
                lower = (f", {ch['lower_recall']:.1%} of those written in lower case"
                         if ch.get("lower_recall") is not None else "")
                whose = (f" of people left out of training in turn, in {ch['groups']} groups" if ch.get("groups") else
                         " of people the name model never saw in training" if ch.get("held_out") else "")
                detail = (f"{ch['recall']:.1%} of {ch['mentions']:,} names{whose}{lower}, measured {when} with "
                          f"{ch['measured']}. Needs {ch['need']:.0%}.")
                if ch.get("groups"):
                    detail += " This measures the way the model is trained, not these exact weights."
                    detail += {"other_model": " The names service runs another model, threshold or training now. If you "
                                              "have just trained it again, restart the names service; if not, train "
                                              "it again on the server with names-train --replace --groups.",
                               "other_settings": " The Presidio or regions setting, or the model that makes the "
                                                 "extra check, has changed since." + again,
                               "too_few": f" The measurement needs at least {ch.get('least', 0):,} names, and your "
                                          "chats mention fewer. Train it again once there are more, or set "
                                          "anonymiser.name_model.kind: gliner in config.yaml.",
                               "old": f" It is older than {ch.get('days')} days." + again}.get(state, "")
                elif state == "other_model":
                    detail += (" The names service runs another model, threshold or training now; run "
                               "anonymiser-eval --archive again.")
                elif state == "other_settings":
                    detail += (" It was measured before this version of tealeaves, or the Presidio or regions setting, or "
                               "the model that makes the extra check, has changed since. On the server, run "
                               "anonymiser-eval --archive again.")
                elif state == "too_few":
                    detail += f" The measurement needs at least {ch['least']:,} names; run it with a larger -n."
                    if ch.get("held_out"):
                        detail += (" If your chats name too few of those people, train the model again with "
                                   "names-train --replace --groups.")
                elif state == "old":
                    detail += f" It is older than {ch['days']} days; run it again."
        elif key == "name_model":
            what = "Name model"
            detail = {"off": "Off. Train it, start the names service and turn on anonymiser.name_model in "
                             "config.yaml.",
                      "down": "On, but the names service isn't answering.",
                      "ok": f"On and answering ({ch.get('model')})."}[state]
            if ch.get("forgotten_since"):
                n = ch["forgotten_since"]
                detail += (f" It was trained before {n:,} {'person was' if n == 1 else 'people were'} forgotten, so "
                           f"it still holds what it learned from their names. Train it again on the server: "
                           f"names-train --replace.")
        elif key == "extra_check":
            what = "Extra check"
            detail = {"off": "Off in Settings, under Privacy checks.",
                      "outside": "Off: your own model is at an outside address, so it never reads what the other "
                                 "passes missed.",
                      "down": "Off: your model isn't answering.",
                      "ok": "On: your own model reads each payload after the replacements."}[state]
        else:
            what = "Your own model"
            detail = {"lan": "On this network.",
                      "outside": "At an outside address, so it is treated as outside: it reads stand-ins only "
                                 "and the extra check doesn't run.",
                      "unknown": "Where it runs couldn't be checked: the model gateway didn't answer."}[state]
        rows.append({"ok": ch["ok"], "what": what, "detail": detail})
    return rows


def _checks_now(c, st: dict, tz) -> str:
    """The privacy checks in a line: how the last test went, and where the extra check is on."""
    recall = next((ch for ch in st["checks"] if ch["key"] == "recall"), {})
    if recall.get("mentions"):
        n = recall["mentions"]
        when = recall["at"].astimezone(tz).strftime("%-d %b")
        test = f"The last test, on {when}, caught {round(recall['recall'] * n):,} of {n:,} names."
    else:
        test = "They haven't been tested on your own chats yet."
    on = {k: bool(c.get(f"anonymiser.{k}")) for k in ("llm_sweep", "llm_sweep_mcp")}
    where = ("on" if all(on.values()) else "off" if not any(on.values())
             else f"{'on' if on['llm_sweep'] else 'off'} for the outside model and "
                  f"{'on' if on['llm_sweep_mcp'] else 'off'} for connected apps")
    return f"{test} The extra check is {where}."


@app.get("/requests", response_class=HTMLResponse)
def requests_page(request: Request):
    """Requests (#226): the requests waiting for your OK, the kinds approved for 30 days, and one list of
    everything that left this server. Testing the checks and the names found have pages of their own."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        gate_st = gate.status(conn, c)
        finds = _finds(conn, tz)
        ctx = {"waiting": _waiting(conn, tz),
               "approved": [{"kind": k, "title": outbound.purpose_label(k), "reviewer": k in cfg.CHECK_JOB_TYPES,
                             "until": (v + timedelta(days=outbound.APPROVAL_DAYS)).astimezone(tz)}
                            for k, v in sorted(outbound.approvals(conn).items(), key=lambda kv: kv[1])],
               "sent_total": conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0],
               "sent": _sent_rows(conn, tz, SENT_FIRST_ROWS), "budget": _budget_wait(conn, c, tz),
               "gate_wait": _held_kinds(conn, "waiting_gate"), "unreadable": _ordinary_finds(conn, c)["unreadable"]}
    return render(request, "requests.html", mode=c.get("analysis.outside.require_preview") or "per_job_type",
                  outside_on=cfg.outside_enabled(c), gate_open=gate_st["open"],
                  gate_reasons=gate.reasons(gate_st), checks_now=_checks_now(c, gate_st, tz),
                  replaced=sum(f["active"] for f in finds), retired=sum(f["retired"] for f in finds), **ctx)


@app.get("/requests/waiting/{pid}", response_class=HTMLResponse)
def requests_preview(request: Request, pid: int):
    """One waiting request, exactly as it would be sent, with the same answers as on the list."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        found = _waiting(conn, cfg.tz(c), pid)
    if not found:
        return RedirectResponse("/requests?msg=" + quote_plus("That request is no longer waiting.") + "#waiting", status_code=303)
    return render(request, "requests_preview.html", w=found[0],
                  mode=c.get("analysis.outside.require_preview") or "per_job_type")


@app.get("/requests/checks", response_class=HTMLResponse)
def requests_checks(request: Request, text: str = "", sample: bool = False):
    """The privacy checks: what each says now, and a text before and after them. The example runs the
    anonymiser only when asked for (sample=1 or your own text): on every visit it loaded the name checks into this
    process and asked the names service for nothing (#161)."""
    text = text.strip()[:2000]
    asked = bool(text or sample)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        gate_st = gate.status(conn, c)
        example = _sample(conn, c, text) if asked else None
        has_messages = asked or conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]
    return render(request, "requests_checks.html", gate_open=gate_st["open"], gate_rows=_gate_rows(gate_st, cfg.tz(c)),
                  sample=example, asked=asked, has_messages=has_messages, text=text,
                  own_reads=c.get("analysis.own_model_reads") or "names")


@app.get("/requests/names", response_class=HTMLResponse)
def requests_names(request: Request):
    """The names the checks found: how many are replaced in every text, and retiring a bad batch."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        finds, ordinary = _finds(conn, tz), _ordinary_finds(conn, c)
    return render(request, "requests_names.html", finds=finds, ordinary=ordinary, today=datetime.now(tz).date())


# Who saves finds that are then replaced in every later text, as the pages name them (#132).
FIND_SOURCES = {"presidio": "Name finder", "name_model": "Name model", "llm_sweep": "Extra check"}


def _finds(conn, tz) -> list[dict]:
    """Saved finds by who found them: how many are replaced everywhere, how many are retired, and the latest."""
    by = {r[0]: r for r in conn.execute(
        """SELECT source, count(*) FILTER (WHERE retired_at IS NULL), count(*) FILTER (WHERE retired_at IS NOT NULL),
                  max(created_at)
           FROM pseudonyms WHERE source = ANY(%s) GROUP BY source""", (list(FIND_SOURCES),))}
    return [{"source": s, "what": w, "active": by[s][1] if s in by else 0, "retired": by[s][2] if s in by else 0,
             "last": by[s][3].astimezone(tz) if s in by else None} for s, w in FIND_SOURCES.items()]


def _ordinary_finds(conn, c) -> dict:
    """The saved finds that are only ordinary English words (#138): the words replaced everywhere, for you to check,
    and how many are retired. Shown on this server only."""
    try:
        anon = Anonymiser(conn, c)
        active, retired = anon.ordinary_finds(), anon.ordinary_finds(retired=True)
    except Exception:  # no key, so nothing saved can be read
        return {"words": [], "active": 0, "retired": 0, "unreadable": 0}
    return {"words": sorted({v.lower() for _i, _s, v in active}), "active": len(active), "retired": len(retired),
            "unreadable": anon.unreadable_finds}


@app.post("/requests/names/ordinary")
def requests_ordinary_names(action: str = Form(...)):
    """Retire, or restore, just the saved finds that are only ordinary English words (#138)."""
    if action not in ("retire", "restore"):
        return RedirectResponse("/requests/names", status_code=303)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        ids = [i for i, _s, _v in Anonymiser(conn, c).ordinary_finds(retired=action == "restore")]
        if ids:
            conn.execute("UPDATE pseudonyms SET retired_at = " + ("now()" if action == "retire" else "NULL")
                         + " WHERE id = ANY(%s)", (ids,))
    n = len(ids)
    if not n:
        msg = f"No saved finds that are ordinary words were left to {action}."
    elif action == "retire":
        msg = (f"Retired {n:,} saved find{'s' if n != 1 else ''} that {'are' if n != 1 else 'is an'} ordinary "
               f"word{'s' if n != 1 else ''}. A check that finds one again still replaces it in that text.")
    else:
        msg = (f"Restored {n:,} saved find{'s' if n != 1 else ''} that {'are' if n != 1 else 'is an'} ordinary "
               f"word{'s' if n != 1 else ''}. They are replaced in every text again.")
    return RedirectResponse("/requests/names?msg=" + quote_plus(msg), status_code=303)


@app.post("/requests/names")
def requests_retire_names(source: str = Form(...), since: str = Form(""), action: str = Form(...)):
    """Retire, or restore, one detector's finds saved on or after a day: a bad batch stops being replaced everywhere."""
    if source not in FIND_SOURCES or action not in ("retire", "restore"):
        return RedirectResponse("/requests/names", status_code=303)
    try:
        day = date.fromisoformat(since)
    except ValueError:
        return RedirectResponse("/requests/names?error=" + quote_plus("Choose the first day of the finds to "
                                                                     f"{action}."), status_code=303)
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        if action == "retire":
            n = conn.execute("""UPDATE pseudonyms SET retired_at = now()
                                WHERE source = %s AND created_at >= %s AND retired_at IS NULL""",
                             (source, start)).rowcount
        else:
            n = conn.execute("""UPDATE pseudonyms SET retired_at = NULL
                                WHERE source = %s AND created_at >= %s AND retired_at IS NOT NULL""",
                             (source, start)).rowcount
    which = f"{FIND_SOURCES[source]} finds saved on or after {day.strftime('%-d %b %Y')}"
    if not n:
        msg = f"No {which} were left to {action}."
    elif action == "retire":
        msg = (f"Retired {n:,} {which}. They are no longer replaced in every text; a check that finds one again "
               "still replaces it there.")
    else:
        msg = f"Restored {n:,} {which}. They are replaced in every text again."
    return RedirectResponse("/requests/names?msg=" + quote_plus(msg), status_code=303)


@app.get("/requests/sent", response_class=HTMLResponse)
def requests_sent(request: Request, page: int = 1):
    """Every send, newest first, 50 to a page."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        total = conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0]
        pages = max(1, -(-total // SENT_PAGE))
        page = min(max(page, 1), pages)
        rows = _sent_rows(conn, tz, SENT_PAGE, (page - 1) * SENT_PAGE)
    return render(request, "requests_sent.html", sent=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * SENT_PAGE + 1, last=(page - 1) * SENT_PAGE + len(rows))


def _decide(pid: int, action: str) -> str:
    """Approve, approve the kind for 30 days, or decline one waiting request. Returns what to say."""
    with db.tx() as conn:
        # Locked: a Forget deleting this request right now (#275) finishes first, and then there is nothing to approve.
        row = conn.execute("""SELECT job_id, job_type FROM outbound_pending WHERE id = %s AND status = 'pending'
                              FOR UPDATE""", (pid,)).fetchone()
        if not row:  # decided already, or deleted with what it was made from
            return "That request is no longer waiting."
        job_id, job_type = row
        label = outbound.purpose_label(job_type)
        if action in ("approve", "approve_type"):
            conn.execute("UPDATE outbound_pending SET status = 'approved', decided_at = now() WHERE id = %s", (pid,))
            if action == "approve_type":
                outbound.approve_type(conn, job_type)
                # the other requests of this kind that were waiting go too
                held = [r[0] for r in conn.execute(
                    """UPDATE outbound_pending SET status = 'approved_by_type', decided_at = now()
                       WHERE job_type = %s AND status = 'pending' RETURNING job_id""", (job_type,))]
                if held:
                    conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                                    WHERE id = ANY(%s) AND status = 'awaiting_approval'""", (held,))
            conn.execute("UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0 WHERE id = %s", (job_id,))
            return (f"Approved. {label} requests go without asking for {outbound.APPROVAL_DAYS} days."
                    if action == "approve_type" else "Approved. It goes out once, exactly as previewed.")
        conn.execute("UPDATE outbound_pending SET status = 'rejected', decided_at = now() WHERE id = %s", (pid,))
        conn.execute("UPDATE jobs SET status = 'failed', last_error = 'payload rejected by you' WHERE id = %s",
                     (job_id,))
        return "Declined. Nothing was sent."


@app.post("/requests/waiting/{pid}")
def requests_decide(pid: int, action: str = Form(...), kind: str = Form("")):
    """Your answer to one waiting request. kind, ticked, lets that kind go without asking for 30 days."""
    if action not in ("approve", "approve_type", "reject"):
        return RedirectResponse("/requests#waiting", status_code=303)
    if action == "approve" and kind:
        with db.tx() as conn:  # ticked on a page opened before Settings asked about every request
            action = "approve" if cfg.Config.load(conn).get("analysis.outside.require_preview") == "always" else "approve_type"
    return RedirectResponse("/requests?msg=" + quote_plus(_decide(pid, action)) + "#waiting", status_code=303)


@app.post("/requests/waiting")
def requests_answer(approve: str = Form(""), decline: str = Form(""), kind: str = Form("")):
    """The same, from the list, where one form holds every request's buttons and the one tick under them."""
    pid = _int_or_none(approve or decline)
    if pid is None:
        return RedirectResponse("/requests#waiting", status_code=303)
    return requests_decide(pid, "approve" if approve else "reject", kind)


@app.post("/requests/approved/{job_type}/stop")
def requests_stop(job_type: str):
    with db.tx() as conn:
        outbound.revoke_type(conn, job_type)
    return RedirectResponse("/requests?msg=" + quote_plus(
        f"Stopped. {outbound.purpose_label(job_type)} requests ask you again from the next one.") + "#approved",
        status_code=303)


# The pages Privacy replaced, kept as addresses so old links and bookmarks still land somewhere.
# ---------------------------------------------------------------- life events

EVENT_YEARS_OPEN = 3  # the most recent years are listed open; older ones fold away


def _event_people(conn, also: int | None = None) -> list:
    """Whose an event can be: tracked people, plus one more (the person it already belongs to)."""
    return conn.execute(
        """SELECT id, display_name FROM persons
           WHERE forgotten_at IS NULL AND (tracked OR id = %s) AND id <> coalesce(%s, 0)
           ORDER BY display_name""", (also, db.me_person_id(conn))).fetchall()


def _event_form(at: str, text: str, person_id: str) -> tuple[date, str, int | None] | str:
    """The checked fields of an event, or what is wrong with them."""
    text = " ".join(text.split())[:200]
    if not text:
        return "Say what happened in a few words."
    try:
        day = date.fromisoformat(at)
    except ValueError:
        return "Pick the date it happened."
    pid = _int_or_none(person_id)
    if pid is not None:
        with db.tx() as conn:
            if not conn.execute("SELECT 1 FROM persons WHERE id = %s AND forgotten_at IS NULL", (pid,)).fetchone():
                return "That person is no longer here."  # merged or forgotten since the page was opened
    return day, text, pid


def _event_back(back: str) -> tuple[str, str]:
    """Where to go after adding: back to the person page it was added from, else the list."""
    if re.fullmatch(r"/people/\d+", back):
        return back, "#together"
    return "/events", "#events"


@app.get("/events", response_class=HTMLResponse)
def events(request: Request, person: int | None = None):
    with db.tx() as conn:
        tzname = _tz_name(conn)
        rows = conn.execute(
            """SELECT a.id, (a.at AT TIME ZONE %s)::date, a.text, a.person_id, p.display_name
               FROM annotations a LEFT JOIN persons p ON p.id = a.person_id
               WHERE a.kind = 'life_event' ORDER BY a.at DESC, a.id DESC""", (tzname,)).fetchall()
        people = _event_people(conn, person)
        today = _today(conn)
    years, older = [], []
    for aid, day, text, pid, name in rows:
        e = {"id": aid, "day": day, "text": text, "pid": pid, "name": name}
        if day.year > today.year - EVENT_YEARS_OPEN:
            if not years or years[-1]["year"] != day.year:
                years.append({"year": day.year, "events": []})
            years[-1]["events"].append(e)
        else:
            older.append(e)
    extra = {e["pid"]: e["name"] for e in [x for y in years for x in y["events"]] + older if e["pid"]}
    choices = people + [(pid, name) for pid, name in extra.items() if pid not in {p[0] for p in people}]
    return render(request, "events.html", years=years, older=older, total=len(rows), people=people,
                  choices=sorted(choices, key=lambda c: c[1].casefold()), person=person,
                  oldest_open=today.year - EVENT_YEARS_OPEN + 1, today=today)


@app.post("/events")
def add_event(at: str = Form(""), text: str = Form(""), person_id: str = Form(""), back: str = Form("")):
    form = _event_form(at, text, person_id)
    where, anchor = _event_back(back)
    if isinstance(form, str):
        key = "event_error" if anchor == "#together" else "error"
        return _go(f"{where}?{key}={quote_plus(form)}{anchor}", "/events")
    day, text, pid = form
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO annotations (at, person_id, kind, text)
               VALUES ((%s::date + time '12:00') AT TIME ZONE %s, %s, 'life_event', %s)""",
            (day, _tz_name(conn), pid, text))
    key = "added" if anchor == "#together" else "msg"
    return _go(f"{where}?{key}={quote_plus('Added “' + text + '”.')}{anchor}", "/events")


@app.post("/events/{aid}")
def edit_event(aid: int, at: str = Form(""), text: str = Form(""), person_id: str = Form("")):
    form = _event_form(at, text, person_id)
    if isinstance(form, str):
        return RedirectResponse(f"/events?error={quote_plus(form)}", status_code=303)
    day, text, pid = form
    with db.tx() as conn:
        n = conn.execute(
            """UPDATE annotations SET at = (%s::date + time '12:00') AT TIME ZONE %s, text = %s, person_id = %s
               WHERE id = %s AND kind = 'life_event'""", (day, _tz_name(conn), text, pid, aid)).rowcount
    msg = "Saved." if n else "That event was already deleted."
    return RedirectResponse(f"/events?msg={quote_plus(msg)}", status_code=303)


@app.post("/events/{aid}/delete")
def delete_event(aid: int):
    with db.tx() as conn:
        row = conn.execute("DELETE FROM annotations WHERE id = %s AND kind = 'life_event' RETURNING text",
                           (aid,)).fetchone()
    msg = f"Deleted “{row[0]}”." if row else "That event was already deleted."
    return RedirectResponse(f"/events?msg={quote_plus(msg)}", status_code=303)


# ---------------------------------------------------------------- apps

CALLS_PAGE = 50
MCP_PORT = 8081
MCP_SILENT = timedelta(minutes=11)  # two missed beats (one every 5 minutes, #104) and a minute to spare
MCP_CHECK_SECONDS = 2.0  # the live check (#17) waits this long for the MCP server's /healthz


def _mcp_live(c, now: datetime) -> dict | None:
    """Ask the MCP server's /healthz at mcp.internal_url (#17). None when that isn't set; otherwise
    {"ok": bool, "why": what went wrong, "at": when it was asked}. Never follows a redirect."""
    url = (c.get("mcp.internal_url") or "").strip().rstrip("/")
    if not url:
        return None
    out = {"ok": False, "why": "", "at": f"{now:%H:%M}"}
    if not url.startswith(("http://", "https://")):
        out["why"] = "mcp.internal_url isn't an http:// or https:// address"
        return out
    import httpx
    try:
        r = httpx.get(url + "/healthz", timeout=MCP_CHECK_SECONDS, follow_redirects=False)
    except httpx.TimeoutException:
        out["why"] = f"no answer within {MCP_CHECK_SECONDS:g} seconds"
        return out
    except httpx.HTTPError as e:
        out["why"] = f"couldn't connect ({type(e).__name__})"
        return out
    try:
        answered = r.status_code == 200 and r.json().get("ok") is True
    except ValueError:
        answered = False
    out.update(ok=answered, why="" if answered else f"it answered HTTP {r.status_code}, not the health check")
    return out


def _since_words(then: datetime | None, now: datetime) -> str:
    """How long ago, to the minute when recent: "just now", "4 minutes ago", "3 hours ago", "2 Dec"."""
    if then is None:
        return "Never"
    secs = (now - then).total_seconds()
    if secs < 60:
        return "Just now"
    if secs < 3600:
        n = int(secs // 60)
        return f"{n} minute{'s' if n != 1 else ''} ago"
    if secs < 86400:
        n = int(secs // 3600)
        return f"{n} hour{'s' if n != 1 else ''} ago"
    days = int(secs // 86400)
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{then:%-d %b}" if then.year == now.year else f"{then:%-d %b %Y}"


def _mcp_address(request: Request, c: cfg.Config) -> tuple[str, bool]:
    """(address, guessed): mcp.public_url from config.yaml, else this page's host on the MCP port."""
    url = (c.get("mcp.public_url") or "").strip()
    if url:
        return url, False
    return f"http://{request.url.hostname or 'localhost'}:{MCP_PORT}/mcp", True


def _call_rows(conn, tz, limit: int, offset: int = 0) -> list[dict]:
    rows = conn.execute(
        """SELECT k.at, k.tool, k.args, k.status, k.detail, k.size_bytes, k.token_id, t.name
           FROM mcp_calls k LEFT JOIN mcp_tokens t ON t.id = k.token_id
           ORDER BY k.at DESC, k.id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
    now = datetime.now(tz)
    out = []
    for at, tool, args, status, detail, size, token_id, name in rows:
        local = at.astimezone(tz)
        day = ("Today" if local.date() == now.date() else "Yesterday" if (now.date() - local.date()).days == 1
               else f"{local:%-d %b}" if local.year == now.year else f"{local:%-d %b %Y}")
        if status == "ok":
            result = "Returned, " + (f"{max(1, round(size / 1024)):,} KB" if (size or 0) >= 512 else f"{size or 0:,} bytes")
        elif status == "refused":
            result = "Refused: this token may not use that tool"
        else:
            result = f"Failed: {detail or 'an error on this server'}"
        out.append({"when": f"{day}, {local:%H:%M}", "token": name if token_id else tokens.SERVER_TOKEN,
                    "asked": tokens.args_text(tool, args), "result": result, "status": status})
    return out


def _token_rows(conn, tz) -> list[dict]:
    rows = conn.execute(
        """SELECT id, name, last4, scope, created_at, last_used_at, expires_at, prev_valid_until
           FROM mcp_tokens WHERE revoked_at IS NULL ORDER BY lower(name)""").fetchall()
    now = datetime.now(tz)
    out = []
    for tid, name, last4, scope, created, used, expires, grace in rows:
        out.append({"id": tid, "name": name, "last4": last4, "scope": list(scope),
                    "can": tokens.scope_label(scope), "created": created.astimezone(tz),
                    "used": _since_words(used.astimezone(tz) if used else None, now),
                    "expired": bool(expires and expires.astimezone(tz) <= now),
                    "expires": expires.astimezone(tz) if expires else None,
                    "grace": grace.astimezone(tz) if grace and grace.astimezone(tz) > now else None})
    return out


def _apps(request: Request, created: dict | None = None, error: str | None = None, form: dict | None = None):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        rows = _token_rows(conn, tz)
        total, bad = conn.execute("SELECT count(*), count(*) FILTER (WHERE status <> 'ok') FROM mcp_calls").fetchone()
        last = conn.execute("SELECT max(at) FROM mcp_calls WHERE status = 'ok'").fetchone()[0]
        server_used = conn.execute("SELECT max(at) FROM mcp_calls WHERE token_id IS NULL").fetchone()[0]
        beat = cfg.get_state(conn, "mcp_heartbeat")
    now = datetime.now(tz)
    try:
        beat = datetime.fromisoformat(beat).astimezone(tz) if beat else None
    except (TypeError, ValueError):
        beat = None
    # The MCP server notes it is up every 5 minutes; 11 minutes without a note means it isn't answering. With
    # mcp.internal_url set, the page asks it directly instead (#17).
    live = _mcp_live(c, now) if c.get("mcp.enabled", True) else None
    down = bool(c.get("mcp.enabled", True)) and (
        not live["ok"] if live else (beat is None or now - beat > MCP_SILENT))
    address, guessed = _mcp_address(request, c)
    response = render(request, "apps.html", tokens=rows, calls_total=total, calls_bad=bad,
                      last_call=_since_words(last.astimezone(tz), now).lower() if last else None,
                      address=address, guessed=guessed, mcp_on=c.get("mcp.enabled", True),
                      server_token=bool(cfg.read_secret("mcp_token", required=False)),
                      server_used=_since_words(server_used.astimezone(tz) if server_used else None, now),
                      server_scope=tokens.scope_label(tokens.SERVER_TOOLS),
                      tools=tokens.TOOLS, check_tools={**tokens.TEXT_TOOLS, **tokens.CHECK_TOOLS}, presets=tokens.PRESETS,
                      expiry=tokens.EXPIRY_CHOICES,
                      created=created, error=error, form=form or {}, mcp_down=down, mcp_live=live,
                      mcp_beat=(f"{beat:%H:%M}" if beat.date() == now.date() else f"{beat:%-d %b, %H:%M}") if beat else None)
    response.headers["Cache-Control"] = "no-store"  # a page that shows a new token must not be kept
    return response


@app.get("/apps", response_class=HTMLResponse)
def apps_page(request: Request):
    """Apps that ask tealeaves questions: The reviewing model Code over MCP with its tokens, the reviewing model and ChatGPT, recent calls."""
    return _apps(request)


def _scope_from(form) -> list[str]:
    preset = form.get("preset") or "all"
    if preset in tokens.PRESETS:
        return list(tokens.PRESETS[preset][1])
    return tokens.clean_scope(form.getlist("tool"))


@app.post("/apps/tokens", response_class=HTMLResponse)
async def apps_new_token(request: Request):
    """Make a token. The page that comes back shows its value once; it is not stored and can't be shown again."""
    form = await request.form()
    name = tokens.clean_name(form.get("name") or "")
    scope = _scope_from(form)
    days = form.get("expires") or ""
    keep = {"name": name, "preset": form.get("preset") or "all", "expires": days}
    if not name:
        return _apps(request, error="Give the token a name, such as the app or computer that will use it.",
                             form=keep)
    if not scope:
        return _apps(request, error="Tick at least one tool the token may use.", form=keep)
    if days not in tokens.EXPIRY_CHOICES:
        return _apps(request, error="Pick when the token stops working.", form=keep)
    with db.tx() as conn:
        taken = conn.execute("SELECT 1 FROM mcp_tokens WHERE lower(name) = lower(%s) AND revoked_at IS NULL",
                             (name,)).fetchone()
        if taken:
            return _apps(request, error=f'A token called "{name}" already exists. Pick another name, or '
                                                f'rotate that one.', form=keep)
        tid, value = tokens.create(conn, name, scope, int(days) if days else None)
    return _apps(request, created={"id": tid, "name": name, "value": value, "rotated": False})


@app.post("/apps/tokens/{tid}/rotate", response_class=HTMLResponse)
def apps_rotate(request: Request, tid: int):
    with db.tx() as conn:
        value = tokens.rotate(conn, tid)
        name = conn.execute("SELECT name FROM mcp_tokens WHERE id = %s", (tid,)).fetchone()
    if not value:
        return RedirectResponse("/apps?error=" + quote_plus("That token was revoked, so it can't be rotated."),
                                status_code=303)
    return _apps(request, created={"id": tid, "name": name[0], "value": value, "rotated": True})


@app.post("/apps/tokens/{tid}/revoke")
def apps_revoke(tid: int):
    with db.tx() as conn:
        name = tokens.revoke(conn, tid)
    msg = (f'Token "{name}" revoked. Apps using it are refused from now on.' if name
           else "That token was already revoked.")
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


@app.post("/apps/tokens/{tid}/scope")
async def apps_scope(request: Request, tid: int):
    scope = _scope_from(await request.form())
    if not scope:
        return RedirectResponse("/apps?error=" + quote_plus("Tick at least one tool, or revoke the token.")
                                + "#tokens", status_code=303)
    with db.tx() as conn:
        ok = tokens.set_scope(conn, tid, scope)
    msg = f"Saved. The token can now use: {tokens.scope_label(scope)}." if ok else "That token was revoked."
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


@app.get("/apps/calls", response_class=HTMLResponse)
def apps_calls(request: Request, page: int = 1):
    """Every call from a connected app, newest first, 50 to a page."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        total = conn.execute("SELECT count(*) FROM mcp_calls").fetchone()[0]
        pages = max(1, -(-total // CALLS_PAGE))
        page = min(max(page, 1), pages)
        rows = _call_rows(conn, tz, CALLS_PAGE, (page - 1) * CALLS_PAGE)
    return render(request, "apps_calls.html", calls=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * CALLS_PAGE + 1, last=(page - 1) * CALLS_PAGE + len(rows))


# ---------------------------------------------------------------- moved pages (#221, #356)

# Old address: new one, for every address that was in a release. Kept for good, so bookmarks and links keep working, and
# each goes straight to where the page is now: change the new address here when a page moves again. The longer of two
# addresses comes first.
MOVED = {"/integrations": "/apps", "/telegram": "/import", "/imports/resume": "/import/resume", "/imports": "/import/history",
         "/log": "/findings", "/outbound": "/requests/sent", "/privacy/finds": "/requests/names", "/privacy": "/requests"}
# Old pages without pages under them; some are a part of a page now.
MOVED_ALONE = {"/annotations": ("/events", ""), "/approvals": ("/requests", "waiting"), "/preview": ("/requests/checks", "sees")}


def _moved(new: str, part: str = ""):
    def go(request: Request, rest: str = ""):
        q = request.url.query
        to = new + ("/" + rest if rest else "") + ("?" + q if q else "") + ("#" + part if part else "")
        return RedirectResponse(to, status_code=308)  # permanent, and a form's POST stays a POST
    return go


for _old, _new in MOVED.items():
    app.add_api_route(_old, _moved(_new), methods=["GET", "HEAD", "POST"], include_in_schema=False)
    app.add_api_route(_old + "/{rest:path}", _moved(_new), methods=["GET", "HEAD", "POST"], include_in_schema=False)
for _old, (_new, _part) in MOVED_ALONE.items():
    app.add_api_route(_old, _moved(_new, _part), methods=["GET", "HEAD"], include_in_schema=False)


# Their forms, for a page left open across an upgrade.
@app.post("/approvals/{pid}")
def decide(pid: int, action: str = Form(...)):
    return requests_decide(pid, action, "")


@app.post("/annotations")
def add_annotation_moved(at: str = Form(""), text: str = Form(""), person_id: str = Form("")):
    return add_event(at=at, text=text, person_id=person_id, back="")


@app.post("/annotations/{aid}/delete")
def delete_annotation_moved(aid: int):
    return delete_event(aid)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("API_PORT", "8080")), log_level="info")
