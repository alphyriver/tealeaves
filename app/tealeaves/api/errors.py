"""What a browser is shown when there is no page to show (#163): an address nothing is at, a form that came
incomplete, the database away, or a fault. Each says what happened and what to do next, and none quotes the error,
which could hold text from a chat: the log on the server has it. Anything that isn't a browser opening a page (a
refresh from a page, a script) gets the plain answer it got before."""
from __future__ import annotations

import psycopg
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import PlainTextResponse

NOT_HERE = ("Page not found", "Nothing is at this address. It may be mistyped, or from an older version of tealeaves.")
INCOMPLETE = ("The form wasn't saved", "Something it needs was missing or wasn't in the right form, so nothing was "
              "changed. Go back, check what you entered and send it again.")
NO_DATABASE = ("The database isn't answering", "tealeaves keeps everything in it, so no page opens until it is back. "
               "It may still be starting: try again in a minute. If it stays like this, check on the server that the "
               "database is running and its disk isn't full.")
FAULT = ("Something went wrong", "tealeaves couldn't make this page. Try again; if it happens again, the web app's "
         "log on the server says why.")


def _opens_a_page(request) -> bool:
    return ("text/html" in request.headers.get("accept", "") and "hx-request" not in request.headers
            and request.headers.get("x-tealeaves-live") != "1")


def install(app, templates, headers: dict) -> None:
    """headers are the ones guard.SecurityHeaders gives every other response: a fault is answered outside it."""
    def page(request, status: int, words: tuple[str, str], extra: dict | None = None):
        return templates.TemplateResponse(request, "error.html", {"title": words[0], "words": words[1], "again": status >= 500 and request.method == "GET"},
                                          status_code=status, headers={"cache-control": "no-store", **(extra or {})})

    @app.exception_handler(HTTPException)
    async def refused(request, exc):
        if exc.status_code in (404, 405) and _opens_a_page(request):
            return page(request, exc.status_code, NOT_HERE, exc.headers)
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def unread(request, exc):
        if not _opens_a_page(request):
            return await request_validation_exception_handler(request, exc)
        if request.method in ("GET", "HEAD"):  # /people/abc
            return page(request, 404, NOT_HERE)
        return page(request, 422, INCOMPLETE)

    @app.exception_handler(Exception)
    async def failed(request, exc):
        # psycopg gives a lost or refused connection no SQLSTATE, or one of the server's own closing codes
        away = isinstance(exc, psycopg.OperationalError) and (exc.sqlstate or "57P").startswith(("08", "57P"))
        if _opens_a_page(request):
            return page(request, 503 if away else 500, NO_DATABASE if away else FAULT, headers)
        return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)
