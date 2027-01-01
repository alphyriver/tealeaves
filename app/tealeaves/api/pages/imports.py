"""Import: uploads, the import history, and the Telegram login and pull."""
from __future__ import annotations

import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlencode

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import auth, chats as chat_store, config as cfg, db, logs, not_me, own_accounts, runs, schedules, telegram_account as tg, who_sent
from ...metrics import push
from ...privacy import id_key
from .. import import_report, overview, settings_page
from .shared import _page_of, _paged, render
from .status import _day_and_time, _problems

log = logging.getLogger(__name__)
router = APIRouter()

CHATS_IMPORTS = 6  # rows of the imports table on Chats (#222); the rest are on /import/history
IMPORT_SHOWS = {"all": "", "pulls": "WHERE i.source = 'api'", "uploads": "WHERE i.source <> 'api'"}


def _imports(conn, limit: int, offset: int = 0, show: str = "all", iid: int | None = None) -> list[dict]:
    """Imports newest first, as dicts, or only iid. A running import carries what it has stored so far (its own totals are
    written only when it ends) and, for a Telegram pull, the name of the chat it is on."""
    cur = conn.execute(
        f"""SELECT i.id, i.source, i.file_name, i.started_at, i.finished_at, i.messages_new, i.messages_updated,
                   i.messages_seen, i.report, i.chats_skipped, i.status, i.error, i.started_by, i.chats_total, i.chats_done, d.title AS chat, i.current_chat AS current,
                   CASE WHEN i.status = 'running' OR %(iid)s::bigint IS NOT NULL
                        THEN (SELECT count(*) FROM messages m WHERE m.import_id = i.id) END AS arrived
            FROM imports i LEFT JOIN telegram_dialogs d ON d.platform_chat_id = i.current_chat
            {IMPORT_SHOWS[show] if iid is None else "WHERE i.id = %(iid)s"}
            ORDER BY i.id DESC LIMIT %(limit)s OFFSET %(offset)s""", {"limit": limit, "offset": offset, "iid": iid})
    names = [c.name for c in cur.description]
    tz = cfg.tz(cfg.Config.load(conn))
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    for r in rows:  # shown in the configured timezone, not the database's
        for key in ("started_at", "finished_at"):
            r[key] = r[key] and r[key].astimezone(tz)
    return rows


def _pull_waiting(conn) -> bool:
    """Whether a pull was asked for that the importer hasn't started yet."""
    requested = cfg.get_state(conn, "telegram_pull_requested_at")
    return bool(requested and requested != cfg.get_state(conn, "telegram_pull_started_for"))


@router.get("/import/history", response_class=HTMLResponse)
def import_history(request: Request, show: str = "all"):
    """Every import and Telegram pull; show narrows it to pulls or uploads."""
    if show not in IMPORT_SHOWS:
        show = "all"
    with db.tx() as conn:
        paged = _paged(request, conn.execute(f"SELECT count(*) FROM imports i {IMPORT_SHOWS[show]}").fetchone()[0])
        rows = _imports(conn, paged["size"], paged["offset"], show)
        last_pull = conn.execute("SELECT max(id) FROM imports WHERE source = 'api'").fetchone()[0]
        pull_waiting = _pull_waiting(conn)
    return render(request, "import_history.html", imports=rows, paged=paged, show=show,
                  last_pull=last_pull, pull_waiting=pull_waiting)


@router.get("/import/history/{iid}", response_class=HTMLResponse)
def one_import(request: Request, iid: int):
    """One import (#404): what it read, added and skipped, and why, as it was counted when it ended."""
    with db.tx() as conn:
        found = _imports(conn, 1, iid=iid)
        if not found:
            return RedirectResponse("/import/history", status_code=303)
        i = found[0]
        r = import_report.view(conn, i["report"], cfg.tz(cfg.Config.load(conn)), i["source"] == "api")
        asked = import_report.asked(conn, i["report"])
        added = import_report.chats_of(conn, iid) if asked and asked["answer"] == "no" and not asked["in_group"] else None
    return render(request, "import_one.html", i=i, r=r, asked=asked, added=added, took=runs.took(i["started_at"], i["finished_at"]),
                  stopped=(i["error"] or "").startswith("interrupted"), rows=import_report.SAME_NAME_ROWS,
                  already=max(0, i["messages_seen"] - i["messages_new"] - i["messages_updated"]))


