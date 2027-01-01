"""Search (#295): find a conversation by the words that were in it. The search itself is in search.py.

What was typed comes with a form and is never in an address, which a browser's history and access logs keep (#280). The page that
shows what was found is kept by no cache, and search.js searches again when someone comes back to it."""
from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from ... import db, eligible, search
from .shared import _int_or_none, _tz_name, render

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
          status: int = 200):
    """covered: None when it isn't known, and then the page doesn't say what was searched."""
    lists = None
    with db.tx() as conn:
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
    for found in (lists or {}).values():
        for c in found.conversations:
            c.started_at = c.started_at.astimezone(tz)
            for m in c.messages:
                m.sent_at = m.sent_at.astimezone(tz)
    page = render(request, "search.html", typed=typed or "", people=people, chosen=chosen if name else None, their_name=name,
                  covered=covered, lists=lists, problem=problem)
    page.status_code = status
    page.headers["Cache-Control"] = "no-store"  # also of the empty page, which search.js fills in
    return page


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request):
    return _page(request, _covered())


@router.post("/search", response_class=HTMLResponse)
def search_now(request: Request, q: str = Form(""), person: str = Form("")):
    q = q[:search.LONGEST]
    try:
        with search.turn(_covered) as covered:  # before a connection is taken
            return _page(request, covered, q, person)
    except search.Busy:
        return _page(request, None, q, person, BUSY, 503)
