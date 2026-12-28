"""The You pages."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ... import config as cfg, db, follow_ups, photos, runs, traits, words as vocab
from .. import figures
from .follow_ups import local_days, note as decision_note
from .people import _traits
from .shared import _today, render

router = APIRouter()


@router.get("/you", response_class=HTMLResponse)
def you(request: Request):
    """Your own page (#162): what you sent, the app's profile of you (the self_profile job), how you write to each
    person against your own average, and your follow-ups. The questionnaire it once planned is out of scope."""
    with db.tx() as conn:
        me = db.me_person_id(conn)
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        name = conn.execute("SELECT display_name FROM persons WHERE id = %s", (me,)).fetchone()
        self_ = {"id": me, "name": name[0], "picture": photos.shown(conn, c, [me]).get(me)} if name else None
        today = datetime.now(tz).date()
        prof = conn.execute(
            f"""SELECT payload, confidence, created_at, {figures.SUMMARIES_READ} FROM findings
               WHERE kind = 'self_profile' AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1""").fetchone()
        made = runs._made(conn, """WHERE f.id = (SELECT id FROM findings WHERE kind = 'self_profile'
                                    AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1)""", (), tz)
        summary = figures.self_summary(conn, me, today) if me else None
        style, style_total = figures.self_style(conn)
        counts = figures.follow_up_counts(conn)
        groups = [{"key": key, "name": name, "total": counts[key],
                   "rows": figures.follow_ups(conn, key, figures.FOLLOW_UP_ROWS)}
                  for key, name in figures.FOLLOW_UPS.items() if counts[key]]
        if kept := follow_ups.counts(conn, today)["kept"]:  # what you kept comes before what a model suggests (#289)
            groups.insert(0, {"key": "kept", "name": follow_ups.SHOWS["kept"], "total": kept,
                              "rows": follow_ups.listed(conn, "kept", today, limit=figures.FOLLOW_UP_ROWS)})
        for g in groups:
            local_days(g["rows"], tz)
        decision = decision_note(conn, request)
    labels = prof[0] if prof else None
    big_five = [{"name": vocab.TRAITS[t], "score": v} for t, v in traits.model_big_five(labels).items()]
    # which model read your profile (#545); before there is one, the one that will write it
    reader = ((made or {}).get("routes") or [cfg.route(c, "self_profile")])[0]
    return render(request, "you.html", self_=self_, labels=labels, confidence=prof[1] if prof else None,
                  made_at=prof[2] if prof else None, reader=reader, read=prof[3] if prof else None, made=made, summary=summary,
                  traits=_traits(labels) if labels else [], big_five=big_five,
                  by_contact=[x for x in (labels or {}).get("style_by_contact") or [] if isinstance(x, dict)][:8],
                  style=style, style_total=style_total, follow_ups=groups,
                  decision=decision, tomorrow=today + timedelta(days=1))


def _paged(total: int, page: int) -> dict:
    """Where a page of 50 starts, for a list of total rows; past the end, the last page."""
    pages = max(1, -(-total // figures.YOU_PAGE))
    page = min(max(page, 1), pages)
    offset = (page - 1) * figures.YOU_PAGE
    return {"page": page, "pages": pages, "first": offset + 1, "last": min(offset + figures.YOU_PAGE, total), "total": total}


@router.get("/you/style", response_class=HTMLResponse)
def you_style(request: Request, page: int = 1):
    """Every person's line of the style table, 50 to a page."""
    with db.tx() as conn:
        at = _paged(figures.self_style(conn, 1)[1], page)
        rows, _ = figures.self_style(conn, figures.YOU_PAGE, at["first"] - 1)
    return render(request, "you_style.html", rows=rows, **at)


@router.get("/you/follow-ups", response_class=HTMLResponse)
def you_follow_ups(request: Request, show: str = "", page: int = 1):
    """Every suggested follow-up, or those of one kind, and those you decided about (#289), 50 to a page."""
    show = show if show in {**figures.FOLLOW_UPS, **follow_ups.SHOWS} else ""
    with db.tx() as conn:
        counts = figures.follow_up_counts(conn)
        today = _today(conn)
        saved = follow_ups.counts(conn, today)
        at = _paged({**counts, **saved}[show] if show else sum(counts.values()), page)
        rows = (follow_ups.listed(conn, show, today, limit=figures.YOU_PAGE, offset=at["first"] - 1) if show in saved
                else figures.follow_ups(conn, show, figures.YOU_PAGE, at["first"] - 1))
        local_days(rows, cfg.tz(cfg.Config.load(conn)))
        decision = decision_note(conn, request)
    return render(request, "you_follow_ups.html", rows=rows, show=show,
                  lists={"": "All suggestions", **figures.FOLLOW_UPS, **follow_ups.SHOWS},
                  tallies={"": sum(counts.values()), **counts, **saved}, decision=decision, tomorrow=today + timedelta(days=1), **at)
