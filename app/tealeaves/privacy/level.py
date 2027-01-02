"""The privacy level of each way out (#595): what has to hold before text from your conversations may leave.

There are two ways out, and each has a level of its own: the outside model, and the apps that connect to tealeaves, which
share theirs. Every install starts on Careful, and only an admin who proves who they are again can raise a level
(api/pages/privacy_level.py). A line in the server's environment wins over the page, as for every setting.

1. careful: every check of the privacy gate has to pass (gate.status).
2. own_decision, called "My own decision": the same checks replace names, and those that are switched on have to work, but how
   many names they caught on your own chats doesn't decide any more: a low figure, an old one or none lets text go. A check
   that is switched off isn't asked for.
3. as_written, called "As written": nothing is replaced and no check is asked for, but for the names of people you forgot or keep
   out, which become [NAME] (Anonymiser.as_written). That makes a payload of a type of its own, AsWritten, which the doors in
   outbound.py take only while this level is on. The reviewing model's label tasks go out with stand-ins all the same.

The level is read from the database each time it is asked for, and never from the settings that a job has held since it
started, so going back to Careful holds for the very next request. The gate itself knows no levels: gate.status says what
passes, and here is which of its answers stop the sending.

Nobody's level lifts what isn't one of those checks: whom you keep out or forgot is never sent, the first request of each
kind asks, and the budget and the list of what was sent hold. Your own model has no level: outside your network it always gets
stand-ins. Anything this can't read is Careful.
"""
from __future__ import annotations

import logging

from .. import config as cfg
from . import gate
from .as_written import AsWritten, left_out_now

log = logging.getLogger(__name__)

CAREFUL, OWN_DECISION, AS_WRITTEN = 1, 2, 3
LEVELS = {"careful": CAREFUL, "own_decision": OWN_DECISION, "as_written": AS_WRITTEN}  # as the setting has them
NAMES = {CAREFUL: "Careful", OWN_DECISION: "My own decision", AS_WRITTEN: "As written"}
WAYS = {"outside": "analysis.outside.privacy_level", "apps": "mcp.privacy_level"}
TITLES = {"outside": "the outside model", "apps": "connected apps"}


class Changed(PermissionError):
    """The level went back, a check was switched on, or somebody was forgotten, while a text was made ready: it is made again, and nothing was sent."""


def of(c: cfg.Config, way: str) -> int:
    """The level in these settings. Config.load has made anything it can't read careful; this does the same for a Config
    that was made in another way."""
    value = c.get(WAYS[way])
    return LEVELS.get(value, CAREFUL) if isinstance(value, str) else CAREFUL


def now(conn, way: str) -> int:
    return of(cfg.Config.load(conn), way)


def stops(check: dict, level: int) -> bool:
    """Whether a check of gate.status keeps text here on this level."""
    if check["ok"]:
        return False
    if level < OWN_DECISION:
        return True
    if level >= AS_WRITTEN:  # whom you forgot is never sent, and nobody can say now whether such a name is in a text
        return check["key"] == "forgotten_names"
    # The measurement is what the level is about. Where your own model runs matters only to the extra check, which says so
    # itself while it is on. And "off" is your own choice, unlike one that is down.
    return not (check["key"] in ("recall", "reader") or (check["key"] in ("name_model", "extra_check") and check["state"] == "off"))


def narrow(st: dict, level: int) -> dict:
    """What gate.status said, with only the checks that stop the sending on this level, for gate.reasons."""
    stopping = [ch for ch in st["checks"] if stops(ch, level)] if level >= OWN_DECISION else st["checks"]
    return {"open": st["open"] if level < OWN_DECISION else not stopping, "checks": stopping, "level": level}


def status(conn, c: cfg.Config, way: str, most: int = AS_WRITTEN, without: frozenset[str] = frozenset()) -> dict:
    """gate.status on the level that this way out has now, or on most, for what gets stand-ins on a higher one too. without: checks that
    aren't asked for, as the measurement for what stays on your network (app_messages.py)."""
    st = gate.status(conn, c)
    if without:
        checks = [ch for ch in st["checks"] if ch["key"] not in without]
        st = {**st, "checks": checks, "open": all(ch["ok"] for ch in checks)}
    return narrow(st, min(now(conn, way), most))


def fits(conn, clean, way: str, opened: int | None = None) -> int:
    """The level that a text which was made ready may leave on now. One with stand-ins got each check that is switched on at this
    moment, as a job can hold older settings, and, on level 1, every check that the measurement counts, and never leaves on more than
    level 2. One as written (AsWritten) needs level 3 to be on still. opened: the level that the gate was
    open on, as on a lower one other checks could have shut it. Changed when it was made for a level, or with switches, that no
    longer hold; outbound.NotAllowed is for one that was never made ready to leave."""
    from ..chats import hold_people

    c = cfg.Config.load(conn)
    level = of(c, way)
    if isinstance(clean, AsWritten):
        hold_people(conn)  # nobody is forgotten until this commits
        if clean.left_out != left_out_now(conn):
            raise Changed("somebody was forgotten or kept out while this was made ready")
        fit = level >= AS_WRITTEN
    else:
        # On Careful by what counts as every check now: one made ready without a model of your own isn't enough once there is one (#8)
        fit = clean.left_on is not None and clean.left_on >= gate.left_on(c, way) and (
            level >= OWN_DECISION or clean.every_check and clean.left_on >= gate.all_of_them(c))
    if fit and (opened is None or level >= opened):
        return level if isinstance(clean, AsWritten) else min(level, OWN_DECISION)
    raise Changed("the privacy level or a check was changed while this was made ready")


def ways(c: cfg.Config) -> list[dict]:
    """Each way out with its level, for the pages. line: the variable that sets it, if one does."""
    return [{"way": way, "to": TITLES[way], "level": of(c, way), "name": NAMES[of(c, way)], "as_written": of(c, way) >= AS_WRITTEN, "line": c.env.get(key)}
            for way, key in WAYS.items()]


def raised(conn, c: cfg.Config) -> list[dict]:
    """The ways out that aren't on Careful, which Settings, Requests and Status say at the top. The outside one is called by the
    provider in use."""
    from .. import outside_key

    return [w | ({"to": outside_key.in_use(conn, c)} if w["way"] == "outside" else {}) for w in ways(c) if w["level"] > CAREFUL]


def choose(conn, way: str, value: str, who: str | int = "") -> None:
    """Set a level. Who may raise one is the page's to ask. who: the account that does it, for the log."""
    if value not in LEVELS:
        raise ValueError("no such level")
    before = of(cfg.Config.load(conn), way)
    cfg.set_ui_setting(conn, WAYS[way], value)
    if way == "apps" and (before >= AS_WRITTEN) != (LEVELS[value] >= AS_WRITTEN):  # what apps search was made for the other one
        from .. import app_messages  # here: it reads this module while it loads
        app_messages.clear(conn)
        app_messages.queue(conn)
    log.warning("the privacy level for %s is %s now, set by account %s", TITLES[way], NAMES[LEVELS[value]], who or "unknown")
