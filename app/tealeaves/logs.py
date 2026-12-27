"""What a failure looks like in the container log (#212): its kind and where it happened, never its message.

An exception's message can carry data: a database error's DETAIL line quotes the row it refused, a model server's
error body can echo the request, and a file error names the file. Container logs often go to a log store, where
they are kept longer and read more widely than the database, so a log line names the error's class (with the
SQLSTATE for a database error) and the code it went through. The whole message is kept where the app already shows
it to signed-in users: a job's last_error, an import's error, a run's details.

An address in the settings may have a name and password in it (http://user:password@host). httpx logs every request
with its whole address and quotes it in its errors, so no_password() takes them out of every log line (setup()) and
of the errors that are kept (#479).
"""
from __future__ import annotations

import logging
import re
import sys
import traceback

# Up to the last @ before a space, as a password may have an @ or a quote in it. Of text without spaces this can take more
# than the password, never less.
_USERINFO = re.compile(r"\b([a-z][a-z0-9+.-]*://)\S*@", re.I)
# httpx reads a password with a / or # in it as a port, and quotes that much of it.
_BAD_PORT = re.compile(r"Invalid port: .*")


def no_password(text: str) -> str:
    """The text with the name and password taken out of every address in it."""
    return _BAD_PORT.sub("Invalid port", _USERINFO.sub(r"\1", text))


def _record(*args, **kwargs) -> logging.LogRecord:
    """A log record without the passwords of addresses, in its message and its traceback."""
    r = logging.LogRecord(*args, **kwargs)
    if r.exc_info:
        r.exc_text = no_password(logging.Formatter().formatException(r.exc_info))  # formatters use it as it is
    if r.name == "uvicorn.access":  # a request to this app, whose formatter needs the arguments
        return r
    try:
        said = r.getMessage()
    except Exception:  # arguments that don't fit: logging reports it when it writes the line
        return r
    if (clean := no_password(said)) != said:
        r.msg, r.args = clean, ()
    return r


def _uncaught(kind, e, tb) -> None:
    sys.stderr.write(no_password("".join(traceback.format_exception(kind, e, tb))))


def setup() -> None:
    """Log to stderr, as every command does. The passwords are taken out as each record is made, so this also holds for
    loggers with handlers of their own, such as uvicorn's, and for the error that ends the process."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.setLogRecordFactory(_record)
    sys.excepthook = _uncaught


def what(e: BaseException) -> str:
    """The error's class, and the SQLSTATE code for a database error: "UniqueViolation (23505)"."""
    state = getattr(e, "sqlstate", None)
    return f"{type(e).__name__} ({state})" if state else type(e).__name__


def where(e: BaseException) -> str:
    """The traceback's frames (files, lines and code), without the message, for the line after what(e)."""
    return "".join(traceback.format_tb(e.__traceback__)).rstrip()
