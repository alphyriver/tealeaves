"""What the owner says about a follow-up (#289): keep it, close it, snooze it, or write one a model missed. Each form says
which page it came from and leads back there, with what happened and an Undo."""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ... import config as cfg, db, eligible, follow_ups, notify, reminder, schedules
from .. import figures, guard, signin
from .shared import _int_or_none, _today, _tz_name, render

router = APIRouter()

SAID = ("did", "id", "was", "until", "at")  # what the page an action led to is told, in its address: ids, states and times, never words


def _back(back: str, **said) -> RedirectResponse:
    """The page the form was on, told what happened."""
    at = urlsplit(guard.local_path(back, "/you/follow-ups"))
    params = [(k, v) for k, v in parse_qsl(at.query) if k not in SAID] + [(k, str(v)) for k, v in said.items() if v]
    return RedirectResponse(guard.local_path(at.path + ("?" + urlencode(params) if params else "") + "#did", "/you/follow-ups"),
                            status_code=303)


def local_days(rows: list[dict], tz) -> list[dict]:
    """The same follow-ups with their times in the owner's time zone, so every day on a page is one of theirs, as on the
    conversation's own page; the database answers in its own zone."""
    for o in rows:
        for x in (o, o.get("later") or {}):
            if x.get("at"):
                x["at"] = x["at"].astimezone(tz)
    return rows


def note(conn, request: Request) -> dict | None:
    """What an action on a follow-up did, for the line at the top of the page it led to: {"says", "undo"}. Worked out from
    the follow-up as it is, so it can't claim something that isn't so."""
    q = request.query_params
    did, fid = q.get("did", ""), _int_or_none(q.get("id"))
    if did in ("gone", "undone", "day", "since"):
        return {"undo": None, "says": {
            "gone": "That follow-up has changed since this page was opened, so nothing was saved. Here it is as it is now.",
            "since": "That follow-up has changed since then, so nothing was undone. Here it is as it is now.",
            "undone": "Undone.", "day": "A snooze needs a day after today, so nothing was saved."}[did]}
    row = conn.execute("SELECT text, state, snoozed_until, due FROM follow_ups WHERE id = %s", (fid,)).fetchone() if fid else None
    if row is None or did not in ("saved", "written", "due", "open"):
        return None
    text, state, until, due = row
    if did == "due":
        return {"undo": None, "says": f"“{text}” is due on {due:%-d %b %Y}." if due else f"“{text}” has no date now."}
    if did == "open":
        return {"undo": None, "says": f"“{text}” is still open. That message won't be brought up again."}
    says = f"“{text}” is snoozed until {until:%-d %b %Y}." if state == "snoozed" and until else \
        f"{follow_ups.STATES[state]}: “{text}”."
    return {"says": says, "undo": None if did == "written" else {"id": fid, "was": q.get("was", ""), "until": q.get("until", ""),
                                                                      "at": q.get("at", "")}}


@router.get("/follow-ups/next", response_class=HTMLResponse)
def next_ones(request: Request, after: str = "", on: str = ""):
    """The next few to deal with, and no more than that (#593). It needs no model. after: as follow_ups.next_ones has it, for
    the day in "on" only."""
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        now = datetime.now(tz)
        going_on = (_int_or_none(after) or 0) if follow_ups.day(on) == now.date() else 0
        found = follow_ups.next_ones(conn, now, going_on)
        for _key, rows in found["groups"]:
            local_days(rows, tz)
        suggested = figures.follow_up_counts(conn)[""]
        decision = note(conn, request)
    return render(request, "follow_ups_next.html", found=found, suggested=suggested, decision=decision, after=going_on,
                  today=now.date(), tomorrow=now.date() + timedelta(days=1))


def _calendar(request: Request, days: list[str], at: str, address: str, error: str = ""):
    page = render(request, "follow_ups_calendar.html", names=reminder.DAYS, days=days, at=at, address=address, most=reminder.ADDRESS_MOST,
                  error=error and error[0].upper() + error[1:] + ".")
    page.status_code = 400 if error else 200
    return page


@router.get("/follow-ups/calendar", response_class=HTMLResponse)
def calendar(request: Request):
    """What the entry for your calendar holds, and when it reminds you (#593)."""
    days, at = reminder.USUAL
    return _calendar(request, list(days), f"{at:%H:%M}", signin.base_url(request))


