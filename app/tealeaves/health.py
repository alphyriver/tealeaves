"""Whether the model servers answer, and have their models (#56). When one doesn't, its jobs pause instead of failing.

The worker marks a model server down when a call through the model gateway can't reach it, puts the job back
without counting the try, and leaves the jobs that need it alone for RETRY_SECONDS before trying one again. The first
call that gets an answer marks it up again, and the paused jobs carry on by themselves. When it was the gateway itself
that didn't answer, its next answer to anything does the same (#408). Status says which, and its
"Check again now" asks the worker to try at once. A model that is only slow doesn't count as down: its server still
lists its models, so the try counts and the job fails after three (#334).

Each server has a state of its own, so the jobs of the others go on (#533). Models at one address share one. KEY holds
for every model: the gateway is down, or the server of the model isn't known, as with a gateway that doesn't list
addresses. A model that its server doesn't have (#428) has a state too, by the gateway's name for it: its jobs wait in the
same way, and one of them tries every minute until it is there.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from . import config as cfg

KEY = "model_server"             # in app state; one server's is this, a colon and its mark (models.address_mark)
MISSING = "model_missing"          # the same, with the gateway's name for the model; its error is the model's own name
RETRY_SECONDS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _when(v) -> datetime | None:
    try:
        return datetime.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def _read(conn, key: str) -> dict:
    raw = cfg.get_state(conn, key, {}) or {}
    return {"down_since": _when(raw.get("down_since")), "checked_at": _when(raw.get("checked_at")),
            "last_ok": _when(raw.get("last_ok")), "error": raw.get("error"), "gateway": bool(raw.get("gateway"))}


def _save(conn, key: str, s: dict) -> None:
    cfg.set_state(conn, key, {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in s.items()})


def _down(conn, key: str, error: str, gateway: bool = False) -> None:
    s = _read(conn, key)
    s.update(down_since=s["down_since"] or _now(), checked_at=_now(), error=(error or "")[:300], gateway=gateway)
    _save(conn, key, s)


def _ok(conn, key: str) -> None:
    s = _read(conn, key)
    if s["down_since"] is None and s["last_ok"] and _now() - s["last_ok"] < timedelta(minutes=1):
        return  # nothing to change, and no need to write on every job
    s.update(down_since=None, checked_at=_now(), last_ok=_now(), error=None, gateway=False)
    _save(conn, key, s)


def _up(conn, key: str) -> None:
    """The server answers, though no model on it did."""
    s = _read(conn, key)
    if s["down_since"]:
        s.update(down_since=None, checked_at=_now(), error=None, gateway=False)
        _save(conn, key, s)


def server_of(conn, alias: str | None) -> str:
    """The key of the state of the server that one of the gateway's names leads to, by the worker's record; KEY when that
    isn't known."""
    from . import models
    mark = (models.recorded(conn).get(alias) or {}).get("at") if alias else None
    return f"{KEY}:{mark}" if mark else KEY


def state(conn, alias: str | None = None) -> dict:
    """{"down_since", "checked_at", "last_ok"} as datetimes (None where unknown), "error" and "gateway", for one of the
    gateway's names, your reading model by default."""
    every = _read(conn, KEY)
    if every["down_since"]:
        return every
    key = server_of(conn, alias or cfg.Config.load(conn).get("analysis.models.local") or "local-reader")
    own = every if key == KEY else _read(conn, key)
    return own if own["down_since"] or own["last_ok"] else every


def ever_answered(conn) -> bool:
    """Whether a model ever answered, or its server ever said that it doesn't have it."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM settings WHERE starts_with(key, %s)
                             OR (key = %s OR starts_with(key, %s)) AND value->>'last_ok' IS NOT NULL)""",
                        (f"state.{MISSING}:", f"state.{KEY}", f"state.{KEY}:")).fetchone()[0]


def server_down_for_all(conn) -> bool:
    """Whether the gateway, or a server that can't be told from the others, is down: then every model is."""
    return _read(conn, KEY)["down_since"] is not None


# Jobs run side by side, so each of these writes in one order: KEY, the servers by their marks, the missing models.

