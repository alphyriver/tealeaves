"""What the demo (docker-compose.demo.yml) switches off (#502). Only the web app and its database run there, so what
needs the importer, the worker, a model or the MCP server can't work: the pages show its control switched off with the
reason beside it, and the server refuses it here too. A real install is left alone."""
from __future__ import annotations

import re

from fastapi import Request
from starlette.responses import PlainTextResponse

from .. import readiness

NOTICE = "Demo with invented data. Imports and new analysis don't run."
REASONS = {
    "upload": "Switched off in the demo: no importer runs, so an upload would never be read.",
    "telegram": "Switched off in the demo: no importer runs, so nothing is pulled from Telegram.",
    "ask": "Switched off in the demo: no model runs, so a question gets no answer.",
    "model": "Switched off in the demo: no model or worker runs.",
    "jobs": "Switched off in the demo: no worker runs.",
    "rewrite": "Switched off in the demo: no worker runs to write the summaries again.",
    "reminder": "Switched off in the demo: no importer runs, so no message would be sent.",
    "searches": "Switched off in the demo: it is one account for everyone, so it keeps no searches.",
    "level": "Switched off in the demo: nothing is sent from it.",
    "apps": "Switched off in the demo: the server that apps connect to doesn't run.",
}
# Every form post that can't work, by its address. A choice of what to pull shares its address with Keep out, which
# does work, so pages/chats.py refuses that one itself.
POSTS = [(re.compile(pattern), key) for pattern, key in (
    (r"/import", "upload"),
    (r"/import/(nightly|logout|pull|resume|dialogs/refresh|login/\w+)", "telegram"),
    (r"/chats/new-chats", "telegram"),
    (r"/ask", "ask"),
    (r"/settings/models/test", "model"),
    (r"/settings/models/again", "rewrite"),
    (r"/settings/models/outside-key(/remove)?", "model"),
    (r"/model-server/check", "model"),
    (r"/follow-ups/reminder(/\w+)?", "reminder"),
    (r"/search/recent/\w+", "searches"),
    (r"/settings/privacy-level/\w+(/careful)?", "level"),
    (r"/jobs/\d+/retry", "jobs"),
    (r"/apps/(tokens|tokens/\d+/rotate|server-token)", "apps"),
)]


def reason(key: str) -> str:
    """Why this is switched off, or "" where it works."""
    return REASONS[key] if readiness.demo() else ""


def refusal(request: Request, templates, key: str):
    """What a post of something switched off gets."""
    if "text/html" in request.headers.get("accept", "") and "hx-request" not in request.headers:
        return templates.TemplateResponse(request, "error.html", {"title": "Switched off in the demo", "words": REASONS[key],
                                                                  "again": False}, status_code=403)
    return PlainTextResponse(REASONS[key] + "\n", status_code=403)


class DemoOff:
    """ASGI middleware: refuses the posts in POSTS while this is the demo."""

    def __init__(self, app, templates):
        self.app, self.templates = app, templates

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") == "POST" and readiness.demo():
            key = next((key for pattern, key in POSTS if pattern.fullmatch(scope["path"])), None)
            if key:
                await refusal(Request(scope), self.templates, key)(scope, receive, send)
                return
        await self.app(scope, receive, send)
