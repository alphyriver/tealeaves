"""The You pages."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ... import config as cfg, db, photos, runs, traits
from .. import figures
from .people import _traits
from .shared import render

router = APIRouter()


@router.get("/you", response_class=HTMLResponse)
def you(request: Request):
    """Your own page (#162): what you sent, the app's profile of you (the self_profile job), how you write to each
    person against your own average, and what you owe. The questionnaire it once planned is out of scope."""
    with db.tx() as conn:
        me = db.me_person_id(conn)
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        name = conn.execute("SELECT display_name FROM persons WHERE id = %s", (me,)).fetchone()
        self_ = {"id": me, "name": name[0], "picture": photos.shown(conn, c, [me]).get(me)} if name else None
        today = datetime.now(tz).date()
        prof = conn.execute(
            """SELECT payload, confidence, created_at FROM findings
               WHERE kind = 'self_profile' AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1""").fetchone()
        made = runs._made(conn, """WHERE f.id = (SELECT id FROM findings WHERE kind = 'self_profile'
                                    AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1)""", (), tz)
        summary = figures.self_summary(conn, me, today) if me else None
        style, style_total = figures.self_style(conn)
        owe, owe_total = figures.owed(conn)
    labels = prof[0] if prof else None
    big_five = [{"name": traits.TRAIT_NAMES[t], "score": v} for t, v in traits.model_big_five(labels).items()]
    return render(request, "you.html", self_=self_, labels=labels, confidence=prof[1] if prof else None,
                  made_at=prof[2] if prof else None, made=made, summary=summary,
                  traits=_traits(labels) if labels else [], big_five=big_five,
                  by_contact=[x for x in (labels or {}).get("style_by_contact") or [] if isinstance(x, dict)][:8],
                  style=style, style_total=style_total, owe=owe, owe_total=owe_total, rows=figures.YOU_ROWS)


def _you_list(request: Request, which: str, page: int):
    fetch = figures.self_style if which == "style" else figures.owed
    with db.tx() as conn:
        _, total = fetch(conn, 1, 0)
        pages = max(1, -(-total // figures.YOU_PAGE))
        page = min(max(page, 1), pages)
        rows, total = fetch(conn, figures.YOU_PAGE, (page - 1) * figures.YOU_PAGE)
    return render(request, "you_list.html", which=which, rows=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * figures.YOU_PAGE + 1, last=(page - 1) * figures.YOU_PAGE + len(rows))


@router.get("/you/style", response_class=HTMLResponse)
def you_style(request: Request, page: int = 1):
    """Every person's line of the style table, 50 to a page."""
    return _you_list(request, "style", page)


@router.get("/you/owed", response_class=HTMLResponse)
def you_owed(request: Request, page: int = 1):
    """Every open loop that is yours to follow up, 50 to a page."""
    return _you_list(request, "owed", page)
