"""Taking back an account or name that counts as yours (#547): the page that says what it does, and the answers."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import chats as chat_store, config as cfg, db, not_me, readiness, telegram_account as tg, who_sent
from .shared import render
from .status import _day_and_time

router = APIRouter()
LIST = "/settings/account"  # where the accounts and names that count as you are listed


def _to(page: str, part: str = "", **said) -> RedirectResponse:
    return RedirectResponse(page + (f"?{urlencode(said)}" if said else "") + (f"#{part}" if part else ""), status_code=303)


@router.get("/settings/account/not-me/{handle}", response_class=HTMLResponse)
def confirm(request: Request, handle: int):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        q, who = not_me.preview(conn, c, handle), reading(conn, c)
    if q is None:
        return _to(LIST, "yours")
    return render(request, "settings_not_me.html", q=q, who=who)


def reading(conn, c: cfg.Config) -> dict:
    """How far reading the exports again is (who_sent.py), for the pages."""
    said, zone = who_sent.state(conn), cfg.tz(c)
    return said | {"waits": who_sent.waits(conn), "pull": said.get("pull") and tg.state(tg.DbStore(conn)) == "logged_in",
                   "at": _day_and_time(datetime.fromisoformat(said["done"]).astimezone(zone), datetime.now(zone)) if said.get("done") else None}


@router.post("/settings/account/who-sent")
def read_again(back: str = Form("")):
    """Find out which account sent the messages from before 0.14.0: the importer reads the exports that it has again."""
    with db.tx() as conn:
        who_sent.ask(conn)
    return _to(f"{LIST}/not-me/{back}") if back.isdecimal() else _to(LIST, "yours")


@router.post("/settings/account/not-me/{handle}")
def take_back(handle: int, shown: str = Form("")):
    page = f"/settings/account/not-me/{handle}"
    try:
        with db.tx() as conn:
            done = not_me.take_back(conn, cfg.Config.load(conn), handle, shown)
    except not_me.Changed:  # the page says it as it is now
        return _to(page, changed=1)
    except chat_store.Busy:
        return _to(page, error=not_me.BUSY)
    if done is None:
        return _to(LIST, "yours")
    n = done["messages"]
    # Without their name, which would stay in the browser's history
    return _to(LIST, msg=f"They are someone else again, with {n:,} message{'s' if n != 1 else ''}. "
                         + readiness.figures("The figures are being counted again."))


@router.post("/settings/account/me/{handle}")
def keep(handle: int, back: str = Form("")):
    """Yes, this one is you too, where a page asked about it (not_me.in_doubt)."""
    with db.tx() as conn:
        not_me.keep(conn, handle)
    return _to("/import" if back == "import" else LIST)
