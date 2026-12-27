"""Ask, and the page of one conversation."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import ask as ask_store, config as cfg, db, eligible, llm as llm_client, schedules
from ...privacy import gate
from .shared import _int_or_none, render, _tz_name
from .status import _gpu_paused

router = APIRouter()


def _ask_people(conn) -> list[tuple[int, str]]:
    """People a question can be narrowed to: the ones you track (only their conversations have summaries)."""
    return conn.execute(
        """SELECT id, display_name FROM persons WHERE tracked AND NOT excluded AND forgotten_at IS NULL
             AND id IS DISTINCT FROM %s ORDER BY lower(display_name), id""", (db.me_person_id(conn),)).fetchall()


def _ask_coverage(conn) -> tuple[int, int, int]:
    """(conversations a question can reach, summarised conversations that may be searched, summarised ones left out
    because their chat or person is kept out): a summary is reachable once embedded."""
    embed = llm_client.embed_alias(cfg.Config.load(conn))
    return conn.execute(
        f"""SELECT count(e.id) FILTER (WHERE {eligible.CONVERSATION}), count(*) FILTER (WHERE {eligible.CONVERSATION}),
                   count(*) FILTER (WHERE NOT {eligible.CONVERSATION})
           FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           LEFT JOIN embeddings e ON e.scope = 'session' AND e.ref_id = f.session_id AND e.model = %s
                AND e.finding_id = f.id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL""", (embed,)).fetchone()


@router.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request, error: str | None = None, deleted: str | None = None):
    return _ask_form(request, error=error, deleted=deleted)


def _ask_form(request: Request, error: str | None = None, deleted: str | None = None, draft: dict | None = None,
              status: int = 200):
    """The Ask page; draft fills the form with what was typed when a question couldn't be asked."""
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        rows, total = ask_store.recent(conn), ask_store.count(conn)
        people = _ask_people(conn)
        reachable, summarised, kept_out = _ask_coverage(conn)
        # questions run on the GPU queue: while a one-off job holds it, say so where a question waits
        hold = _gpu_paused(conn, tz) if any(r["state"] == "waiting" for r in rows) else None
        refused = gate.embedding_refused(conn, cfg.Config.load(conn))  # nothing is sent to the embedding model (#408)
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    page = render(request, "ask.html", rows=rows, total=total, people=people, reachable=reachable,
                  summarised=summarised, kept_out=kept_out, error=error, deleted=deleted, hold=hold, refused=refused,
                  form=draft or {"q": "", "person": "", "date_from": "", "date_to": ""})
    page.status_code = status
    return page


@router.post("/ask")
def ask_submit(request: Request, question: str = Form(""), person: str = Form(""), date_from: str = Form(""),
               date_to: str = Form("")):
    """A question that can't be asked comes back in this answer with what was typed, never through an address: those
    are kept in the browser's history and in access logs (#280)."""
    problem = None
    with db.tx() as conn:
        try:
            qid = ask_store.ask(conn, question, person, date_from, date_to)
        except ask_store.QuestionError as e:
            conn.rollback()
            problem = str(e)
    if problem:
        return _ask_form(request, error=problem, status=422,
                         draft={"q": question, "person": person, "date_from": date_from, "date_to": date_to})
    return RedirectResponse(f"/ask/{qid}", status_code=303)


@router.get("/ask/all", response_class=HTMLResponse)
def ask_all(request: Request, page: int = 1):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        total = ask_store.count(conn)
        pages = max(1, -(-total // ask_store.PAGE))
        page = min(max(page, 1), pages)
        rows = ask_store.recent(conn, ask_store.PAGE, (page - 1) * ask_store.PAGE)
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    return render(request, "ask_all.html", rows=rows, total=total, page=page, pages=pages,
                  first=(page - 1) * ask_store.PAGE + 1 if total else 0, last=min(page * ask_store.PAGE, total))


@router.get("/ask/{qid}", response_class=HTMLResponse)
def ask_question(request: Request, qid: int):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        q = ask_store.get(conn, qid)
        if q is None:
            return RedirectResponse("/ask?error=" + quote_plus("That question was deleted."), status_code=303)
        convs = ask_store.conversations(conn, q["read"])
        ahead = ask_store.jobs_ahead(conn, q["job_id"]) if q["state"] == "waiting" else 0
        hold = _gpu_paused(conn, tz) if q["state"] == "waiting" else None
        hours = schedules.analysis(cfg.Config.load(conn), datetime.now(tz)) if q["state"] == "waiting" else None
    q["asked"] = q["asked"].astimezone(tz)
    if q["answered"]:
        q["answered"] = q["answered"].astimezone(tz)
    for c in convs.values():
        c["started"] = c["started"].astimezone(tz)
    cited = [convs[s] for s in q["cited"] if s in convs]
    others = sorted((c for s, c in convs.items() if s not in q["cited"]), key=lambda c: c["started"])
    return render(request, "ask_question.html", q=q, cited=cited, others=others,
                  missing=len(q["read"]) - len(convs), ahead=ahead, hold=hold, hours=hours, tz=str(tz))


@router.post("/ask/{qid}/delete")
def ask_delete(qid: int):
    with db.tx() as conn:
        gone = ask_store.delete(conn, qid)
    return RedirectResponse("/ask?deleted=" + ("1" if gone else "0"), status_code=303)


@router.post("/ask/delete-all")
def ask_delete_all():
    with db.tx() as conn:
        n = ask_store.delete_all(conn)
    return RedirectResponse(f"/ask?deleted=all-{n}", status_code=303)


@router.get("/conversations/{sid}", response_class=HTMLResponse)
def conversation_page(request: Request, sid: int, page: int = 1, message: str = ""):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        conv = ask_store.conversation(conn, sid, page, message=_int_or_none(message))
    if conv is None:
        gone = render(request, "conversation_gone.html")  # from a page still open, or an old address (#285)
        gone.status_code = 404
        return gone
    conv["started"] = conv["started"].astimezone(tz)
    for line in conv["lines"]:
        line["at"] = line["at"].astimezone(tz)
    return render(request, "conversation.html", conv=conv)
