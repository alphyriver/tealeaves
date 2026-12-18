"""Small web UI (FastAPI + HTMX): import status, people to track or exclude, skipped chats, settings,
Claude payload approvals, the outbound log and life-event annotations.

It has no login of its own: put it behind your reverse proxy with OIDC, and bind it to the LAN only. With
API_TRUSTED_PROXIES and API_AUTH_HEADER set, requests that skip the proxy are refused (see guard.py).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from .. import config as cfg
from .. import db, jobs
from ..metrics import push
from ..privacy import outbound
from ..privacy.anonymiser import TOKEN_RE, Anonymiser
from . import guard
from .. import telegram_account as tg

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
app = FastAPI(title="tealeaves", docs_url=None, redoc_url=None)
app.add_middleware(guard.SameOriginPosts)
app.add_middleware(guard.ProxyGuard, **guard.from_env())
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


def highlight(text: str) -> Markup:
    """Escape text and mark every pseudonym token so you can see what was replaced."""
    out = escape(text)
    return Markup(TOKEN_RE.sub(lambda m: f'<mark class="tok">{m.group(0)}</mark>', str(out)))


templates.env.filters["highlight"] = highlight
templates.env.filters["pretty"] = lambda v: json.dumps(v, ensure_ascii=False, indent=2)


def render(request: Request, name: str, **ctx):
    with db.tx() as conn:
        pending = conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending'").fetchone()[0]
    return templates.TemplateResponse(request, name, {"pending_approvals": pending, **ctx})


@app.on_event("startup")
def startup():
    db.wait_for_db()
    db.migrate()


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db.tx() as conn:
        imports = conn.execute(
            """SELECT id, platform, source, file_name, started_at, finished_at, messages_new, messages_updated,
                      messages_seen, chats_skipped, status, error FROM imports ORDER BY id DESC LIMIT 15""").fetchall()
        q = conn.execute(
            """SELECT queue, status, count(*) FROM jobs WHERE status <> 'done' OR finished_at > now() - interval '1 day'
               GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
        failed = conn.execute(
            "SELECT id, type, scope, attempts, last_error FROM jobs WHERE status = 'failed' ORDER BY id DESC LIMIT 20"
        ).fetchall()
        counts = conn.execute(
            """SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM chats WHERE skipped_reason IS NULL),
                      (SELECT count(*) FROM chats WHERE skipped_reason IS NOT NULL),
                      (SELECT count(*) FROM persons WHERE tracked), (SELECT count(*) FROM sessions),
                      (SELECT count(*) FROM findings WHERE superseded_by IS NULL)""").fetchone()
    return render(request, "home.html", imports=imports, queues=q, failed=failed, counts=counts)


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: int):
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'pending', attempts = 0, run_after = now() WHERE id = %s", (job_id,))
    return RedirectResponse("/", status_code=303)