@router.get("/follow-ups/calendar/follow-ups.ics")
def calendar_file(request: Request, day: list[str] = Query([]), at: str = "", address: str = ""):
    """The entry as a file. Nothing is stored here, so it is made from the address alone."""
    with db.tx() as conn:
        now = datetime.now(ZoneInfo(_tz_name(conn)))
    if (when := _clock(at)) is None:
        return _calendar(request, day, at, address, "say at what time, such as 18:00")
    try:
        entry = reminder.calendar_entry(day, when, address, now)
    except ValueError as e:
        return _calendar(request, day, at, address, str(e))
    return Response(entry, media_type="text/calendar", headers={"Content-Disposition": 'attachment; filename="follow-ups.ics"'})


def _clock(value: str) -> time | None:
    return time.fromisoformat(value) if re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", value) else None


def said(conn, tz) -> dict:
    """What became of the newest test and the newest day's message, for the pages: {"test", "last"}, each None or {"result" (None while
    it waits), "at", "again" (when it is tried next)}."""
    now = datetime.now(tz)
    return {which: m and {"result": m["result"], "at": schedules.when(m["at"].astimezone(tz), now),
                          "again": m["waits"] and m["result"] and schedules.when(m["waits"].astimezone(tz), now)}
            for which, m in (("test", reminder.last(conn, True)), ("last", reminder.last(conn, False)))}


def _reminder(request: Request, given: dict | None = None, error: str = ""):
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        now = reminder.load(conn)
        became = said(conn, tz)
    page = render(request, "follow_ups_reminder.html", names=reminder.DAYS, r=now, became=became, most=reminder.ADDRESS_MOST,
                  given=given or {"on": now["enabled"], "days": now["days"], "at": f"{now['at']:%H:%M}", "due_at": f"{now['due_at']:%H:%M}",
                                  "base_url": now["base_url"] or signin.base_url(request)}, services=sorted({s[2] for s in notify.SERVICES.values()}, key=str.lower),
                  error=error and error[0].upper() + error[1:] + ".")
    page.status_code = 400 if error else 200
    return page


@router.get("/follow-ups/reminder", response_class=HTMLResponse)
def reminder_page(request: Request):
    """The message about your follow-ups, to your phone or by email (#593): off until you give an address and switch it on."""
    return _reminder(request)


@router.post("/follow-ups/reminder", response_class=HTMLResponse)
def save_reminder(request: Request, on: str = Form(""), day: list[str] = Form([]), at: str = Form(""), due_at: str = Form(""),
                  base_url: str = Form(""), address: str = Form("")):
    """Only an admin gets here, as with every form. The address is stored encrypted, and not shown again, not even after an error."""
    given = {"on": on == "1", "days": day, "at": at, "due_at": due_at, "base_url": base_url}
    if (when := _clock(at)) is None or (morning := _clock(due_at)) is None:
        return _reminder(request, given, "say at what time, such as 18:00")
    try:
        with db.tx() as conn:
            reminder.save(conn, on == "1", day, when, morning, base_url, address)
    except ValueError as e:
        return _reminder(request, given, str(e))
    except cfg.SecretMissing:
        return _reminder(request, given, "the address can't be kept, as there is no session.key that works here")
    return RedirectResponse("/follow-ups/reminder?did=saved", status_code=303)


@router.post("/follow-ups/reminder/test")
def test_reminder():
    with db.tx() as conn:
        if reminder.load(conn)["service"]:
            reminder.ask_for_test(conn)
    return RedirectResponse("/follow-ups/reminder#test", status_code=303)


@router.post("/follow-ups/reminder/remove")
def remove_reminder():
    with db.tx() as conn:
        reminder.remove_address(conn)
    return RedirectResponse("/follow-ups/reminder?did=removed", status_code=303)