@router.get("/import/whose/{handle}", response_class=HTMLResponse)
def whose_export(request: Request, handle: int):
    """The question whether a sender is you (#550) on a page of its own, with what a yes joins and what goes with it."""
    with db.tx() as conn:
        q, iid = own_accounts.question(conn, handle), own_accounts.import_of(conn, handle)
    if q is None or q["answer"] == "yes":
        return RedirectResponse(f"/import/history/{iid}" if iid else "/import", status_code=303)
    return render(request, "import_whose.html", q=q, iid=iid)


@router.post("/import/whose/{handle}")
def whose_export_is(handle: int, answer: str = Form(""), shown: str = Form("")):
    """Your answer. A yes that takes more than this export's messages along is asked once more, on the page that says what,
    and again when that has changed since the page was opened (shown)."""
    joined, page = None, f"/import/whose/{handle}"
    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            q, iid = own_accounts.question(conn, handle), own_accounts.import_of(conn, handle)
            back = f"/import/history/{iid}" if iid else "/import"
            if q is None or q["answer"] == "yes" or answer not in ("yes", "no"):
                return RedirectResponse(back, status_code=303)
            if answer == "yes":
                joined = own_accounts.say_yes(conn, c, handle, shown)
            else:
                own_accounts.say_no(conn, handle)
    except own_accounts.Changed:  # the page says it as it is now
        return RedirectResponse(page + ("?changed=1" if shown else ""), status_code=303)
    except chat_store.Busy:
        return RedirectResponse(f"{page}?{urlencode({'error': own_accounts.BUSY})}", status_code=303)
    left = push.forget_people(c, [joined["gone"]], "that person's old figures") if joined else ""
    return RedirectResponse(back + (f"?{urlencode({'msg': left.strip()})}" if left else ""), status_code=303)


@router.get("/import/history/{iid}/names", response_class=HTMLResponse)
def import_names(request: Request, iid: int):
    """Everyone an import added who has the name of someone else (#404)."""
    with db.tx() as conn:
        found = _imports(conn, 1, iid=iid)
        r = import_report.view(conn, found[0]["report"], cfg.tz(cfg.Config.load(conn))) if found else None
    if not r or not r["same_name"]:
        return RedirectResponse(f"/import/history/{found[0]['id']}" if found else "/import/history", status_code=303)
    return render(request, "import_names.html", i=found[0], p=_page_of(request, r["same_name"]))


@router.get("/import", response_class=HTMLResponse)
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
        found = _problems(conn, tz)
        paused, unread = [p for p in found if p["kind"] in ("signed_out", "flood")], [p for p in found if p["kind"] in ("unread", "forgotten")]
        pull_waiting = _pull_waiting(conn)
        asked, doubted = own_accounts.open_questions(conn), not_me.in_doubt(conn, c)
    nightly, next_pull = bool(c.get("import.platforms.telegram.api_pull")), schedules.next_pull(c, now)
    return render(request, "import.html", creds=tg.api_credentials() is not None, keys=tg.api_keys(), step=step,
                  account=account,
                  running=running, pulled=pulled, nightly=nightly, daily=settings_page.daily_time(schedules.pull_schedule(c)),
                  schedule=schedules.pull_schedule(c), next_pull=next_pull and schedules.when(next_pull, now), picked=picked, listed=listed, paused=paused, unread=unread,
                  new_chats=new_chats, asked=asked, doubted=doubted, pull_waiting=pull_waiting, tz=tz, msg=msg, error=error)


def _own_name_learned(conn, path: Path, suffix: str) -> bool:
    """Keep your name from an uploaded export that was imported before, as an import before 0.13.0 didn't (#588). Whether
    any of it is new. Only the start of its result.json is read."""
    from ...importers import export_archive, telegram_desktop
    from ...privacy import own_names

    if suffix == ".zip":
        info = export_archive.read_json(path, telegram_desktop.account_information)
    else:
        with open(path, "rb") as f:
            info = telegram_desktop.account_information(f)
    return own_names.keep_from_known_export(conn, info, wait_s=chat_store.PAGE_WAITS_S)