@app.post("/import")
async def upload(file: UploadFile):
    """Save an uploaded export (result.json, or a .zip of a JSON or HTML export) into the inbox."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    inbox.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", file.filename or "result.json")
    suffix = Path(name).suffix.lower()
    if suffix not in (".json", ".zip"):
        return RedirectResponse("/?upload_error=type", status_code=303)
    tmp = inbox / f".upload-{datetime.now():%Y%m%d%H%M%S}.part"
    with open(tmp, "wb") as f:
        shutil.copyfileobj(file.file, f, 1 << 20)
    if suffix == ".zip" and not zipfile.is_zipfile(tmp):
        tmp.unlink()
        return RedirectResponse("/?upload_error=zip", status_code=303)
    tmp.rename(inbox / f"{datetime.now():%Y%m%d-%H%M%S}-{name}")
    return RedirectResponse("/?uploaded=1", status_code=303)


# ---------------------------------------------------------------- telegram

def _telegram_redirect(msg: str | None = None, error: str | None = None) -> RedirectResponse:
    from urllib.parse import urlencode
    q = {k: v for k, v in (("msg", msg), ("error", error)) if v}
    return RedirectResponse("/telegram" + (f"?{urlencode(q)}" if q else ""), status_code=303)


@app.get("/telegram", response_class=HTMLResponse)
def telegram_page(request: Request, msg: str | None = None, error: str | None = None):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        store = tg.DbStore(conn)
        account = store.load()
        step = tg.state(store)
        dialogs = conn.execute(
            """SELECT d.platform_chat_id, d.kind, d.title, d.member_count, d.last_message_at, d.include, d.exclude,
                      d.first_seen_at > now() - interval '7 days' AS new,
                      (SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                        WHERE ch.platform = 'telegram' AND ch.platform_chat_id = d.platform_chat_id) AS stored
               FROM telegram_dialogs d ORDER BY d.last_message_at DESC NULLS LAST""").fetchall()
        pulls = conn.execute(
            """SELECT id, started_at, finished_at, status, messages_new, error FROM imports
               WHERE source = 'api' ORDER BY id DESC LIMIT 5""").fetchall()
        requested = cfg.get_state(conn, "telegram_pull_requested_at")
        started = cfg.get_state(conn, "telegram_pull_started_for")
    return render(request, "telegram.html", step=step, account=account, dialogs=dialogs, pulls=pulls,
                  creds=tg.api_credentials() is not None, mode=c.get("import.platforms.telegram.selection") or "all",
                  nightly=bool(c.get("import.platforms.telegram.api_pull")), schedule=c.get("import.schedule"),
                  group_limit=c.get("filters.group_size_limit"), pull_waiting=bool(requested and requested != started),
                  msg=msg, error=error)


async def _telegram_call(fn, *args) -> tuple[object, str | None]:
    """Run one Telegram action in a transaction that commits even when the action fails, so state it
    saved on the way (an expired code clears the pending login) is kept."""
    with db.tx() as conn:
        try:
            return await fn(conn, *args), None
        except tg.LoginError as e:
            return None, str(e)
        except Exception as e:  # anything unexpected from Telegram: say what, not the request's details
            log.exception("Telegram action failed")
            return None, f"Telegram returned an error: {type(e).__name__}"


async def _telegram_step(fn, *args, done: str | None = None):
    step, error = await _telegram_call(lambda conn, *a: fn(tg.DbStore(conn), tg.telethon_client, *a), *args)
    return _telegram_redirect(msg=done if step == "logged_in" else None, error=error)


@app.post("/telegram/login/phone")
async def telegram_phone(phone: str = Form(...)):
    return await _telegram_step(tg.start_login, phone)


@app.post("/telegram/login/code")
async def telegram_code(code: str = Form(...)):
    return await _telegram_step(tg.submit_code, code, done="Logged in. Refresh the chat list to choose what to pull.")


@app.post("/telegram/login/password")
async def telegram_password(password: str = Form(...)):
    return await _telegram_step(tg.submit_password, password,
                                done="Logged in. Refresh the chat list to choose what to pull.")


@app.post("/telegram/login/cancel")
def telegram_cancel():
    with db.tx() as conn:
        tg.cancel(tg.DbStore(conn))
    return _telegram_redirect()


@app.post("/telegram/logout")
async def telegram_logout():
    _, error = await _telegram_call(lambda conn: tg.logout(tg.DbStore(conn), tg.telethon_client))
    return _telegram_redirect(msg=None if error else "Logged out. The session is gone from Telegram's device list too.",
                              error=error)


@app.post("/telegram/dialogs/refresh")
async def telegram_refresh():
    n, error = await _telegram_call(lambda conn: tg.refresh_dialogs(conn, tg.telethon_client))
    return _telegram_redirect(msg=None if error else f"Found {n} chats.", error=error)


@app.post("/telegram/selection")
async def telegram_selection(request: Request):
    form = await request.form()
    mode = str(form.get("mode") or "all")
    if mode not in tg.SELECTION_MODES:
        return _telegram_redirect(error="unknown selection mode")
    include = {str(x) for x in form.getlist("include")}
    exclude = {str(x) for x in form.getlist("exclude")}
    shown = {str(x) for x in form.getlist("shown")}
    with db.tx() as conn:
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", mode)
        cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", form.get("nightly") == "on")
        for pid in shown:  # both lists are kept, whichever mode is on
            conn.execute("UPDATE telegram_dialogs SET include = %s, exclude = %s WHERE platform_chat_id = %s",
                         (pid in include, pid in exclude, pid))
    return _telegram_redirect(msg="Saved.")


@app.post("/telegram/pull")
def telegram_pull():
    with db.tx() as conn:
        if not tg.DbStore(conn).load().get("session_enc"):
            return _telegram_redirect(error="log in to Telegram first")
        cfg.set_state(conn, "telegram_pull_requested_at", datetime.now().isoformat(timespec="seconds"))
    return _telegram_redirect(msg="Pull queued: the importer starts it within a minute.")


# ---------------------------------------------------------------- people

@app.get("/people", response_class=HTMLResponse)
def people(request: Request, q: str = "", show: str = "direct"):
    with db.tx() as conn:
        me = db.me_person_id(conn)
        rows = conn.execute(
            """SELECT p.id, p.display_name, p.tracked, p.excluded, p.nicknames,
                      count(m.id) FILTER (WHERE ch.kind = 'direct') AS direct_msgs,
                      max(m.sent_at) AS last, bool_or(ch.kind = 'direct') AS has_direct
               FROM persons p
               LEFT JOIN chats ch ON ch.counterpart_person_id = p.id
               LEFT JOIN messages m ON m.chat_id = ch.id
               WHERE p.id <> coalesce(%s, 0) AND p.display_name ILIKE %s
               GROUP BY p.id ORDER BY direct_msgs DESC NULLS LAST, p.display_name""",
            (me, f"%{q}%")).fetchall()
        if show == "direct":
            rows = [r for r in rows if r[7]]
    return render(request, "people.html", people=rows, q=q, show=show)


@app.post("/people/{pid}/toggle", response_class=HTMLResponse)
def toggle_person(request: Request, pid: int, field: str = Form(...)):
    if field not in ("tracked", "excluded"):
        return HTMLResponse("bad field", status_code=400)
    with db.tx() as conn:
        new = conn.execute(f"UPDATE persons SET {field} = NOT {field} WHERE id = %s RETURNING {field}",
                           (pid,)).fetchone()[0]
        if field == "tracked" and new:
            jobs.enqueue(conn, "track_changed", {"person_id": pid}, priority=15)
        if field == "excluded" and new:
            conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (pid,))
        jobs.enqueue(conn, "rollups", {}, priority=30)
        row = conn.execute("SELECT tracked, excluded FROM persons WHERE id = %s", (pid,)).fetchone()
    return templates.TemplateResponse(request, "_person_flags.html", {"pid": pid, "tracked": row[0], "excluded": row[1]})


@app.post("/people/{pid}/nicknames")
def set_nicknames(pid: int, nicknames: str = Form("")):
    names = [n.strip() for n in nicknames.split(",") if n.strip()]
    with db.tx() as conn:
        conn.execute("UPDATE persons SET nicknames = %s WHERE id = %s", (names, pid))
    return RedirectResponse("/people", status_code=303)


@app.post("/people/{pid}/forget")
def forget(pid: int, confirm: str = Form("")):
    if confirm != "forget":
        return RedirectResponse("/people?error=type+forget+to+confirm", status_code=303)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if pid == db.me_person_id(conn):
            return RedirectResponse("/people?error=cannot+forget+yourself", status_code=303)
        conn.execute("DELETE FROM message_scores WHERE message_id IN (SELECT id FROM messages WHERE sender_person_id = %s)", (pid,))
        conn.execute("UPDATE messages SET body = NULL, word_count = 0 WHERE sender_person_id = %s", (pid,))
        conn.execute("DELETE FROM findings WHERE person_id = %s", (pid,))
        conn.execute("DELETE FROM metric_rollups WHERE person_id = %s", (pid,))
        conn.execute("DELETE FROM metric_rollups_history WHERE person_id = %s", (pid,))
        conn.execute("DELETE FROM pseudonyms WHERE person_id = %s", (pid,))
        conn.execute("DELETE FROM handles WHERE person_id = %s", (pid,))
        conn.execute("""UPDATE persons SET display_name = 'Forgotten person', nicknames = '{}', notes = NULL,
                        tracked = false, excluded = true WHERE id = %s""", (pid,))
        jobs.enqueue(conn, "rollups", {}, priority=30)
    try:
        push.forget_person(c, pid)
    except Exception as e:
        log.warning("could not delete VictoriaMetrics series: %s", e)
    return RedirectResponse("/people", status_code=303)


# ---------------------------------------------------------------- chats

@app.get("/chats", response_class=HTMLResponse)
def chats(request: Request):
    with db.tx() as conn:
        rows = conn.execute(
            """SELECT ch.id, ch.platform, ch.kind, ch.title, ch.member_count, ch.member_count_source,
                      ch.size_confirm_needed, ch.excluded, ch.skipped_reason,
                      (SELECT count(*) FROM messages m WHERE m.chat_id = ch.id)
               FROM chats ch ORDER BY ch.skipped_reason NULLS FIRST, ch.kind, ch.title""").fetchall()
        limit = cfg.Config.load(conn).get("filters.group_size_limit")
    return render(request, "chats.html", chats=rows, limit=limit)


@app.post("/chats/{chat_id}/exclude")
def exclude_chat(chat_id: int):
    with db.tx() as conn:
        conn.execute("""UPDATE chats SET excluded = NOT excluded,
                        skipped_reason = CASE WHEN excluded THEN NULL ELSE 'excluded' END WHERE id = %s""", (chat_id,))
        jobs.enqueue(conn, "rollups", {}, priority=30)
    return RedirectResponse("/chats", status_code=303)


@app.post("/chats/{chat_id}/confirm-size")
def confirm_size(chat_id: int, members: int = Form(...)):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        limit = int(c.get("filters.group_size_limit") or 50)
        conn.execute(
            """UPDATE chats SET member_count = %s, member_count_source = 'confirmed', size_confirm_needed = false,
                      skipped_reason = CASE WHEN %s > %s THEN 'group_size>' || %s ELSE skipped_reason END
               WHERE id = %s""", (members, members, limit, limit, chat_id))
        jobs.enqueue(conn, "rollups", {}, priority=30)
    return RedirectResponse("/chats", status_code=303)


# ---------------------------------------------------------------- settings

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: int = 0):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        sources = dict(conn.execute("SELECT key, source FROM settings").fetchall())
        approved = outbound.approved_types(conn)
        used = outbound.month_tokens(conn)
    keys = sorted(cfg.UI_KEYS)
    values = {k: c.get(k) for k in keys}
    return render(request, "settings.html", keys=keys, values=values, sources=sources, saved=saved,
                  approved=approved, job_types=cfg.JOB_TYPES_WITH_ROUTE, used=used)


@app.post("/settings")
async def save_settings(request: Request):
    form = await request.form()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        for key in cfg.UI_KEYS:
            current = c.get(key)
            if isinstance(current, bool):
                val = form.get(key) == "on"
            elif key not in form:
                continue
            else:
                raw = str(form.get(key)).strip()
                if isinstance(current, list):
                    val = [x.strip() for x in raw.split(",") if x.strip()]
                elif isinstance(current, int) and not isinstance(current, bool):
                    val = int(raw)
                elif isinstance(current, float):
                    val = float(raw)
                elif raw in ("", "null", "None") and key == "filters.history_from":
                    val = None
                else:
                    val = raw
                if key.startswith("analysis.routes.") and val not in ("local", "claude"):
                    continue
                if key == "analysis.claude.require_preview" and val not in ("always", "per_job_type", "never"):
                    continue
                if key == "import.platforms.telegram.selection" and val not in tg.SELECTION_MODES:
                    continue
                if key == "me.telegram_user_id":
                    if not str(val).isdigit() and val not in ("", None):
                        continue
                    val = int(val) if val else None
            if val != current:
                cfg.set_ui_setting(conn, key, val)
        jobs.enqueue(conn, "rollups", {}, priority=30)
    return RedirectResponse("/settings?saved=1", status_code=303)


@app.post("/settings/revoke/{job_type}")
def revoke(job_type: str):
    with db.tx() as conn:
        outbound.revoke_type(conn, job_type)
    return RedirectResponse("/settings", status_code=303)


# ---------------------------------------------------------------- approvals

@app.get("/approvals", response_class=HTMLResponse)
def approvals(request: Request):
    with db.tx() as conn:
        rows = conn.execute(
            """SELECT id, job_id, job_type, destination, payload, replacements, created_at FROM outbound_pending
               WHERE status = 'pending' ORDER BY id""").fetchall()
    return render(request, "approvals.html", rows=rows)


@app.post("/approvals/{pid}")
def decide(pid: int, action: str = Form(...)):
    with db.tx() as conn:
        row = conn.execute("SELECT job_id, job_type FROM outbound_pending WHERE id = %s", (pid,)).fetchone()
        if not row:
            return RedirectResponse("/approvals", status_code=303)
        job_id, job_type = row
        if action in ("approve", "approve_type"):
            conn.execute("UPDATE outbound_pending SET status = 'approved', decided_at = now() WHERE id = %s", (pid,))
            if action == "approve_type":
                outbound.approve_type(conn, job_type)
                # the other payloads of this type that were waiting go too
                held = [r[0] for r in conn.execute(
                    """UPDATE outbound_pending SET status = 'approved_by_type', decided_at = now()
                       WHERE job_type = %s AND status = 'pending' RETURNING job_id""", (job_type,))]
                if held:
                    conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                                    WHERE id = ANY(%s) AND status = 'awaiting_approval'""", (held,))
            conn.execute("UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0 WHERE id = %s", (job_id,))
        elif action == "reject":
            conn.execute("UPDATE outbound_pending SET status = 'rejected', decided_at = now() WHERE id = %s", (pid,))
            conn.execute("UPDATE jobs SET status = 'failed', last_error = 'payload rejected by you' WHERE id = %s",
                         (job_id,))
    return RedirectResponse("/approvals", status_code=303)


