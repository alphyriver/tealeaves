"""What every page uses: the templates, render(), and helpers for paging, forms and dates."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape, Markup

from ... import __version__, config as cfg, db, photos, readiness
from ...privacy.anonymiser import TOKEN_RE
from .. import demo_off, guard, overview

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


# Where the source is. The licence (AGPL) asks whoever runs a changed version for others to offer them its source, so
# point this at yours.
SOURCE_URL = "https://github.com/kissahq/tealeaves"


def source() -> dict:
    """The running version and the address of its source: at the commit the image was built from, when it says."""
    commit = os.environ.get("TEALEAVES_COMMIT", "").strip()
    known = re.fullmatch(r"[0-9a-f]{7,40}", commit)
    return {"version": __version__, "url": f"{SOURCE_URL}/tree/{commit}" if known else SOURCE_URL}


templates.env.globals["source"] = source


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


LIST_PAGE = 50  # rows a page of every long list (#269), as the paged tables already have


def _page_of(items: list, page: int, size: int | None = None) -> dict:
    """One page of a long list, for the pager in _pager.html (#269): a page past either end shows the first or the
    last. A list that can grow past one page is paged this way; it never opens whole in place."""
    size = size or LIST_PAGE
    pages = max(1, -(-len(items) // size))
    page = min(max(page, 1), pages)
    rows = items[(page - 1) * size:page * size]
    return {"rows": rows, "page": page, "pages": pages, "first": (page - 1) * size + 1 if rows else 0,
            "last": (page - 1) * size + len(rows), "total": len(items)}


def _tz_name(conn) -> str:
    return cfg.tz_name(cfg.Config.load(conn))


def _today(conn):
    return datetime.now(ZoneInfo(_tz_name(conn))).date()