@router.post("/import")
def upload(file: UploadFile):  # in a thread: it can wait for an import that holds the names
    """Save an uploaded export (result.json, a .zip of a JSON or HTML export, or one messages.html) into the
    inbox, after checking that it is a Telegram export that hasn't been imported already. One that has been still says what you are called."""
    from ...importers import inbox as inbox_files, upload_check

    with db.tx() as conn:
        c = cfg.Config.load(conn)
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    inbox.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", file.filename or "result.json")
    suffix = Path(name).suffix.lower()
    if suffix not in (".json", ".zip", ".html"):
        return RedirectResponse("/import?upload_error=not_export#upload", status_code=303)
    with inbox_files.uploading(inbox) as (tmp, f):  # deleted at the end, unless it was put in the inbox
        shutil.copyfileobj(file.file, f, 1 << 20)
        inbox_files.written(f)
        try:
            with db.tx() as conn:
                verdict, when = upload_check.check(conn, tmp, suffix)
                learned = verdict == "duplicate" and _own_name_learned(conn, tmp, suffix)
                again = verdict == "duplicate" and who_sent.any_unknown(conn)  # it can say who sent your older messages (#550)
        except chat_store.Busy:
            verdict, again = "busy", False
        if verdict == "ok" or again:
            inbox_files.put(inbox, tmp, f, name)
    if again:
        return RedirectResponse("/import?read_again=1#upload", status_code=303)
    if verdict == "duplicate":
        day = when.astimezone(cfg.tz(c)).strftime("%-d %b %Y") if when else ""
        return RedirectResponse(f"/import?duplicate={quote_plus(day)}{'&own_name=1' if learned else ''}#upload", status_code=303)
    if verdict != "ok":
        return RedirectResponse(f"/import?upload_error={verdict}#upload", status_code=303)
    return RedirectResponse("/import?uploaded=1#upload", status_code=303)


def _telegram_redirect(msg: str | None = None, error: str | None = None) -> RedirectResponse:
    """Back to the Telegram section of Import, with what happened."""
    q = {k: v for k, v in (("msg", msg), ("error", error)) if v}
    return RedirectResponse("/import" + (f"?{urlencode(q)}" if q else ""), status_code=303)


@router.post("/import/nightly")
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


@router.post("/import/login/phone")
async def telegram_phone(phone: str = Form(...)):
    if wait := _telegram_wait("phone"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.start_login, phone)


@router.post("/import/login/code")
async def telegram_code(code: str = Form(...)):
    if wait := _telegram_wait("answer"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.submit_code, code, done="Connected. Get your chat list, then choose what to pull.")


@router.post("/import/login/password")
async def telegram_password(password: str = Form(...)):
    if wait := _telegram_wait("answer"):
        return _telegram_redirect(error=wait)
    return await _telegram_step(tg.submit_password, password,
                                done="Connected. Get your chat list, then choose what to pull.")


@router.post("/import/login/cancel")
def telegram_cancel():
    with db.tx() as conn:
        tg.cancel(tg.DbStore(conn))
    return _telegram_redirect()


@router.post("/import/logout")
async def telegram_logout():
    _, error = await _telegram_call(lambda conn: tg.logout(tg.DbStore(conn), tg.telethon_client))
    return _telegram_redirect(msg=None if error else "Disconnected. The session is gone from Telegram's device list too.",
                              error=error)


@router.post("/import/dialogs/refresh")
async def telegram_refresh():
    n, error = await _telegram_call(lambda conn: tg.refresh_dialogs(conn, tg.telethon_client))
    if error:
        return _telegram_redirect(error=error)
    return RedirectResponse("/chats?msg=" + quote_plus(f"Telegram lists {n:,} chat{'s' if n != 1 else ''}. Choose which "
                                                       "to pull."), status_code=303)


@router.post("/import/pull")
def telegram_pull():
    with db.tx() as conn:
        if not tg.DbStore(conn).load().get("session_enc"):
            return _telegram_redirect(error="Log in to Telegram first.")
        from ...importer_service import request_pull
        request_pull(conn, "pull_now")
        waits = cfg.Config.load(conn).unread or id_key.for_pages(conn)
    return _telegram_redirect(msg="Pull queued: the importer starts it " + (
        "once what the notice above says is done." if waits else "within a minute."))


@router.post("/import/resume")
def resume_pull():
    """Resume, from the Chats page, a Telegram pull that stopped midway: a new pull carries on from the last
    message each chat stored."""
    with db.tx() as conn:
        if not tg.DbStore(conn).load().get("session_enc"):
            return _telegram_redirect(error="Log in to Telegram first.")
        from ...importer_service import request_pull
        request_pull(conn, "resume")
    return RedirectResponse("/chats#imports", status_code=303)


def _last_pull(conn, tz) -> dict | None:
    """The last pull that finished: when, in words, how many messages it brought and from how many chats."""
    row = conn.execute("""SELECT finished_at, messages_new, chats_total FROM imports WHERE source = 'api' AND status = 'done'
                            AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
    return row and {"when": _day_and_time(row[0].astimezone(tz), datetime.now(tz)), "new": row[1] or 0, "chats": row[2]}
