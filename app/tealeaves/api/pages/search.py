"""Search (#295): find a conversation by the words that were in it, and those that are close in meaning. The search itself is in search.py.

What is close in meaning needs the search model, which the worker asks (search_asks.py). The page waits for it a moment, and only then
looks anything up, so that it shows what may be shown after the wait. When the model takes longer, the page comes with what the words
found, and search.js asks for the rest (close_in_meaning) and puts it below.

What was typed comes with a form and is never in an address, which a browser's history and access logs keep (#280). The page that
shows what was found is kept by no cache, and search.js searches again when someone comes back to it.

The account's recent searches (search_history.py) are in no page's source: recent.js asks for them once the box is pressed. Only
where no script runs are they a part of the page, when asked for with a link."""
from __future__ import annotations

import logging
import time
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ... import config as cfg, db, eligible, logs, models, passage_vectors, readiness, search, search_asks, search_history
from .. import demo_off
from .shared import _go, _int_or_none, _tz_name, may_open, render, templates

router = APIRouter()
log = logging.getLogger(__name__)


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
MODELS = "/settings/models"
TOO_LONG = "This search took too long. Try fewer words, or less common ones."


def _covered() -> search.Covered | None:
    with db.tx() as conn:
        return search.covered(conn)


def _in_time_zone(conversations: list[search.Conversation], tz: ZoneInfo) -> None:
    for c in conversations:
        c.started_at = c.started_at.astimezone(tz)
        for m in c.messages:
            m.sent_at = m.sent_at.astimezone(tz)


def _close(conn, answer: tuple, person: int | None, shown: list[int], tz: ZoneInfo, year: int | None, began: float | None = None) -> dict | None:
    """What is close in meaning besides what is shown, as {"lists", "since" (how far back, while older ones are still missing)}. None when there is
    nothing, or no time for it."""
    model, vector = answer
    try:
        lists = search.close(conn, vector, model, person, shown, began, year, tz.key)
    except search.TooLong:
        return None
    if not any(lists.values()):
        return None
    for found in lists.values():
        _in_time_zone(found, tz)
    since = passage_vectors.reach(conn, model)
    return {"lists": lists, "since": since and since.astimezone(tz)}


def _page(request: Request, covered: search.Covered | None, typed: str | None = None, person: str = "", problem: str | None = None,
          status: int = 200, keep_for: int | None = None, show_recent: bool = False, ask: str | None = None, answer=None, year: str = ""):
    """covered: None when it isn't known, and then the page doesn't say what was searched. keep_for: the account whose recent
    searches this one goes to. ask: what the search model was asked for it, and answer: what came of that (search_asks.wait)."""
    lists = recent = close = None
    later = ask if answer is search_asks.WAITING else None
    no_model, began = False, time.monotonic()
    with db.tx() as conn:
        may_keep = keep_for is not None and search_history.may_keep(conn)  # first, as a Forget may begin while it searches
        tz = ZoneInfo(_tz_name(conn))
        chosen = _int_or_none(person)
        within = search.year_of(conn, year, tz.key)
        people = _people(conn, chosen)
        name = dict(people).get(chosen)  # nobody, for someone who is kept out or forgotten since the page was opened
        if typed is not None and not problem:
            try:
                lists = search.find(search.PAGE, conn, typed, chosen if name else None, year=within, tz=tz.key)
            except search.NothingTyped as e:
                problem, status = str(e), 422
            except search.TooLong:
                problem, status = TOO_LONG, 503
            if may_keep and status != 422:
                search_history.keep(conn, keep_for, typed)
        if lists and isinstance(answer, tuple):
            close = _close(conn, answer, chosen if name else None, [c.id for found in lists.values() for c in found.conversations], tz, within, began)
        if lists and not ask:
            no_model = not readiness.demo() and may_open(request, MODELS) and not models.has_search(conn, cfg.Config.load(conn))
        if show_recent:
            recent = _recent(conn, request)
        kept = search_history.kept(conn, request.state.account["id"]) if request.state.account else True
    for found in (lists or {}).values():
        _in_time_zone(found.conversations, tz)
    years = lists.years if lists else {}
    if within and within not in years:  # one more that is chosen, for other words say
        years = dict(sorted({**years, within: None if None in years.values() else 0}.items(), reverse=True))
    page = render(request, "search.html", years=years, year=within, typed=typed or "", people=people, chosen=chosen if name else None, their_name=name,
                  covered=covered, lists=lists, problem=problem, recent=recent, kept=kept, close=close, later=later, no_model=no_model, models_page=MODELS)
    page.status_code = status
    page.headers["Cache-Control"] = "no-store"  # also of the empty page, which search.js fills in
    return page


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request, recent: str = ""):
    return _page(request, _covered(), show_recent=bool(recent))


