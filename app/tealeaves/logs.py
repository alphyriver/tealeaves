"""What a failure looks like in the container log (#212): its kind and where it happened, never its message.

An exception's message can carry data: a database error's DETAIL line quotes the row it refused, a model server's
error body can echo the request, and a file error names the file. Container logs often go to a log store, where
they are kept longer and read more widely than the database, so a log line names the error's class (with the
SQLSTATE for a database error) and the code it went through. The whole message is kept where the app already shows
it to signed-in users: a job's last_error, an import's error, a run's details. A model call's is not kept there
either, only its kind (model_errors, #568).

An address in the settings may have a name and password in it (http://user:password@host). httpx logs every request
with its whole address and quotes it in its errors, so clean_addresses() takes them out of every log line (setup()) and
of the errors that are kept (#479).

The address of a page can hold what was searched for, and a name in what the page says after a change, so the access log
of the web app, the MCP server and the names service has it without the query (#585).

What a connected app sends can be any text, and the library that the MCP server is built on logs the names and addresses in it. Of its
lines only the library's own words stay, and the names that the server itself has (OWN_NAMES).
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import traceback
from http.client import responses

_WORD = re.compile(r"\S+")
# Errors that quote a password on its own: httpx reads one with a / or # in it as a port, and psycopg quotes one that
# isn't percent-encoded as it should be.
_QUOTED = re.compile(r"(Invalid port|invalid percent-encoded token|unexpected spaces found in"
                     r"|forbidden value %00 in percent-encoded value)\b.*")


def _word(m: re.Match) -> str:
    """Up to the last @ of the word, as a password may have an @ or a quote in it. Of text without spaces this can take
    more than the password, never less."""
    word = m[0]
    start, at = word.find("://"), word.rfind("@")
    return word[:start + 3] + word[at + 1:] if 0 <= start < at else word


def clean_addresses(text: str) -> str:
    """The text with the name and password taken out of every address in it."""
    return _QUOTED.sub(r"\1", _WORD.sub(_word, text))


def plain_address(url: str) -> str:
    """One address without a name and password in it, to keep and to show, also where the http:// was forgotten or the
    password has a space."""
    head, sep, rest = url.rpartition("@")
    return (re.match(r"(https?://)?", head, re.I)[0] + rest) if sep else url


def _traceback(e: BaseException, seen: frozenset = frozenset()) -> str:
    """The error's traceback as Python writes it, with what(e) in place of each message."""
    seen |= {id(e)}
    before = e.__cause__ or (None if e.__suppress_context__ else e.__context__)
    out = ""
    if before is not None and id(before) not in seen:
        out = _traceback(before, seen) + ("\n\nThe above exception was the direct cause of the following exception:\n\n"
                                          if e.__cause__ else
                                          "\n\nDuring handling of the above exception, another exception occurred:\n\n")
    out += "Traceback (most recent call last):\n" + "".join(traceback.format_tb(e.__traceback__)) + what(e)
    for one in getattr(e, "exceptions", ()):  # a group's own errors
        out += "\n" + _traceback(one, seen)
    return out


OWN_NAMES: set[str] = set()  # the tools and kinds of request that the MCP server has, which it puts here
_FILLED_IN = re.compile(r"%[-#0 +]*\d*(?:\.\d+)?[a-zA-Z]")


def _without_sent(r: logging.LogRecord) -> None:
    """Take out of a line of the MCP library what an app sent. What it filled in itself comes after a colon."""
    args = r.args if isinstance(r.args, tuple) else (r.args,) if r.args else ()
    r.args = tuple(x if isinstance(x, str) and x in OWN_NAMES else "(left out)" for x in args)
    r.msg = _FILLED_IN.sub("%s", str(r.msg)) if args else re.split(r"[:'\"]", str(r.msg), maxsplit=1)[0]
    if r.msg.count("%s") != len(r.args):
        r.msg, r.args = "a line that couldn't be read", ()


def _short(said: str) -> str:
    """The first line of what asyncio logs, up to the task or the call: it goes on with that, which quotes the error."""
    first = said.partition("\n")[0]
    return re.split(r"(?<=Exception in callback) | ?<", first, maxsplit=1)[0]


def _record(*args, **kwargs) -> logging.LogRecord:
    """A log record without the passwords of addresses and the messages of errors, and a request's without its query."""
    r = logging.LogRecord(*args, **kwargs)
    if r.name == "httpx" and isinstance(r.args, tuple) and len(r.args) == 5:  # its line of a request ends in the server's words
        r.args = (*r.args[:4], responses.get(r.args[3], ""))
    if r.exc_info and r.exc_info[1] is not None:
        r.exc_text = clean_addresses(_traceback(r.exc_info[1]))  # formatters use it as it is
    if r.name.partition(".")[0] == "telethon":  # what would fill its lines are ids, requests and what the server sent
        r.msg, r.args = str(r.msg), ()
        return r
    if r.name.partition(".")[0] == "mcp":
        _without_sent(r)
        return r
    if r.name == "uvicorn.access":  # a request to this app, whose formatter needs the arguments
        if isinstance(r.args, tuple) and len(r.args) == 5:
            r.args = (*r.args[:2], str(r.args[2]).partition("?")[0], *r.args[3:])
        return r
    try:
        said = r.getMessage()
    except Exception:  # arguments that don't fit: logging reports it when it writes the line
        return r
    if (clean := clean_addresses(_short(said) if r.name == "asyncio" else said)) != said:
        r.msg, r.args = clean, ()
    return r


def _uncaught(kind, e, tb) -> None:
    sys.stderr.write(clean_addresses("".join(traceback.format_exception(kind, e, tb))))


def _uncaught_in_thread(args) -> None:
    """A thread of a running container, so without the message, as in the rest of the log."""
    if args.exc_type is not SystemExit:
        said = args.exc_type.__name__ if args.exc_value is None else clean_addresses(_traceback(args.exc_value))
        sys.stderr.write(f"Exception in thread {args.thread.name if args.thread else '?'}:\n{said}\n")


def _unraisable(args) -> None:
    """An error where nothing can catch it, as when an object is thrown away. The object isn't named, as its repr can quote."""
    said = args.exc_type.__name__ if args.exc_value is None else clean_addresses(_traceback(args.exc_value))
    sys.stderr.write(f"Exception that nothing could catch:\n{said}\n")


def setup() -> None:
    """Log to stderr, as every command does. The passwords are taken out as each record is made, so this also holds for
    loggers with handlers of their own, such as uvicorn's, and for the error that ends the process or a thread."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.setLogRecordFactory(_record)
    logging.getLogger("telethon").setLevel(logging.WARNING)
    sys.excepthook = _uncaught
    threading.excepthook = _uncaught_in_thread
    sys.unraisablehook = _unraisable


def what(e: BaseException) -> str:
    """The error's class, and the SQLSTATE code for a database error: "UniqueViolation (23505)"."""
    state = getattr(e, "sqlstate", None)
    return f"{type(e).__name__} ({state})" if state else type(e).__name__


def where(e: BaseException) -> str:
    """The traceback's frames (files, lines and code), without the message, for the line after what(e)."""
    return "".join(traceback.format_tb(e.__traceback__)).rstrip()
