"""Life events."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import db
from .shared import _go, _int_or_none, render, _today, _tz_name

router = APIRouter()

# The pages Privacy replaced, kept as addresses so old links and bookmarks still land somewhere.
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


@router.get("/events", response_class=HTMLResponse)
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


@router.post("/events")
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


@router.post("/events/{aid}")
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


@router.post("/events/{aid}/delete")
def delete_event(aid: int):
    with db.tx() as conn:
        row = conn.execute("DELETE FROM annotations WHERE id = %s AND kind = 'life_event' RETURNING text",
                           (aid,)).fetchone()
    msg = f"Deleted “{row[0]}”." if row else "That event was already deleted."
    return RedirectResponse(f"/events?msg={quote_plus(msg)}", status_code=303)
