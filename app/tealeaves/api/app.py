"""The web app (FastAPI + HTMX): sign-in, the checks every request goes through, start-up, and the addresses that moved.
The pages are in pages/, one file per area.

Every page needs a signed-in session (signin.py, #6): the built-in admin, or an OIDC account an admin has let
in. With API_TRUSTED_PROXIES and API_AUTH_HEADER set, requests that skip the proxy are also refused (see guard.py).
"""
from __future__ import annotations

import logging
import os

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import auth, db, search_asks
from . import demo_off, errors, guard, signin
from .pages import apps, ask, chats, checks, events, follow_ups, imports, not_me, outside_key, people, privacy_level, requests, rows, runs, search, settings, status, you
from .pages.shared import HERE, templates

log = logging.getLogger(__name__)
app = FastAPI(title="tealeaves", docs_url=None, redoc_url=None)
app.add_middleware(demo_off.DemoOff, templates=templates)   # innermost: only a signed-in post gets here
app.add_middleware(signin.SignInGate)          # runs after the two checks below
app.add_middleware(guard.SameOriginPosts)
app.add_middleware(guard.ProxyGuard, **guard.from_env())
app.add_middleware(guard.SecurityHeaders)       # outermost: every response gets them, refusals included
app.include_router(signin.router)


class Assets(StaticFiles):
    """Static files with explicit caching. Pages link the stylesheet and script as /static/<path>?v=<content
    hash> (see asset()), so a versioned URL never changes meaning and can be kept for a year. Anything fetched
    without ?v= is revalidated on every use (the ETag makes that a 304), so a deploy is never hidden behind a
    copy the browser kept from the last release."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


app.mount("/static", Assets(directory=HERE / "static"), name="static")
errors.install(app, templates, {k.decode(): v.decode() for k, v in guard.HEADERS})


@app.on_event("startup")
def startup():
    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        auth.ensure_builtin(conn)
        if auth.builtin_on(conn) and auth.builtin_password() is None:
            log.warning("the built-in admin can't sign in: ADMIN_PASSWORD (the admin_password secret) is missing or too short")
    search_asks.clear_in_time()  # what a stop left


@app.get("/healthz")
def healthz():
    return {"ok": True}


for _page in (status, runs, checks, imports, not_me, search, ask, people, you, follow_ups, chats, privacy_level, outside_key, settings, requests, events, apps, rows):
    app.include_router(_page.router)


# ---------------------------------------------------------------- moved pages (#221, #356)

# Old address: new one, for every address that was in a release. Kept for good, so bookmarks and links keep working, and
# each goes straight to where the page is now: change the new address here when a page moves again. The longer of two
# addresses comes first.
MOVED = {"/integrations": "/apps", "/telegram": "/import", "/imports/resume": "/import/resume", "/imports": "/import/history",
         "/log": "/findings", "/outbound": "/requests/sent", "/privacy/finds": "/requests/names", "/privacy": "/requests"}
# Old pages without pages under them; some are a part of a page now.
MOVED_ALONE = {"/annotations": ("/events", ""), "/you/owed": ("/you/follow-ups", ""),
               "/approvals": ("/requests", "waiting"), "/preview": ("/requests/checks", "sees")}


def _moved(new: str, part: str = ""):
    def go(request: Request, rest: str = ""):
        q = request.url.query
        to = new + ("/" + rest if rest else "") + ("?" + q if q else "") + ("#" + part if part else "")
        return RedirectResponse(to, status_code=308)  # permanent, and a form's POST stays a POST
    return go


for _old, _new in MOVED.items():
    app.add_api_route(_old, _moved(_new), methods=["GET", "HEAD", "POST"], include_in_schema=False)
    app.add_api_route(_old + "/{rest:path}", _moved(_new), methods=["GET", "HEAD", "POST"], include_in_schema=False)


for _old, (_new, _part) in MOVED_ALONE.items():
    app.add_api_route(_old, _moved(_new, _part), methods=["GET", "HEAD"], include_in_schema=False)


# Their forms, for a page left open across an upgrade.
@app.post("/approvals/{pid}")
def decide(pid: int, action: str = Form(...)):
    return requests.requests_decide(pid, {}, action, "")


@app.post("/annotations")
def add_annotation_moved(at: str = Form(""), text: str = Form(""), person_id: str = Form("")):
    return events.add_event(at=at, text=text, person_id=person_id, back="")


@app.post("/annotations/{aid}/delete")
def delete_annotation_moved(aid: int):
    return events.delete_event(aid)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("API_PORT", "8080")), log_level="info")
