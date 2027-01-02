"""Starts the model gateway with a log that can't hold a key. A provider can quote the key that came with a request in its error (#8).

    python -P quiet_errors.py --config proxy.yaml --port 4000        the same as: litellm --config proxy.yaml --port 4000

Every line of every logger is replaced by where it was logged, the class of the error and its HTTP status. Nothing that was said is
kept, as any of it may have a value in it. Only LINES pass: the start, the stop and the addresses asked for. What Python itself would
print of an error that nobody caught is replaced too, and print does nothing. QUIET_LOG is set once all that is in place, and the
config hands it to the app, which sends no key from Settings to a gateway that doesn't say so. LiteLLM reads its config after that.
"""
import builtins
import logging
import os
import sys
import threading
import warnings

LINES = ("uvicorn.error", "uvicorn.access")  # at the level INFO alone: an error is logged above it, a request's headers below
_make, _init = logging.Logger.makeRecord, logging.LogRecord.__init__


def kinds(error: BaseException | None) -> str:
    """The classes of an error and of those behind it: "RateLimitError 429"."""
    out: list[str] = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen and len(out) < 4:
        seen.add(id(error))
        status = getattr(error, "status_code", None)
        out.append(type(error).__name__ + (f" {status}" if type(status) is int and 100 <= status <= 599 else ""))
        error = error.__cause__ or error.__context__
    return ", from ".join(out)


def init_record(self, name, level, pathname, lineno, msg, args, exc_info, func=None, sinfo=None, **more):
    """In place of logging.LogRecord.__init__: every line is one, also where no logger made it, as in LiteLLM's own hooks with json_logs."""
    if name not in LINES or level != logging.INFO or exc_info:
        error = (exc_info[1] if isinstance(exc_info, tuple) else None) or sys.exc_info()[1]
        msg = f"{os.path.basename(str(pathname))}:{lineno} {kinds(error)}".strip() + " (the message is left out, as it can quote a key)"
        args = ()
    _init(self, name, level, pathname, lineno, msg, args, None, func)


def make_record(self, name, level, fn, lno, msg, args, exc_info, func=None, extra=None, sinfo=None):
    """In place of logging.Logger.makeRecord, which every logger uses: without extra, as a formatter may print it."""
    return _make(self, name, level, fn, lno, msg, args, exc_info, func)


def copy_record(said: dict) -> logging.LogRecord:
    """In place of logging.makeLogRecord, which sets whatever it is given after the line is made."""
    return logging.LogRecord(str(said.get("name")), said.get("levelno") or 0, str(said.get("pathname")), said.get("lineno") or 0, "", (), None)


def uncaught(error: BaseException | None) -> None:
    if not isinstance(error, SystemExit):
        sys.stderr.write(f"stopped on {kinds(error) or 'an error'} (the message is left out, as it can quote a key)\n")


def quiet() -> None:
    logging.LogRecord.__init__ = init_record
    logging.Logger.makeRecord = make_record
    logging.makeLogRecord = copy_record
    sys.excepthook = lambda kind, error, tb: uncaught(error)
    threading.excepthook = lambda it: uncaught(it.exc_value)
    sys.unraisablehook = lambda it: uncaught(it.exc_value)
    warnings.showwarning = lambda message, category, filename, lineno, file=None, line=None: sys.stderr.write(
        f"{category.__name__} {os.path.basename(filename)}:{lineno}\n")
    builtins.print = lambda *args, **kwargs: None
    os.environ["QUIET_LOG"] = "yes"


quiet()  # not only as the main program: a process that this one starts imports the file again
if __name__ == "__main__":
    from litellm.proxy.proxy_cli import run_server

    quiet()  # LiteLLM can set hooks of its own as it is loaded
    run_server()
