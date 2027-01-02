"""Keeps what a provider says out of the model gateway's log, because an error can quote the key that came with the request (#8).

LiteLLM loads this file as it reads its config (litellm_settings.callbacks), and it changes only what is logged. Of a line of its own
loggers the words of the gateway stay, with the file and the line they come from; whatever it filled in is left out. An error
is logged as its class and its HTTP status, without its message and without a traceback, which repeats the message.
"""
import logging
import re
import sys

from litellm.integrations.custom_logger import CustomLogger

_made = logging.getLogRecordFactory()
_FILLED_IN = re.compile(r"%[-#0 +]*\d*(?:\.\d+)?[a-zA-Z]")


def _kinds(error: BaseException | None) -> str:
    """The classes of an error and of those behind it: "RateLimitError 429"."""
    out: list[str] = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen and len(out) < 4:
        seen.add(id(error))
        status = getattr(error, "status_code", None)
        out.append(type(error).__name__ + (f" {status}" if isinstance(status, int) else ""))
        error = error.__cause__ or error.__context__
    return ", from ".join(out)


def _record(*args, **kwargs) -> logging.LogRecord:
    r = _made(*args, **kwargs)
    ours = r.name.startswith("LiteLLM")
    if not ours and not r.exc_info:
        return r
    error = (r.exc_info[1] if isinstance(r.exc_info, tuple) else None) or sys.exc_info()[1]
    # Without arguments the line was put together before it came here, so none of it can be told apart
    said = _FILLED_IN.sub("(left out)", str(r.msg)) if r.args else "the message is left out, as it can quote a key"
    r.msg = f"{said} [{r.filename}:{r.lineno}]" + (f" {kinds}" if (kinds := _kinds(error)) else "")
    r.args, r.exc_info, r.exc_text, r.stack_info = (), None, None, None
    return r


logging.setLogRecordFactory(_record)
handler = CustomLogger()  # LiteLLM wants one; it does nothing
