"""The Overview and Status pages."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import config as cfg, db, health, jobs, logs, model_download, model_switch, models, photos, readiness, recovery, reminder, schedules
from ... import telegram_account as tg
from ...analysis import retrieval
from ... import words as vocab
from ...metrics import push
from ...privacy import gate, id_key, level, outbound
from .. import figures, overview
from .follow_ups import local_days, note as decision_note
from .shared import render, TRACKED_PEOPLE

router = APIRouter()


def _problems(conn, tz) -> list[dict]:
    """What has paused work and needs saying (#56): a setting that keeps chats out but can't be read (#639, #640), who you forgot can't be
    told without the key (#596), Telegram signed out, Telegram asking to wait, a one-off job
    holding the GPU (#78), a model that its server doesn't have or whose server isn't answering (#428, #533), your own model waiting for the names service (#467), an
    embedding model that isn't on your network (#408). Or that there is no model, which pauses nothing."""
    c = cfg.Config.load(conn)
    out = [{"kind": "unread", "setting": u} for u in c.unread]
    if forgotten := id_key.for_pages(conn):
        out.append(forgotten)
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
    download = model_download.state(conn)
    if download:
        alone = bool(models.no_answers(conn, c))
        also = retrieval.on(c) and models.writes(conn, c, *retrieval.QUERIES)

        def reads(name):
            return "reading" in download["for"].get(name, ())
        out += [{"kind": "download", "model": name, "error": why, "reads": reads(name), "also": also, "alone": alone,
                 "command": models.pull_command(name)} for name, why in download["failed"].items()]
        if download["model"]:
            out.append({"kind": "download", "model": download["model"], "next": download["next"], "reads": reads(download["model"]), "also": also, "alone": alone,
                        "done": _size(download["done"]) if download["total"] else None, "total": _size(download["total"])})
    if wrong := reminder.in_words(conn)["wrong"]:  # it says nothing by itself when it doesn't come (#593)
        out.append({"kind": "reminder", "why": wrong})
    if not models.writes(conn, c) and not models.no_answers(conn, c):  # questions alone are set to the outside model (#8)
        out.append({"kind": "no_summaries"})
    elif not models.writes(conn, c):  # nothing is wrong with a model that was never there (#586)
        out.append({"kind": "no_model", "search": models.has_search(conn, c), "flag": not models.has_search(conn, c)})
        if not models.has_search(conn, c):
            return out
    out += [{**s, **({"last_ok": _since_day(s["last_ok"].astimezone(tz), now)} if s.get("last_ok") else {})}
            for s in models.stops(conn, c)]
    reader = models.has_reader(conn, c)
    if reader and gate.unchecked(conn):
        out.append({"kind": "unchecked", "why": gate.why_stand_ins(c)})
    if c.get("analysis.embeddings", True) and models.has_search(conn, c) and (why := gate.embedding_refused(conn, c)):
        out.append({"kind": "embedding", "why": why, "alone": bool(models.no_answers(conn, c))})
    return out


def _gpu_paused(conn, tz) -> dict | None:
    """The notice for a one-off job holding the GPU queue (#78), or None while nothing holds it."""
    hold = jobs.gpu_hold(conn)
    if not hold:
        return None
    return {"kind": "gpu_hold", "by": hold["by"], "until": _since_day(hold["until"].astimezone(tz), datetime.now(tz))}


BACKUP_STALE_DAYS = schedules.STALE_DAYS      # a backup older than this is a warning on Status (#4)
FAILED_ROWS = 20            # failed jobs under Needs a look, the newest
BACKUP_STUCK_HOURS = 6     # a backup still marked running after this was stopped before it finished


def _size(n: int) -> str:
    """Bytes as the Status page says them: 1.2 GB, 340 MB, 12 KB."""
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2)):
        if n >= size:
            return f"{n / size:.1f} {unit}" if n < 10 * size else f"{n / size:,.0f} {unit}"
    return f"{max(1, round(n / 1024)):,} KB"


def _backup(conn, tz) -> dict:
    """Where the nightly backups stand (#4): the newest good one, and whether the newest try failed or it is too old.
    kind is none (no backup has ever been tried), ok, failed, weekly (its daily copy is good, and its weekly one went wrong) or
    stale."""
    rows = conn.execute(
        f"""SELECT status, started_at, finished_at, bytes, error,
                  status = 'running' AND started_at < now() - make_interval(hours => %s), {schedules.BACKED_UP}
           FROM backups ORDER BY started_at DESC, id DESC LIMIT 50""", (BACKUP_STUCK_HOURS,)).fetchall()
    if not rows:
        return {"kind": "none"}
    now = datetime.now(tz)
    good = next((r for r in rows if r[6]), None) or conn.execute(  # or before all of those
        f"""SELECT status, started_at, finished_at, bytes, error, false, true FROM backups WHERE {schedules.BACKED_UP}
           ORDER BY started_at DESC, id DESC LIMIT 1""").fetchone()
    out = {"last_ok": _day_and_time(good[2].astimezone(tz), now) if good else None,
           "size": _size(good[3] or 0) if good else None}
    newest = next((r for r in rows if r[0] != "running" or r[5]), None)  # a try that has ended
    if newest and newest is not good and (good is None or newest[1] > good[1]):
        error = "it stopped before it finished" if newest[5] else (newest[4] or "no reason was recorded")
        return {**out, "kind": "failed", "error": error}
    if good is None:
        return {**out, "kind": "running"}
    days = (now - good[2].astimezone(tz)).days
    if days >= BACKUP_STALE_DAYS and not readiness.demo():  # no backup service runs there: the demo's is an example
        return {**out, "kind": "stale", "days": days}
    if good[0] == "failed":
        return {**out, "kind": "weekly", "error": good[4]}
    return {**out, "kind": "ok"}


def _day_and_time(then: datetime, now: datetime) -> str:
    """today at 02:30, yesterday at 02:30, or 18 Dec at 02:30."""
    days = (now.date() - then.date()).days
    day = "today" if days == 0 else "yesterday" if days == 1 else f"{then:%-d %b}"
    return f"{day} at {then:%H:%M}"


def _since_day(then: datetime, now: datetime) -> str:
    """A time today as 20:31, one on another day, earlier or later, as 18 Dec, 20:31."""
    return f"{then:%H:%M}" if then.date() == now.date() else f"{then:%-d %b, %H:%M}"


@router.post("/model-server/check")
def model_server_check():
    """Ask the worker to try the model server at once instead of waiting out the minute."""
    with db.tx() as conn:
        health.check_now(conn)
    return RedirectResponse("/status?msg=" + quote_plus("Asked the worker to try the model server now. This page "
                                                   "updates when it answers."), status_code=303)


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    """The Overview (#222): what waits for you and what changed since your last visit."""
    account = request.state.account if hasattr(request.state, "account") else None
    live = request.headers.get("x-tealeaves-live") == "1" or "hx-request" in request.headers
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        now = datetime.now(tz)
        since = None if live else overview.visit(conn, account and account.get("id"), now)
        view = overview.build(conn, c, tz, since, now, _backup(conn, tz))
        for group in view["follow_ups"].values():
            local_days(group["rows"], tz)
        paused = [p for p in _problems(conn, tz) if p["kind"] != "no_model"]  # the setup list says it, and Status
        if (n := overview.failed_jobs(conn)) and not readiness.demo():  # it stands with what stops the work (#428)
            paused.append({"kind": "failed", "text": overview.failed_words(n)})
        decision = decision_note(conn, request)
    return render(request, "overview.html", o=view, paused=paused, decision=decision)


@router.post("/setup/close")
def close_setup():
    """Put the setup list away for good. Status keeps saying what is ready."""
    with db.tx() as conn:
        readiness.close(conn)
    return RedirectResponse("/?msg=" + quote_plus("The setup list is closed. Status shows what is ready."), status_code=303)


@router.get("/status", response_class=HTMLResponse)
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
               ORDER BY id DESC LIMIT %s""", (FAILED_ROWS,)).fetchall()
        failed_total = overview.failed_jobs(conn)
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
        sends_figures = bool(push.address(conn, c))
        failing = [r for r in models.roles(conn, c) if r.id in ("reader", "embeddings") and r.test and not r.test["ok"]]
        reading, search = model_switch.reading(conn, c), model_switch.search(conn, c)
        ready = readiness.parts(conn, c, backup)
        collation = [f"{n}: set up with {old}, the server has {new}" for n, old, new in db.collation_mismatches(conn)]
        model = models.writes(conn, c, "session_summary")
    env = cfg.from_env()
    env.unknown = [name for name in env.unknown if not any(u.in_env and u.set_as.partition("=")[0] == name for u in c.unread)]  # said above
    problems = [{"id": f[0], "what": JOB_WHAT.get(f[1], f[1].replace("_", " ").capitalize()), "who": whose.get(f[0]),
                 "question": f[2].get("question_id") if outbound.declined(f[1], f[4]) else None,
                 "tries": f[3], "error": logs.clean_addresses(f[4]).strip().splitlines()[0][:240] if f[4] else ""} for f in failed]
    return render(request, "status.html", queues=q, failed=problems, failed_total=failed_total, counts=counts, steps=steps, cover=cover,
                  paused=paused, creds=creds, tests=failing, reading=reading, search=search, backup=backup, collation=collation, imports_any=imports_any,
                  pictures=pictures, env=env, careful=c.careful, levels=level.raised(c), sends_figures=sends_figures, ready=ready, model=model, demo=readiness.demo(),
                  zone_set=bool(cfg.is_set(c, "timezone") and str(c.get("timezone") or "").strip()),
                  asked_outside=c.kept_local.get("analysis.routes.ask"),
                  unknown_zone=cfg.unknown_zone(c), zone_line=cfg.zone_line(c), zone_in_env="timezone" in c.env)


@router.get("/status/recovery", response_class=HTMLResponse)
def recovery_page(request: Request, msg: str = "", error: str = ""):
    """The recovery checklist (#405): what this install needs besides the backup, and when a restore was last tried."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        today = datetime.now(tz).date()
        return render(request, "recovery.html", items=recovery.items(conn, c), backup=_backup(conn, tz), today=today,
                      tried=recovery.tried(conn, today), msg=msg, error=error)


@router.post("/status/recovery/tried")
def restore_tried(on: str = Form("")):
    """Record the day a restore was last tried; an empty one takes the record away."""
    with db.tx() as conn:
        wrong = recovery.record(conn, on, datetime.now(cfg.tz(cfg.Config.load(conn))).date())
    said = ("error=" + quote_plus(wrong)) if wrong else "msg=" + quote_plus("Saved." if on else "The day was removed.")
    return RedirectResponse(f"/status/recovery?{said}", status_code=303)


JOB_WHAT = {
    "session_summary": "Summarising conversations", "topics": "Finding topics", "open_loops": f"Finding {vocab.FOLLOW_UPS}",
    "person_labels": "Describing how someone writes", "self_profile": "Your own profile",
    "post_import": "Reading an import", "classify": "Scoring moods", "rollups": "Counting messages",
    "embed_sessions": "Indexing conversations for search", "index_passages": "Indexing the words in messages",
    "embed_passages": "Indexing messages by meaning", "prepare_for_apps": "Preparing conversations for connected apps",
    "metrics_push": "Sending figures to Grafana",
    "track_changed": "Starting on a newly tracked person", "ask": "Answering a question", "model_test": "Testing a model",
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


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int):
    """Try a failed job again. If the same work has been queued again since, the failed copy is cleared instead."""
    with db.tx() as conn:
        row = conn.execute("SELECT status, dedupe_key, type, last_error FROM jobs WHERE id = %s", (job_id,)).fetchone()
        if row is None or row[0] != "failed":
            return RedirectResponse("/status?msg=" + quote_plus("That job isn't waiting to be tried again."), status_code=303)
        if outbound.declined(row[2], row[3]):
            return RedirectResponse("/status?msg=" + quote_plus("You declined that request, so it isn't tried again."), status_code=303)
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
