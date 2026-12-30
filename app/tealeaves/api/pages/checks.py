"""The Checks pages."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import check_status, checks as check_store, config as cfg, db
from .shared import render

router = APIRouter()


def _check_page(request: Request, conn, batch: dict | None, error: str | None = None):
    from ... import check_jobs
    every = check_store.batches(conn)
    c = cfg.Config.load(conn)
    made = check_status.made_through(conn, c)
    result = None
    # a pairs result shows once every pair is judged (The reviewing model judges blind, so only its progress shows meanwhile)
    if batch and batch["kind"] == "pairs" and batch["finished"]:
        result = check_store.pair_result(conn, batch)
    elif batch and batch["kind"] != "pairs" and batch["done"]:
        result = check_store.label_result(conn, batch)
    judged = (check_store.judged_pairs(conn, batch["id"])
              if result is not None and batch["kind"] == "pairs" and batch["finished"] else [])
    return render(request, "checks.html", batch=batch, result=result, batches=every, judged=judged,
                  not_started=check_store.not_started(conn), error=error, session_fields=check_store.SESSION_FIELDS,
                  words=check_store.unit_words, session_count=check_store.SESSION_COUNT,
                  short_fields=check_store.SHORT_FIELDS,
                  short_count=check_store.SHORT_COUNT,
                  chance=lambda k, n: check_store.chance_words(check_store.chance_at_least(k, n)),
                  needed=check_store.needed, agree_at=check_store.AGREE_AT, agree_from=check_store.AGREE_FROM,
                  kappa_agree=check_status.KAPPA_AGREE, statuses=check_status.STATUSES,
                  reviewer_state=check_jobs.state(conn, c, batch) if batch else None,
                  reviewer_models=[m.split("/")[-1] for m in check_store.label_models(conn, batch["id"])]
                  if batch else [],
                  reviewer_on=check_jobs.on(c),
                  reviewer_waiting=check_jobs.waiting(conn, c), reviewer_prompt=check_jobs.PASTE_PROMPT,
                  status_table=check_status.table(check_status.latest(conn, cfg.tz(c)), made),
                  outside_made=any("outside" in routes for routes in made.values()))


@router.get("/checks", response_class=HTMLResponse)
def checks_page(request: Request):
    """The reviewing model's checks of the local model (#50, #176): blind pairs, labels and ratings. Shows the first unfinished
    one. Your own labels from before #39 aren't listed: they stay on this server until you delete them."""
    with db.tx() as conn:
        every = check_store.batches(conn)
        open_ones = [b for b in every if not b["finished"]]
        return _check_page(request, conn, open_ones[0] if open_ones else None)


@router.get("/checks/{bid}", response_class=HTMLResponse)
def check_page(request: Request, bid: int):
    with db.tx() as conn:
        batch = check_store.get_batch(conn, bid)
        if batch is None:
            return RedirectResponse("/checks?error=No+such+check.", status_code=303)
        return _check_page(request, conn, batch, request.query_params.get("error"))
