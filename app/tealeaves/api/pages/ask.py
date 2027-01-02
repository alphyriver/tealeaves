"""Ask, and the page of one conversation."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import ask as ask_store, config as cfg, db, eligible, embedding, llm as llm_client, models, outside_key, schedules, search, search_index
from ...privacy import gate, level
from . import requests as requests_page
from .shared import _int_or_none, _paged, render, _tz_name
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
        reachable, summarised, conversations = ask_store.coverage(conn, alias)
        replaced = reachable < summarised and embedding.being_replaced(conn, alias)
        # questions run on the GPU queue: while a one-off job holds it, say so where a question waits
        hold = _gpu_paused(conn, tz) if any(r["state"] == "waiting" for r in rows) else None
        unchecked = cfg.route(c, "ask") == "local" and gate.unchecked(conn) and gate.why_stand_ins(c)
        refused = gate.embedding_refused(conn, c)  # nothing is sent to the embedding model (#408)
        place, stops = gate.reader_place(c), models.no_answers(conn, c)
        search_only = stops == "model" and models.has_search(conn, c)
        answers = outside_key.in_use(conn, c, start=True)
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    page = render(request, "ask.html", rows=rows, total=total, people=people, reachable=reachable,
                  summarised=summarised, conversations=conversations, replaced=replaced, indexing=indexing, refused=refused, error=error,
                  deleted=deleted, hold=hold, unchecked=unchecked, place=place, stops=stops, search_only=search_only, search_line=models.search_line(),
                  outside=cfg.route(c, "ask") == "outside", answers=answers, as_written=level.of(c, "outside") == level.AS_WRITTEN,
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
def ask_all(request: Request):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        paged = _paged(request, ask_store.count(conn))
        rows = ask_store.recent(conn, paged["size"], paged["offset"])
    for r in rows:
        r["asked"] = r["asked"].astimezone(tz)
    return render(request, "ask_all.html", rows=rows, paged=paged)


@router.get("/ask/{qid}", response_class=HTMLResponse)
def ask_question(request: Request, qid: int):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        q = ask_store.get(conn, qid)
        if q is None:
            return RedirectResponse("/ask?error=" + quote_plus("That question was deleted."), status_code=303)
        convs = ask_store.conversations(conn, q["read"])
        ahead = ask_store.jobs_ahead(conn, q["job_id"]) if q["state"] == "waiting" else 0
        slow = q["state"] == "waiting" and ask_store.slow_gateway(conn, q["job_id"])
        hold = _gpu_paused(conn, tz) if q["state"] == "waiting" else None
        c = cfg.Config.load(conn)
        unchecked = cfg.route(c, "ask") == "local" and gate.unchecked(conn) and gate.why_stand_ins(c)
        hours = schedules.analysis(c, datetime.now(tz)) if q["state"] == "waiting" else None
        indexing, refused = c.get("analysis.embeddings", True), gate.embedding_refused(conn, c)
        pid = ask_store.request_held(conn, q["job_id"]) if q["state"] == "approval" else None
        held = requests_page._waiting(conn, tz, pid) if pid else []
        stops, always = models.no_answers(conn, c), c.get("analysis.outside.require_preview") == "always"
        outside = cfg.route(c, "ask") == "outside"
        answers = outside_key.sent_to(conn, q["job_id"], now=True) if q["state"] == "answering" else outside_key.target(conn, c).name
        searchable = q["state"] in ("answered", "failed") and search_index.anything(conn)
    q["asked"] = q["asked"].astimezone(tz)
    if q["answered"]:
        q["answered"] = q["answered"].astimezone(tz)
    for c in convs.values():
        c["started"] = c["started"].astimezone(tz)
    cited = [convs[s] for s in q["cited"] if s in convs]
    others = sorted((c for s, c in convs.items() if s not in q["cited"]), key=lambda c: c["started"])
    return render(request, "ask_question.html", q=q, cited=cited, others=others,
                  missing=len(q["read"]) - len(convs), ahead=ahead, slow=slow, hold=hold, hours=hours, tz=str(tz), indexing=indexing,
                  refused=refused, unchecked=unchecked, held=held[0] if held else None, stops=stops, always=always,
                  outside=outside, answers=answers, searchable=searchable, longest=search.LONGEST)


@router.post("/ask/{qid}/request")
def ask_decide(qid: int, request_id: int = Form(...), action: str = Form(...)):
    """Your OK to what a question sends to the outside model, or your no, on its own page (#8). Approve lets questions go for 30
    days, as the tick on Requests does, unless Settings asks about every request."""
    with db.tx() as conn:
        q = ask_store.get(conn, qid)
        theirs = q is not None and request_id == ask_store.request_held(conn, q["job_id"])  # the one that was shown
        always = cfg.Config.load(conn).get("analysis.outside.require_preview") == "always"
    if theirs and action in ("approve", "reject"):
        requests_page._decide(request_id, "reject" if action == "reject" else "approve" if always else "approve_type")
    return RedirectResponse(f"/ask/{qid}", status_code=303)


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
def conversation_page(request: Request, sid: int, page: str = "", message: str = ""):
    with db.tx() as conn:
        tz = ZoneInfo(_tz_name(conn))
        conv = ask_store.conversation(conn, sid, _int_or_none(page) or 1, message=_int_or_none(message))
        analysed = not conn.execute(f"SELECT {eligible.read_left_out('%s::bigint[]')}", ([sid],)).fetchone()[0]
    if conv is None:
        gone = render(request, "conversation_gone.html")  # from a page still open, or an old address (#285)
        gone.status_code = 404
        return gone
    conv["started"] = conv["started"].astimezone(tz)
    for line in conv["lines"]:
        line["at"] = line["at"].astimezone(tz)
    return render(request, "conversation.html", conv=conv, analysed=analysed)