def mark_down(conn, error: str, gateway: bool = False, alias: str | None = None, answered: Iterable[str] = ()) -> None:
    """gateway: the model gateway itself didn't answer. Once the server behind it has failed too, only a model's own
    answer marks that up. alias: the gateway's name for the model that was asked. answered: those that did answer in the
    same job, whose servers are up unless it is this one."""
    key = KEY if gateway else server_of(conn, alias)
    if key == KEY:
        s = _read(conn, KEY)
        _down(conn, KEY, error, gateway and (s["gateway"] or s["down_since"] is None))
    else:
        _up(conn, KEY)  # the gateway said so, and what was noted before the server was known is said by its own state now
    up = {a: server_of(conn, a) for a in answered}
    for server in sorted({key, *up.values()} - {KEY}):
        if server == key:
            _down(conn, server, error)
        else:
            _ok(conn, server)
    for name in sorted({a for a, server in up.items() if server != key} | ({alias} if alias and not gateway else set())):
        found(conn, name)  # a server that is down can't say what it has


def mark_ok(conn, *aliases: str) -> None:
    """A model answered: these ones, where that is known."""
    _ok(conn, KEY)
    for server in sorted({server_of(conn, a) for a in aliases} - {KEY}):
        _ok(conn, server)
    for alias in sorted(aliases):
        found(conn, alias)


def gateway_answered(conn) -> None:
    """The model gateway answered, though no model did: nothing is down any more if only the gateway was."""
    if _read(conn, KEY)["gateway"]:
        _up(conn, KEY)


def only_slow(conn, answered: Iterable[str]) -> None:
    """The gateway is there, only too slow to say where a model runs (#480). answered: the models that did answer in the
    same job, which are up."""
    if answered:
        mark_ok(conn, *answered)
    else:
        gateway_answered(conn)


def gateway_down(conn) -> bool:
    """Whether the model gateway itself isn't answering, as far as is known: then no model does, an outside one neither."""
    s = _read(conn, KEY)
    return s["down_since"] is not None and s["gateway"]


def mark_missing(conn, alias: str, model: str, answered: Iterable[str] = ()) -> None:
    """The server of this model said that it doesn't have it, so it is up. answered: the models that did answer in the
    same job."""
    ok = {server_of(conn, a) for a in answered}
    for key in sorted({KEY, server_of(conn, alias), *ok}):
        (_ok if key in ok else _up)(conn, key)
    for name in sorted(set(answered) - {alias}):
        found(conn, name)
    _down(conn, f"{MISSING}:{alias}", model)


def missing(conn, alias: str) -> str | None:
    """The model behind this name that its server said it doesn't have, or None."""
    s = _read(conn, f"{MISSING}:{alias}")
    return s["error"] if s["down_since"] else None


def found(conn, alias: str) -> None:
    """The model is there now, or the name leads to another one."""
    if missing(conn, alias):
        cfg.clear_state(conn, f"{MISSING}:{alias}")


def forget_others(conn, marks: Iterable[str]) -> None:
    """Drop what is known of servers that no model runs on any more: marks are those in use."""
    conn.execute("DELETE FROM settings WHERE starts_with(key, %s) AND key <> ALL(%s)",
                 (f"state.{KEY}:", [f"state.{KEY}:{m}" for m in marks]))


def waiting(conn, alias: str | None = None) -> bool:
    """True while the model behind this name (your reading model by default) isn't there, or its server or the gateway is
    down, and that was tried less than RETRY_SECONDS ago."""
    states = [state(conn, alias)] + ([_read(conn, f"{MISSING}:{alias}")] if alias else [])
    return any(s["down_since"] and s["checked_at"] and _now() - s["checked_at"] < timedelta(seconds=RETRY_SECONDS)
               for s in states)


def check_now(conn) -> None:
    """Let the worker try a model job at once."""
    for (key,) in conn.execute("SELECT key FROM settings WHERE key = %s OR starts_with(key, %s) OR starts_with(key, %s) "
                               "ORDER BY starts_with(key, %s), key",
                               (f"state.{KEY}", f"state.{KEY}:", *[f"state.{MISSING}:"] * 2)).fetchall():
        s = _read(conn, key.removeprefix("state."))
        if s["down_since"]:
            _save(conn, key.removeprefix("state."), {**s, "checked_at": None})