# ---------------------------------------------------------------- outbound log and annotations

@app.get("/outbound", response_class=HTMLResponse)
def outbound_log(request: Request):
    with db.tx() as conn:
        rows = conn.execute(
            """SELECT at, destination, purpose, job_id, payload_hash, token_count, replacements, approved_by,
                      preview_shown FROM outbound_log ORDER BY id DESC LIMIT 200""").fetchall()
    return render(request, "outbound.html", rows=rows)


@app.get("/annotations", response_class=HTMLResponse)
def annotations(request: Request):
    with db.tx() as conn:
        rows = conn.execute(
            """SELECT a.id, a.at, a.kind, a.text, p.display_name FROM annotations a
               LEFT JOIN persons p ON p.id = a.person_id WHERE a.kind = 'life_event' ORDER BY a.at DESC""").fetchall()
        people = conn.execute("SELECT id, display_name FROM persons WHERE tracked ORDER BY display_name").fetchall()
    return render(request, "annotations.html", rows=rows, people=people)


@app.post("/annotations")
def add_annotation(at: str = Form(...), text: str = Form(...), person_id: str = Form("")):
    with db.tx() as conn:
        conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', %s)",
                     (at, int(person_id) if person_id else None, text[:500]))
    return RedirectResponse("/annotations", status_code=303)


@app.post("/annotations/{aid}/delete")
def delete_annotation(aid: int):
    with db.tx() as conn:
        conn.execute("DELETE FROM annotations WHERE id = %s AND kind = 'life_event'", (aid,))
    return RedirectResponse("/annotations", status_code=303)


@app.get("/preview", response_class=HTMLResponse)
def preview(request: Request, text: str = ""):
    """Try the anonymiser on any text: shows what would be sent, with replacements highlighted."""
    result, reps = None, []
    if text:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            clean = Anonymiser(conn, c).pseudonymise(text, purpose="preview", sweep=False)
            result, reps = clean.payload, clean.replacements
    return render(request, "preview.html", text=text, result=result, reps=reps)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("API_PORT", "8080")), log_level="info")
