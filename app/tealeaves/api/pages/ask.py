"""Ask, and the page of one conversation."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import ask as ask_store, config as cfg, db, eligible, embedding, llm as llm_client, models, schedules
from ...privacy import gate
from .shared import _int_or_none, render, _tz_name
from .status import _gpu_paused

router = APIRouter()


def _ask_people(conn) -> list[tuple[int, str]]:
    """People a question can be narrowed to: the ones you track (only their conversations have summaries)."""
    return conn.execute(
        """SELECT id, display_name FROM persons WHERE tracked AND NOT excluded AND forgotten_at IS NULL
             AND id IS DISTINCT FROM %s ORDER BY lower(display_name), id""", (db.me_person_id(conn),)).fetchall()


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
        c = cfg.Config.load(conn)
        alias, indexing = llm_client.embed_alias(c), c.get("analysis.embeddings", True)
        reachable, summarised, kept_out = ask_store.coverage(conn, alias)
        replaced = reachable < summarised and embedding.being_replaced(conn, alias)
        # questions run on the GPU queue: while a one-off job holds it, say so where a question waits
        hold = _gpu_paused(conn, tz) if any(r["state"] == "waiting" for r in rows) else None
        unchecked = gate.unchecked(conn) and gate.why_stand_ins(c)
        refused = gate.embedding_refused(conn, c)  # nothing is sent to the embedding model (#408)
        place, model = gate.reader_place(c), models.set_up(conn, c)
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    page = render(request, "ask.html", rows=rows, total=total, people=people, reachable=reachable,
                  summarised=summarised, kept_out=kept_out, replaced=replaced, indexing=indexing, refused=refused, error=error,
                  deleted=deleted, hold=hold, unchecked=unchecked, place=place, model=model,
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
        c = cfg.Config.load(conn)
        unchecked = gate.unchecked(conn) and gate.why_stand_ins(c)
        hours = schedules.analysis(c, datetime.now(tz)) if q["state"] == "waiting" else None
        indexing, refused = c.get("analysis.embeddings", True), gate.embedding_refused(conn, c)
    q["asked"] = q["asked"].astimezone(tz)
    if q["answered"]:
        q["answered"] = q["answered"].astimezone(tz)
    for c in convs.values():
        c["started"] = c["started"].astimezone(tz)
    cited = [convs[s] for s in q["cited"] if s in convs]
    others = sorted((c for s, c in convs.items() if s not in q["cited"]), key=lambda c: c["started"])
    return render(request, "ask_question.html", q=q, cited=cited, others=others,
                  missing=len(q["read"]) - len(convs), ahead=ahead, hold=hold, hours=hours, tz=str(tz), indexing=indexing,
                  refused=refused, unchecked=unchecked)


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
        analysed = not conn.execute(f"SELECT {eligible.read_left_out('%s::bigint[]')}", ([sid],)).fetchone()[0]
    if conv is None:
        gone = render(request, "conversation_gone.html")  # from a page still open, or an old address (#285)
        gone.status_code = 404
        return gone
    conv["started"] = conv["started"].astimezone(tz)
    for line in conv["lines"]:
        line["at"] = line["at"].astimezone(tz)
    return render(request, "conversation.html", conv=conv, analysed=analysed)
