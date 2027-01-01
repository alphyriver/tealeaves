"""Search (#295): find a conversation by the words that were in it. The search itself is in search.py.

What was typed comes with a form and is never in an address, which a browser's history and access logs keep (#280). The page that
shows what was found is kept by no cache, and search.js searches again when someone comes back to it.

The account's recent searches (search_history.py) are in no page's source: recent.js asks for them once the box is pressed. Only
where no script runs are they a part of the page, when asked for with a link."""
from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ... import db, eligible, search, search_history
from .. import demo_off
from .shared import _go, _int_or_none, _tz_name, render

router = APIRouter()


def _people(conn, chosen: int | None) -> list[tuple[int, str]]:
    """Whose conversations can come first: everyone you have a one-to-one chat with that is searched, and the one who is chosen,
    also when they are only in groups."""
    return conn.execute(
        f"""SELECT w.id, w.display_name FROM persons w
            WHERE NOT w.excluded AND w.forgotten_at IS NULL AND w.id IS DISTINCT FROM %s AND (w.id = %s OR EXISTS (
                SELECT 1 FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
                WHERE p.id = w.id AND ch.kind = 'direct' AND {eligible.CONVERSATION} AND EXISTS (SELECT 1 FROM sessions s WHERE s.chat_id = ch.id)))
            ORDER BY lower(w.display_name), w.id""", (db.me_person_id(conn), chosen)).fetchall()


BUSY = "Other searches are still running. Try again in a moment."
TOO_LONG = "This search took too long. Try fewer words, or less common ones."


def _covered() -> search.Covered | None:
    with db.tx() as conn:
        return search.covered(conn)


def _page(request: Request, covered: search.Covered | None, typed: str | None = None, person: str = "", problem: str | None = None,
          status: int = 200, keep_for: int | None = None, show_recent: bool = False):
    """covered: None when it isn't known, and then the page doesn't say what was searched. keep_for: the account whose recent
    searches this one goes to."""
    lists = recent = None
    with db.tx() as conn:
        may_keep = keep_for is not None and search_history.may_keep(conn)  # first, as a Forget may begin while it searches
        tz = ZoneInfo(_tz_name(conn))
        chosen = _int_or_none(person)
        people = _people(conn, chosen)
        name = dict(people).get(chosen)  # nobody, for someone who is kept out or forgotten since the page was opened
        if typed is not None and not problem:
            try:
                lists = search.find(conn, typed, chosen if name else None)
            except search.NothingTyped as e:
                problem, status = str(e), 422
            except search.TooLong:
                problem, status = TOO_LONG, 503
            if may_keep and status != 422:
                search_history.keep(conn, keep_for, typed)
        if show_recent:
            recent = _recent(conn, request)
        kept = search_history.kept(conn, request.state.account["id"]) if request.state.account else True
    for found in (lists or {}).values():
        for c in found.conversations:
            c.started_at = c.started_at.astimezone(tz)
            for m in c.messages:
                m.sent_at = m.sent_at.astimezone(tz)
    page = render(request, "search.html", typed=typed or "", people=people, chosen=chosen if name else None, their_name=name,
                  covered=covered, lists=lists, problem=problem, recent=recent, kept=kept)
    page.status_code = status
    page.headers["Cache-Control"] = "no-store"  # also of the empty page, which search.js fills in
    return page


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request, recent: str = ""):
    return _page(request, _covered(), show_recent=bool(recent))


@router.post("/search", response_class=HTMLResponse)
def search_now(request: Request, q: str = Form(""), person: str = Form(""), account: str = Form(""), again: str = Form("")):
    """again: search.js repeats the last search for someone who came back, who may have removed it from the list meanwhile."""
    q = q[:search.LONGEST]
    keep_for = request.state.account["id"] if _theirs(request, account) and not again else None
    try:
        with search.turn(_covered) as covered:  # before a connection is taken
            return _page(request, covered, q, person, keep_for=keep_for)
    except search.Busy:
        return _page(request, None, q, person, BUSY, 503)


# ---------------------------------------------------------------- the account's recent searches

def _theirs(request: Request, account: str) -> bool:
    """Whether a page is still that of the account signed in. Another one may have signed in since, in another tab: then the page
    neither shows nor changes the list of that one."""
    return _int_or_none(account) == request.state.account["id"]


def _recent(conn, request: Request) -> dict:
    account = request.state.account["id"]
    return {"kept": search_history.kept(conn, account), "searches": search_history.recent(conn, account), "demo": demo_off.reason("searches")}


@router.get("/search/recent")
def recent_searches(request: Request, account: str = ""):
    if not _theirs(request, account):
        return Response(status_code=409, headers={"Cache-Control": "no-store"})
    with db.tx() as conn:
        return JSONResponse(_recent(conn, request), headers={"Cache-Control": "no-store"})


def _changed(request: Request, account: str, change, back: str = "/search?recent=1#recent"):
    """Change the account's own list, and answer a script with the list as it is now, or a form with the page it was on."""
    if theirs := _theirs(request, account):
        with db.tx() as conn:
            change(conn, request.state.account["id"])
    if request.headers.get("x-tealeaves-live") == "1":
        return recent_searches(request, account)
    return _go(back if theirs else back.partition("?")[0], "/search")


@router.post("/search/recent/remove")
def remove_recent(request: Request, q: str = Form(""), account: str = Form("")):
    return _changed(request, account, lambda conn, own: search_history.remove(conn, own, q))


@router.post("/search/recent/clear")
def clear_recent(request: Request, account: str = Form("")):
    return _changed(request, account, search_history.clear)


PAGES = {"settings": "/settings/account#searches", "search": "/search"}  # with the switch, and no list to go back to


@router.post("/search/recent/keep")
def keep_recent(request: Request, on: str = Form(""), account: str = Form(""), page: str = Form("")):
    """The switch, under the list, in Settings and on the Search page. Off also deletes the list."""
    return _changed(request, account, lambda conn, own: search_history.switch(conn, own, on == "1"),
                    *([PAGES[page]] if page in PAGES else []))
