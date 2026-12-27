"""Whether the model server answers (#56). When it doesn't, summaries pause instead of failing.

The worker marks the model server down when a call through the model gateway can't reach it, puts the job back
without counting the try, and leaves model jobs alone for RETRY_SECONDS before trying one again. The first call
that gets an answer marks it up again, and the paused jobs carry on by themselves. When it was the gateway itself that
didn't answer, its next answer to anything does the same (#408). Status says which, and its
"Check again now" asks the worker to try at once. A model that is only slow doesn't count as down: its server still
lists its models, so the try counts and the job fails after three (#334).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import config as cfg

KEY = "model_server"
RETRY_SECONDS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _when(v) -> datetime | None:
    try:
        return datetime.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def state(conn) -> dict:
    """{"down_since", "checked_at", "last_ok"} as datetimes (None where unknown), and "error"."""
    raw = cfg.get_state(conn, KEY, {}) or {}
    return {"down_since": _when(raw.get("down_since")), "checked_at": _when(raw.get("checked_at")),
            "last_ok": _when(raw.get("last_ok")), "error": raw.get("error"), "gateway": bool(raw.get("gateway"))}


def _save(conn, s: dict) -> None:
    cfg.set_state(conn, KEY, {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in s.items()})


def mark_down(conn, error: str, gateway: bool = False) -> None:
    """gateway: the model gateway itself didn't answer. Once the server behind it has failed too, only a model's own
    answer marks it up."""
    s = state(conn)
    s["gateway"] = gateway and (s["gateway"] or s["down_since"] is None)
    s.update(down_since=s["down_since"] or _now(), checked_at=_now(), error=(error or "")[:300])
    _save(conn, s)


def mark_ok(conn) -> None:
    s = state(conn)
    if s["down_since"] is None and s["last_ok"] and _now() - s["last_ok"] < timedelta(minutes=1):
        return  # nothing to change, and no need to write on every job
    s.update(down_since=None, checked_at=_now(), last_ok=_now(), error=None, gateway=False)
    _save(conn, s)


def gateway_answered(conn) -> None:
    """The model gateway answered, though no model did: nothing is down any more if only the gateway was."""
    s = state(conn)
    if s["down_since"] and s["gateway"]:
        s.update(down_since=None, checked_at=_now(), error=None, gateway=False)
        _save(conn, s)


def waiting(conn) -> bool:
    """True while the model server is down and was tried less than RETRY_SECONDS ago."""
    s = state(conn)
    return bool(s["down_since"] and s["checked_at"] and _now() - s["checked_at"] < timedelta(seconds=RETRY_SECONDS))


def check_now(conn) -> None:
    """Let the worker try a model job at once."""
    s = state(conn)
    if s["down_since"]:
        s["checked_at"] = None
        _save(conn, s)