@router.post("/search", response_class=HTMLResponse)
def search_now(request: Request, q: str = Form(""), person: str = Form(""), account: str = Form(""), again: str = Form(""), year: str = Form("")):
    """year: one of the buttons over the results, or nothing. again: search.js repeats the last search for someone who came back, who may have removed it from the list meanwhile."""
    q = q[:search.LONGEST]
    keep_for = request.state.account["id"] if _theirs(request, account) and not again else None
    ask, answer = _asked(q, _account(request))  # before a turn and a connection are taken, which others can use meanwhile
    if answer is search_asks.GONE:  # a Forget took it, say, and then it isn't to be kept either
        keep_for = None
    try:
        with search.turn(_covered) as covered:  # before a connection is taken
            return _page(request, covered, q, person, keep_for=keep_for, ask=ask, answer=answer, year=year)
    except search.Busy:
        return _page(request, None, q, person, BUSY, 503)


def _asked(typed: str, account: int | None) -> tuple:
    """(the ask, the answer) for what was typed, or (None, None) where the search model isn't asked: for a phrase in quotes, which
    wants exactly these words, or where there is no word. Whatever goes wrong with it, the search by words goes on."""
    try:
        if not search.has_phrase(typed) and search.has_words(typed) and (ask := search_asks.ask(typed, account)):
            return ask, search_asks.wait(ask, account, time.monotonic() + search_asks.WAIT)
    except Exception as e:  # its kind only: an error can quote what was typed
        log.warning("a search went without its meaning: %s", logs.what(e))
    return None, None


def _account(request: Request) -> int | None:
    return request.state.account["id"] if request.state.account else None


@router.post("/search/meaning")
def close_in_meaning(request: Request, ask: str = Form(""), person: str = Form(""), shown: str = Form(""), year: str = Form("")):
    """What is close in meaning, for a page that came before the search model had answered: 202 while it still hasn't, 204 where there is nothing to
    add. ask: the row that the page was given, which only its account can read. shown: the conversations on the page."""
    account, nothing = _account(request), {"Cache-Control": "no-store"}
    with db.tx() as conn:
        waits = search_asks.waits(conn, ask, account)
    if waits:
        return Response(status_code=202, headers=nothing)
    try:
        with search.turn(), db.tx() as conn:
            chosen = _int_or_none(person)
            name = dict(_people(conn, chosen)).get(chosen)
            answer = search_asks.read(conn, ask, account)
            on_page = [n for s in shown.split(",")[:200] if (n := _int_or_none(s)) is not None]
            tz = ZoneInfo(_tz_name(conn))
            close = _close(conn, answer, chosen if name else None, on_page, tz, search.year_of(conn, year, tz.key)) if isinstance(answer, tuple) else None
    except search.Busy:  # the row is still there
        return Response(status_code=202, headers=nothing)
    if not close:
        return Response(status_code=204, headers=nothing)
    return templates.TemplateResponse(request, "_close.html", {"close": close, "their_name": name}, headers=nothing)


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
