"""What a failure looks like in the container log (#212): its kind and where it happened, never its message.

An exception's message can carry data: a database error's DETAIL line quotes the row it refused, a model server's
error body can echo the request, and a file error names the file. Container logs often go to a log store, where
they are kept longer and read more widely than the database, so a log line names the error's class (with the
SQLSTATE for a database error) and the code it went through. The whole message is kept where the app already shows
it to signed-in users: a job's last_error, an import's error, a run's details.
"""
from __future__ import annotations

import traceback


def what(e: BaseException) -> str:
    """The error's class, and the SQLSTATE code for a database error: "UniqueViolation (23505)"."""
    state = getattr(e, "sqlstate", None)
    return f"{type(e).__name__} ({state})" if state else type(e).__name__


def where(e: BaseException) -> str:
    """The traceback's frames (files, lines and code), without the message, for the line after what(e)."""
    return "".join(traceback.format_tb(e.__traceback__)).rstrip()
