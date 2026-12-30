"""How many rows the long lists show (#600), from the footer that they share (_pager.html)."""
from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Form, Request

from ... import auth, db
from .. import guard
from .shared import _go, _int_or_none, _own_rows, PAGE_KEYS, ROWS

router = APIRouter()


@router.post("/rows")
def choose_rows(request: Request, rows: str = Form(""), back: str = Form("")):
    """Keep the account's choice, and open the page of each list that has the first row it showed. An account that only reads
    may do this too: it changes nothing but its own row."""
    back = guard.local_path(back, "/")
    chosen = _int_or_none(rows)
    if chosen not in ROWS:
        return _go(back, "/")
    with db.tx() as conn:
        auth.keep_rows(conn, request.state.account["id"], chosen)
    at = urlsplit(back)
    params = dict(parse_qsl(at.query))
    was = _int_or_none(params.pop("rows", ""))
    was = was if was in ROWS else _own_rows(request)
    for key in PAGE_KEYS:
        first = ((_int_or_none(params.pop(key, "")) or 1) - 1) * was
        if first >= chosen:
            params |= {key: first // chosen + 1, "rows": chosen}
    return _go(at.path + ("?" + urlencode(params) if params else "") + ("#" + at.fragment if at.fragment else ""), "/")
