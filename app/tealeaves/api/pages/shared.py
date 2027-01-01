"""What every page uses: the templates, render(), and helpers for paging, forms and dates."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape, Markup

from ... import __version__, config as cfg, db, photos, readiness
from ...privacy.anonymiser import TOKEN_RE
from .. import demo_off, guard, overview, signin

HERE = Path(__file__).parent.parent   # tealeaves/api, where templates and static are


@functools.cache
def asset(path: str) -> str:
    """The URL of a static file, carrying a hash of its contents so each release's copy has its own address."""
    digest = hashlib.sha256((HERE / "static" / path).read_bytes()).hexdigest()[:12]
    return f"/static/{path}?v={digest}"


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["asset"] = asset
templates.env.globals["older_install"] = cfg.older_install   # where a key goes: a file there, a line in .env elsewhere
# Where a setting goes: the line for .env, which wins over config.yaml on an install that has one (#616).
templates.env.globals.update(env_name=cfg.env_name, env_line=cfg.env_line, has_yaml=cfg.has_yaml)

# The demo (#502): a notice on every page, its examples marked, and what can't work switched off with the reason.
templates.env.globals.update(is_demo=readiness.demo, demo_notice=demo_off.NOTICE, demo_off=demo_off.reason)


def may_open(request: Request, href: str) -> bool:
    """Whether the account signed in here can open a page of the app: one that only reads is refused the admin pages (#511)."""
    account = getattr(request.state, "account", None)
    return not account or account["access"] != "user" or signin.user_may("GET", re.split("[?#]", href)[0])


templates.env.globals["may_open"] = may_open


# Where the source is. The licence (AGPL) asks whoever runs a changed version for others to offer them its source, so
# point this at yours.
SOURCE_URL = "https://github.com/kissahq/tealeaves"


def source() -> dict:
    """The running version and the address of its source: at the commit the image was built from, when it says."""
    commit = os.environ.get("TEALEAVES_COMMIT", "").strip()
    known = re.fullmatch(r"[0-9a-f]{7,40}", commit)
    return {"version": __version__, "url": f"{SOURCE_URL}/tree/{commit}" if known else SOURCE_URL}


def docs(page: str) -> str:
    """The address of a page of the docs, as they were in the running version when that is known."""
    url = source()["url"]
    return f"{url.replace('/tree/', '/blob/') if '/tree/' in url else url + '/blob/main'}/docs/{page}"


templates.env.globals.update(source=source, docs=docs)


def highlight(text: str) -> Markup:
    """Escape text and mark every pseudonym token so you can see what was replaced."""
    out = escape(text)
    return Markup(TOKEN_RE.sub(lambda m: f'<mark class="tok">{m.group(0)}</mark>', str(out)))


templates.env.filters["highlight"] = highlight
templates.env.filters["initials"] = photos.initials
templates.env.filters["pretty"] = lambda v: json.dumps(v, ensure_ascii=False, indent=2)
# The people you track: your own row is tracked too (it carries your side of every chat), so it is left out,
# with anyone excluded or forgotten.
TRACKED_PEOPLE = """SELECT count(*) FROM persons
    WHERE tracked AND NOT excluded AND forgotten_at IS NULL
      AND id IS DISTINCT FROM (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')"""


def render(request: Request, name: str, **ctx):
    with db.tx() as conn:
        pending, tracked, events = conn.execute(
            f"""SELECT (SELECT count(*) FROM outbound_pending WHERE status = 'pending'),
                      ({TRACKED_PEOPLE}),
                      (SELECT count(*) FROM annotations WHERE kind = 'life_event')""").fetchone()
        new = overview.new_chats(conn, cfg.Config.load(conn))
    nav = {"tracked": tracked, "new_chats": new, "events": events}
    return templates.TemplateResponse(request, name, {"pending_approvals": pending, "nav": nav, **ctx})


def _go(to: str, default: str) -> RedirectResponse:
    """Open a page after a form, where part of its address came with the request: default if that isn't on this site."""
    return RedirectResponse(guard.local_path(to, default), status_code=303)


def _int_or_none(value: str | None) -> int | None:
    """A number from a form or an address, or None. Plain digits only, since isdigit() alone also takes characters
    int() doesn't, such as a superscript two, and few enough to fit an id (#365)."""
    value = (value or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 18 else None


# How many rows a long list shows (#600): the first until an account chooses another, for every list at once. A list with no
# more rows than the first has no footer.
ROWS = (20, 50, 100)
PAGE_KEYS = ("page", "tracked_page", "people_page")   # what the address calls a list's page: two lists on a page have two names
templates.env.globals["ROWS"] = ROWS


def _own_rows(request: Request) -> int:
    """How many rows the account that is signed in chose."""
    chosen = (getattr(request.state, "account", None) or {}).get("rows")
    return chosen if chosen in ROWS else ROWS[0]


def _paged(request: Request, total: int, key: str = "page", at: int | None = None) -> dict:
    """Which rows of a list of total rows the address asks for, for the footer in _pager.html (#269, #600). Every list that can
    grow is cut with this, or with _page_of when all of it is read anyway; none opens whole in place. key names its page in
    the address. A page past the end shows the last, and what isn't a page or one of ROWS counts as not given. at: a row's
    place in the list, counted from 0, to show the page it is on.

    keep is what a link or a form carries to come back to the same rows. From the second page on it says how many rows a page
    has, so the address shows the same ones to an account that chose another number."""
    own, asked = _own_rows(request), _int_or_none(request.query_params.get("rows"))
    size = asked if asked in ROWS else own
    pages = max(1, -(-total // size))
    page = at // size + 1 if at is not None else _int_or_none(request.query_params.get(key)) or 1
    page = min(page, pages)
    offset = (page - 1) * size
    keep = ({key: page} if page > 1 else {}) | ({"rows": size} if page > 1 or size != own else {})
    return {"key": key, "page": page, "pages": pages, "size": size, "own": own, "offset": offset, "total": total,
            "first": offset + 1 if total else 0, "last": min(offset + size, total), "keep": keep}


def _rows_of(page: str = Form(""), rows: str = Form("")) -> dict:
    """The rows that a form was on (keep of _paged), as same_rows() in _pager.html writes them: what its answer adds to the
    list's address to come back to them."""
    page, rows = _int_or_none(page) or 1, _int_or_none(rows)
    return ({"page": page} if page > 1 else {}) | ({"rows": rows} if rows in ROWS else {})


RowsOf = Annotated[dict, Depends(_rows_of)]


def _page_of(request: Request, items: list, key: str = "page") -> dict:
    """The same for a list that is read whole, with the rows of the page."""
    p = _paged(request, len(items), key)
    return p | {"rows": items[p["offset"]:p["offset"] + p["size"]]}


def _tz_name(conn) -> str:
    return cfg.tz_name(cfg.Config.load(conn))


def _today(conn):
    return datetime.now(ZoneInfo(_tz_name(conn))).date()
