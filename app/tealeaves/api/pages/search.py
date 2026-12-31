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


def _page(request: Request, typed: str | None = None, person: str = "", status: int = 200):
    problem, lists = None, None
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        chosen = _int_or_none(person)
        people = _people(conn, chosen)
        name = dict(people).get(chosen)  # nobody, for someone who is kept out or forgotten since the page was opened
        covered = search.covered(conn)
        if typed is not None:
            try:
                lists = search.find(conn, typed, chosen if name else None)
            except search.NothingTyped as e:
                problem, status = str(e), 422
    for found in (lists or {}).values():
        for c in found.conversations:
            c.started_at = c.started_at.astimezone(tz)
            for m in c.messages:
                m.sent_at = m.sent_at.astimezone(tz)
    page = render(request, "search.html", typed=typed or "", people=people, chosen=chosen if name else None, their_name=name,
                  covered=covered, lists=lists, problem=problem)
    page.status_code = status
    if typed is not None:
        page.headers["Cache-Control"] = "no-store"
    return page


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request):
    return _page(request)


@router.post("/search", response_class=HTMLResponse)
def search_now(request: Request, q: str = Form(""), person: str = Form("")):
    return _page(request, q[:search.LONGEST], person)
