"""The Chats list and each chat's page."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated
from urllib.parse import quote_plus, urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import ask as ask_store, chat_accounts, chats as chat_store, config as cfg, db, jobs, leftovers, model_errors, photos, readiness, search_index, telegram_account as tg
from ...metrics import push
from ...privacy import gate
from .. import chats_page, demo_off
from .imports import CHATS_IMPORTS, _imports, _last_pull, _pull_waiting
from .shared import _go, _int_or_none, _page_of, _paged, render, RowsOf, templates

router = APIRouter()


def _recent_imports(conn) -> dict:
    """The latest imports and pulls for the section on Chats, and whether a pull is waiting to start."""
    return {"imports": _imports(conn, limit=CHATS_IMPORTS),
            "imports_total": conn.execute("SELECT count(*) FROM imports").fetchone()[0],
            "last_pull": conn.execute("SELECT max(id) FROM imports WHERE source = 'api'").fetchone()[0],
            "pull_waiting": _pull_waiting(conn)}


@router.get("/chats/imports", response_class=HTMLResponse)
def chats_imports(request: Request):
    """The imports section of Chats on its own, which it asks for while a pull runs."""
    with db.tx() as conn:
        recent = _recent_imports(conn)
    return templates.TemplateResponse(request, "_chats_imports.html", recent)


KEPT_PEOPLE = "FROM persons WHERE excluded OR forgotten_at IS NOT NULL"


def _kept_people(conn, tz, limit: int, offset: int) -> list[dict]:
    """Some of the people you kept out or forgot, the forgotten first."""
    return [{"id": pid, "name": name, "forgotten": at.astimezone(tz) if at else None} for pid, name, at in conn.execute(
        f"""SELECT id, display_name, forgotten_at {KEPT_PEOPLE}
            ORDER BY forgotten_at DESC NULLS LAST, display_name, id LIMIT %s OFFSET %s""", (limit, offset))]


@router.get("/chats", response_class=HTMLResponse)
def chats(request: Request, q: str = "", show: str = "all", done: str = "", at: str = "",
          n: int | None = None, out: int = 0, fixed: int = 0, lost: int = 0):
    """The one list of chats (#223): how far each is stored and whether it is pulled, with new chats
    asked about first and the latest imports last. ?done=<choice>&at=<row> says what a change to one chat did, and
    ?done=<choice>&n=<how many> what the bar did to the chats selected (#343)."""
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
        paged = _page_of(request, chats_page.narrow(rows, show, q, keep=at if done else ""))
        pictures = photos.shown(conn, c, [r["person"] for r in paged["rows"] if r["person"]])
        out_total = conn.execute(f"SELECT count(*) {KEPT_PEOPLE}").fetchone()[0] if show == "out" else 0
        people_paged = _paged(request, out_total, "people_page")
        people = _kept_people(conn, tz, people_paged["size"], people_paged["offset"]) if out_total else []
        connected = tg.state(tg.DbStore(conn)) == "logged_in"
        last_pull = _last_pull(conn, tz)
    now = datetime.now(tz)
    for r in paged["rows"]:
        r["when"] = chats_page.latest(r["last"], now)
        if r["key"] == at and done == "night":
            r["note"] = ""  # just said, and another line under the name would move the rows below
    asked = [r for r in rows if r["pid"] in waiting and r["pull"] == "no"]
    return render(request, "chats.html", rows=paged["rows"], paged=paged, q=q, show=show,
                  place={"q": q, "show": show if show != "all" else "", **paged["keep"], **people_paged["keep"]},
                  shows=chats_page.shows(nightly), pulled_when=chats_page.pulled_when(nightly),
                  counts={k: len(chats_page.narrow(rows, k, "")) for k in chats_page.SHOWS},
                  can_pull=sum(1 for r in chats_page.narrow(rows, show, q) if r["pullable"] and r["pull"] in ("night", "no")),
                  asked=asked, listed=any(r["pullable"] for r in rows), pulled=last_pull, connected=connected, nightly=nightly,
                  creds=tg.api_credentials() is not None, answer=tg.policy(mode), limit=limit, pictures=pictures,
                  said=chats_page.said(next((r for r in rows if r["key"] == at), None), done, nightly),
                  said_many=chats_page.said_many(done, n, nightly, out, fixed, lost)
                  if n is not None and done in chats_page.CHOICES else None,
                  people=people, people_paged=people_paged, **recent)


def _came_from(rows_of: RowsOf, q: str = Form(""), show: str = Form(""), people_page: str = Form("")) -> dict:
    """Where on Chats a form was: the search, the filter and the rows, as kept() in _chat_pull.html writes them."""
    return {"q": q.strip(), "show": show if show in chats_page.SHOWS[1:] else "", **rows_of,
            "people_page": _int_or_none(people_page)}


CameFrom = Annotated[dict, Depends(_came_from)]


def _chats_back(place: dict | None = None, anchor: str = "", **more) -> RedirectResponse:
    """Back to Chats, to the place a form came from."""
    keep = {k: v for k, v in {**(place or {}), **more}.items() if v or v == 0}
    return RedirectResponse("/chats" + (f"?{urlencode(keep)}" if keep else "") + (f"#{anchor}" if anchor else ""),
                            status_code=303)


def _choose(conn, c, choice: str, chat_id: int | None, pid: str | None) -> bool:
    """Set what happens to one chat from now on: pulled, not pulled, kept out or included again. False if it isn't
    there."""
    row = conn.execute(
        """SELECT id, platform, platform_chat_id, excluded, skipped_reason FROM chats
           WHERE deleted_at IS NULL AND id = coalesce(%s, telegram_listed_chat(%s))""", (chat_id, pid)).fetchone()
    if row is None and (pid is None or choice == "in"):
        return False
    if row:
        pid = chat_accounts.telegram_id(row[2]) if row[1] == "telegram" else None
        if pid is not None and chat_accounts.listed(conn, pid) not in (row[0], None):
            pid = None  # another account's chat: the switch in Telegram's list isn't about it
        if choice == "out":
            if not chat_store.keep_out(conn, row[0]):
                return False
        elif row[3]:
            chat_store.let_in(conn, row[0])
    elif choice == "out":
        made = chat_store.keep_out_unstored(conn, pid)
        if made is None or not chat_store.keep_out(conn, made):
            return False
    if pid is not None and choice != "in":  # including a chat again leaves its switch as it was
        found = conn.execute("SELECT 1 FROM telegram_dialogs WHERE platform_chat_id = %s", (pid,)).fetchone()
        if found:
            tg.set_pull(conn, [pid], choice == "night", c.get("import.platforms.telegram.selection") or "ask")
        elif row is None:
            return False
    return True


def _choose_picked(conn, c, choice: str, keys: list[str]) -> dict:
    """The same for every chat selected (#343), by its row's key. Returns how many are as asked now, and how many were
    left as they are: kept out, not in Telegram's list, or gone."""
    rows = chats_page.rows(conn, c, cfg.tz(c))
    # A chat selected before anything was stored from it is found by its Telegram id still.
    by_key = {f"t{r['pid']}": r for r in rows if r["pullable"]} | {r["key"]: r for r in rows}
    found = [by_key[k] for k in set(keys) if k in by_key and by_key[k]["pick"]]
    done, lost = found, len(set(keys)) - len(found)
    out = [r for r in found if r["pull"] == "out"]
    if choice == "night":
        done = [r for r in found if r["switch"]]
    elif choice == "in":
        chat_store.let_in_all(conn, [r["id"] for r in out])
    elif choice == "out":
        # First those without a row, as an import that is storing one of them for the first time is waited for
        ids = {r["key"]: r["id"] for r in found if r["id"] is not None}
        for r in sorted((r for r in found if r["id"] is None), key=lambda r: r["pid"]):
            ids[r["key"]] = chat_store.keep_out_unstored(conn, r["pid"])
        now_out = set(chat_store.keep_out_all(conn, [i for i in ids.values() if i is not None]))
        done = [r for r in found if ids[r["key"]] in now_out]
        lost += len(found) - len(done)
        found = done
    if choice != "in":
        tg.set_pull(conn, [r["pid"] for r in done if r["pullable"]], choice == "night",
                    c.get("import.platforms.telegram.selection") or "ask")
    kept = len(out) if choice == "night" else 0
    return {"n": len(done), "out": kept, "fixed": len(found) - len(done) - kept, "lost": lost}


@router.post("/chats/pulling")
def chats_pulling(request: Request, pull: str = Form(""), chat: str = Form(""), pid: str = Form(""), which: str = Form(""),
                  id: list[str] = Form([]), back: str = Form(""), *, place: CameFrom):
    """Choose what happens to one chat, to the chats selected, to every chat a filter and a search show, or to the new
    chats asked about."""
    if pull not in chats_page.CHOICES or (which in ("shown", "waiting") and pull not in ("night", "no")):
        return _chats_back(place, error="Choose whether to pull the chat or keep it out.")
    if pull in ("night", "no") and demo_off.reason("telegram"):  # Keep out and Include again work in the demo
        return demo_off.refusal(request, templates, "telegram")
    if which == "picked" and not 0 < len(id) <= chats_page.MOST:
        return _chats_back(place, error=f"Nothing changed: select up to {chats_page.MOST} chats at once." if id
                           else "No chat was selected, so nothing changed.")
    with db.tx() as conn:
        # One change at a time: switches pressed quickly are saved side by side, and the first can change the mode.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('tealeaves.pulling'))")
        chat_store.hold_people(conn)  # before any chat's row
        c = cfg.Config.load(conn)
        if which == "picked":
            res = _choose_picked(conn, c, pull, id)
            return _chats_back(place, "done", done=pull, **{k: v for k, v in res.items() if v or k == "n"})
        nightly = bool(c.get("import.platforms.telegram.api_pull"))
        if which:
            limit = int(c.get("filters.group_size_limit") or 50)
            if which == "waiting":
                pids = [p for p, _ in tg.waiting_new_chats(conn, limit)]
            else:
                shown = chats_page.narrow(chats_page.rows(conn, c, cfg.tz(c)), place["show"] or "all", place["q"])
                pids = [r["pid"] for r in shown if r["pullable"] and r["pull"] in ("night", "no")]
            tg.set_pull(conn, pids, pull == "night", c.get("import.platforms.telegram.selection") or "ask")
        else:
            found = _choose(conn, c, pull, _int_or_none(chat), pid or None)
            row = conn.execute("SELECT id FROM chats WHERE id = coalesce(%s, telegram_listed_chat(%s))",
                               (_int_or_none(chat), pid or None)).fetchone()
    if which:
        return _chats_back({k: place[k] for k in ("q", "show")}, msg=chats_page.said_many(pull, len(pids), nightly))
    if not found:
        return _chats_back(place, error="That chat no longer exists.")
    key = f"c{row[0]}" if row else f"t{pid}"
    if back == "chat" and row:
        return _go(f"/chats/{row[0]}?done={pull}", "/chats")
    return _chats_back(place, done=pull, at=key)


@router.post("/chats/new-chats")
def chats_new_chats(answer: str = Form(...)):
    """What happens when a chat appears in Telegram that wasn't there before."""
    if answer not in tg.NEW_CHAT_POLICIES:
        return _chats_back(error="Pick one of the three answers for new chats.")
    with db.tx() as conn:
        tg.set_policy(conn, answer)
    return _chats_back(msg={"pull": "New chats are pulled from the next pull on.",
                            "ask": "New chats are listed first here, for you to answer.",
                            "skip": "New chats aren't pulled unless you choose them."}[answer])


@router.post("/chats/people/{pid}/include")
def include_person(pid: int, place: CameFrom):
    """Let someone you kept out back in, from the list of people kept out."""
    with db.tx() as conn:
        chat_store.hold_words(conn)
        row = conn.execute("""UPDATE persons SET excluded = false WHERE id = %s AND forgotten_at IS NULL
                              RETURNING display_name""", (pid,)).fetchone()
        if row:
            jobs.enqueue(conn, "rollups", {}, priority=30)
            search_index.queue(conn)
    return _chats_back(place | {"show": "out"}, msg="Included again. " + readiness.figures("The figures count them from the next update.") if row else "That person can't be included again.")


@router.post("/chats/{chat_id}/include-again")
def include_deleted_chat(chat_id: int, place: CameFrom):
    """Let a deleted chat back in: the next import that includes it fills it again. A forgotten person's
    chats stay out (their messages are left out of every import anyway)."""
    with db.tx() as conn:
        if not chat_accounts.drop_stub(conn, chat_id):
            conn.execute(
                """UPDATE chats SET deleted_at = NULL, excluded = false, skipped_reason = NULL
                   WHERE id = %s AND skipped_reason = 'deleted'""", (chat_id,))
            if counts := chat_accounts.settle(conn, db.me_person_id(conn), [chat_id], let_in=True):
                chat_store.group_again(conn, counts)
    return _chats_back(place | {"show": "out"}, msg="Included again. The next import that has this chat brings it back.")


@router.get("/chats/{chat_id}", response_class=HTMLResponse)
def chat_page(request: Request, chat_id: int, done: str = ""):
    """One chat's own page (#223): what is stored from it, its conversations (#450), whether it is pulled, and Delete."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        row = chats_page.one(conn, c, tz, chat_id)
        if row is None or row["deleted"]:
            return _chats_back(error="That chat no longer exists." if row is None else
                               "That chat is deleted, so it has no page. Allow it again to let imports bring it back.")
        first, sessions = conn.execute("""SELECT (SELECT min(sent_at) FROM messages WHERE chat_id = %(c)s),
                                                 (SELECT count(*) FROM sessions WHERE chat_id = %(c)s)""",
                                       {"c": chat_id}).fetchone()
        paged = _paged(request, ask_store.count_in_chat(conn, chat_id))
        talks = ask_store.in_chat(conn, chat_id, paged["size"], paged["offset"])
        for r in talks:
            r["started"] = r["started"].astimezone(tz)
        pictures = photos.shown(conn, c, [row["person"]]) if row["person"] else {}
        nightly = bool(c.get("import.platforms.telegram.api_pull"))
    return render(request, "chat.html", c=row, first=first.astimezone(tz) if first else None, sessions=sessions, talks=talks, paged=paged,
                  pulled_when=chats_page.pulled_when(nightly), pictures=pictures, said=chats_page.said(row, done, nightly))


@router.get("/chats/{chat_id}/delete", response_class=HTMLResponse)
def delete_chat_page(request: Request, chat_id: int):
    with db.tx() as conn:
        info = chat_store.preview(conn, chat_id)
        left = leftovers.can_stay(conn, cfg.Config.load(conn), people=bool(info and info["people"]), asked=info["asked"] if info else [])
        gone = conn.execute("SELECT deleted_at IS NOT NULL FROM chats WHERE id = %s", (chat_id,)).fetchone()
    if info is None:
        return RedirectResponse("/chats?error=That+chat+no+longer+exists.", status_code=303)
    if gone and gone[0]:  # already deleted: what is left only keeps it out of imports
        return _chats_back({"show": "out"}, error="That chat is already deleted. Allow it again to let imports bring it back.")
    return render(request, "chat_delete.html", chat=info, left=left)


@router.post("/chats/{chat_id}/delete")
def delete_chat(chat_id: int, confirm: str = Form(""), keep_out: str = Form("")):
    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            row = conn.execute("SELECT title FROM chats WHERE id = %s", (chat_id,)).fetchone()
            if row and confirm.strip().casefold() != (row[0] or "delete").strip().casefold():
                return _go(f"/chats/{chat_id}/delete?error=" + quote_plus(
                    "Type the chat's name exactly to confirm." if row[0] else "Type delete to confirm."), "/chats")
            left = leftovers.can_stay(conn, c)
            chat_store.hold_people(conn, alone=True, wait_s=chat_store.PAGE_WAITS_S)  # nothing is changed if this can't be had
            model_errors.clear_stored()
            gate.before_a_delete(conn, c)
            try:
                res = chat_store.delete(conn, chat_id, keep_out=bool(keep_out))
            except LookupError:
                return RedirectResponse("/chats?error=That+chat+no+longer+exists.", status_code=303)
    except chat_store.Busy as e:
        return _go(f"/chats/{chat_id}/delete?error=" + quote_plus(str(e)), "/chats")
    still_there = push.forget_people(c, res["people"])
    people = len(res["people"])
    msg = f"Deleted {res['messages']:,} message{'s' if res['messages'] != 1 else ''}"
    if people:
        msg += f" and {people} {'person' if people == 1 else 'people'} found only in that chat"
    msg += ". Later imports skip it." if res["kept_out"] else ". A later import can bring it back."
    msg += still_there + leftovers.words(left)
    return RedirectResponse("/chats?msg=" + quote_plus(msg), status_code=303)


@router.post("/chats/{chat_id}/confirm-size")
def confirm_size(chat_id: int, place: CameFrom, members: int = Form(...)):
    """The group's real size: over the limit it is left out; under it, an earlier size skip is lifted (#239)."""
    if members < 1:
        return _chats_back(place, error="A group has at least one member.")
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        limit = int(c.get("filters.group_size_limit") or 50)
        chat_store.hold_people(conn)
        chat_store.hold_rows(conn, chat_accounts.every_copy(conn, [chat_id]))
        yours = conn.execute("SELECT 1 FROM chats WHERE id = %s AND NOT shared_numbers AND skipped_reason IS DISTINCT FROM %s",
                             (chat_id, chat_accounts.OTHER)).fetchone()
        conn.execute(
            """UPDATE chats SET member_count = %s, member_count_source = 'confirmed', size_confirm_needed = false,
                      skipped_reason = CASE WHEN %s > %s THEN 'group_size>' || %s
                                            WHEN skipped_reason LIKE 'group\\_size>%%' THEN NULL
                                            ELSE skipped_reason END
               WHERE id = %s""", (members, members, limit, limit, chat_id))
        if yours:
            chat_accounts.left_too(conn, chat_id, f"group_size>{limit}" if members > limit else None)
        counts = {*chat_accounts.settle(conn, db.me_person_id(conn), [chat_id], let_in=True), *chat_accounts.take_out(conn, chat_id)[0]}
        chat_store.hold_words(conn)
        if counts:
            chat_store.group_again(conn, counts)
        jobs.enqueue(conn, "rollups", {}, priority=30)
        search_index.queue(conn)
    return _chats_back(place)