@router.post("/follow-ups/decide")
def decide(finding: str = Form(""), saved: str = Form(""), state: str = Form(""), until: str = Form(""), days: str = Form(""),
           back: str = Form("")):
    """Keep, done, handled elsewhere, snooze or dismiss, for a suggestion or one already saved. A snooze is until a day, or for
    so many days from the one on which the button is pressed."""
    if state not in follow_ups.STATES:
        return HTMLResponse("No such choice.", status_code=400)
    day = follow_ups.day(until)
    with db.tx() as conn:
        now = _today(conn)
        if days in ("1", "7"):
            day = now + timedelta(days=int(days))
        if state == "snoozed" and (day is None or day <= now):
            return _back(back, did="day")
        try:
            if (sid := _int_or_none(saved)) is not None:
                res = follow_ups.change(conn, sid, state, now, day)
            else:
                res = follow_ups.save(conn, _int_or_none(finding) or 0, state, now, day)
        except LookupError:
            return _back(back, did="gone")
    return _back(back, did="saved", id=res["id"], was=res["was"], until=res["until"], at=res["at"].isoformat())


def _time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@router.post("/follow-ups/undo")
def undo(id: str = Form(""), was: str = Form(""), until: str = Form(""), at: str = Form(""), back: str = Form("")):
    """Take back the choice made at that time, unless something was changed since."""
    with db.tx() as conn:
        try:
            follow_ups.undo(conn, _int_or_none(id) or 0, was, follow_ups.day(until), _time(at))
        except follow_ups.Changed:
            return _back(back, did="since")
        except ValueError:
            return HTMLResponse("No such choice.", status_code=400)
    return _back(back, did="undone")


@router.post("/follow-ups/due")
def due(saved: str = Form(""), due: str = Form(""), back: str = Form("")):
    """The owner's own date for a saved follow-up; an empty one takes it off."""
    fid = _int_or_none(saved) or 0
    with db.tx() as conn:
        follow_ups.set_due(conn, fid, follow_ups.day(due))
    return _back(back, did="due", id=fid)


@router.post("/follow-ups/still-open")
def still_open(saved: str = Form(""), message: str = Form(""), back: str = Form("")):
    """The message shown as possibly settling it didn't."""
    fid = _int_or_none(saved) or 0
    with db.tx() as conn:
        follow_ups.still_open(conn, fid, _int_or_none(message) or 0)
    return _back(back, did="open", id=fid)


def _message(conn, mid: int | None) -> dict | None:
    """The message a follow-up is written from, in a one-to-one chat that may be analysed."""
    row = conn.execute(
        f"""SELECT m.id, m.body, m.media_type, m.is_me, m.sent_at, p.id, p.display_name,
                   (SELECT s.id FROM sessions s WHERE s.chat_id = m.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at
                    ORDER BY s.started_at DESC LIMIT 1)
            FROM messages m JOIN chats ch ON ch.id = m.chat_id AND ch.kind = 'direct'
            JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE m.id = %s AND {eligible.CONVERSATION}""", (mid,)).fetchone() if mid else None
    if row is None:
        return None
    return {"id": row[0], "text": row[1], "media": row[2], "me": row[3], "at": row[4].astimezone(ZoneInfo(_tz_name(conn))),
            "pid": row[5], "name": row[6], "sid": row[7]}


def _new(request: Request, message: str, given: dict, error: str = "", status: int = 200):
    with db.tx() as conn:
        m = _message(conn, _int_or_none(message))
        now = _today(conn)
    if m is None:
        gone = render(request, "conversation_gone.html")
        gone.status_code = 404
        return gone
    page = render(request, "follow_up_new.html", m=m, given=given, error=error, today=now, most=follow_ups.TEXT_MOST)
    page.status_code = status
    return page


@router.get("/follow-ups/new", response_class=HTMLResponse)
def new(request: Request, message: str = ""):
    """Write a follow-up from a message the model missed."""
    return _new(request, message, {})


@router.post("/follow-ups/new", response_class=HTMLResponse)
def write(request: Request, message: str = Form(""), text: str = Form(""), owner: str = Form("me"), kind: str = Form("promise"),
          due: str = Form("")):
    with db.tx() as conn:
        try:
            fid = follow_ups.write(conn, _int_or_none(message) or 0, text, owner, kind, follow_ups.day(due))
        except LookupError:
            fid = None
        except ValueError as e:
            fid, problem = 0, str(e)
    if not fid:
        return _new(request, message, {"text": text, "owner": owner, "kind": kind, "due": due},
                    problem[0].upper() + problem[1:] + "." if fid == 0 else "", 400)
    return _back("/you/follow-ups?show=kept", did="written", id=fid)
