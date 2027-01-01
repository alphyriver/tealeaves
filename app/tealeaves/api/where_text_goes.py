"""The table of where text from your chats can go, for Settings, Sharing (#595): each way, what it gets with the settings of now,
which limit holds there, and what was used this month.

The monthly budget counts the outside model alone. Your own model can run at an address outside your network too, and each of its
requests can cost money there, so the table says beside it that the budget doesn't hold there.
"""
from __future__ import annotations

import os
from datetime import datetime

from .. import config as cfg
from .. import models
from ..privacy import gate, level, outbound
from . import settings_page


def month_start(conn, c) -> datetime:
    """When this month began, where you are."""
    tz = cfg.tz_name(c)
    return conn.execute("SELECT date_trunc('month', now() AT TIME ZONE %s) AT TIME ZONE %s", (tz, tz)).fetchone()[0]


def _tokens(n: int) -> str:
    return f"{n:,} tokens" if n else "Nothing"


def limit(tokens: int) -> str:
    return f"{tokens:,} tokens a month" if tokens else "No limit"


def _joined(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _own(conn, c, since) -> dict:
    """Your own reading model. The search model beside it is never asked at an address outside your network."""
    row = {"id": "own", "name": "Your own model", "at": "", "gets": "Nothing, as none is set up", "limit": "", "used": ""}
    if not models.set_up(conn, c):
        return row
    place = "lan" if os.environ.get("TEALEAVES_DEMO") == "1" else gate.reader_place(c)
    read = conn.execute("""SELECT coalesce(sum(coalesce(prompt_tokens, 0) + coalesce(completion_tokens, 0)), 0) FROM llm_usage
                           WHERE route = 'local' AND job_type IS DISTINCT FROM 'embed' AND at >= %s""", (since,)).fetchone()[0]
    names = place == "lan" and c.get("analysis.own_model_reads") != "stand_ins"
    return row | {"at": {"lan": "On your network", "outside": "Outside your network"}.get(place, "Where it runs isn't known"),
                  "gets": "Your chats, with the real names" if names else "Your chats, with stand-ins",
                  "limit": "None" if place == "lan" else "None here. The monthly budget doesn't count it, so set a limit with its provider.",
                  "used": _tokens(read)}


def _outside(conn, c) -> dict:
    theirs = [words for job, words in settings_page.ROUTE_ROWS if cfg.route(c, job) == "outside"]
    row = {"id": "outside", "name": "Outside model", "at": "", "limit": "", "used": _tokens(outbound.month_tokens(conn))}
    if not cfg.outside_enabled(c):
        return row | {"gets": "Nothing, as sending is off"}
    row["limit"] = limit(int(c.get("analysis.outside.monthly_token_budget") or 0))
    if not theirs:
        return row | {"gets": "Nothing, as no job is set to use it"}
    on = level.of(c, "outside")
    return row | {"at": f"Privacy level: {level.NAMES[on]}",
                  "gets": f"What these jobs read, {'with the real names' if on == level.AS_WRITTEN else 'with stand-ins'}: {_joined(theirs)}"}


def _apps(conn, c, since) -> dict:
    """The requests of connected apps that were answered. Their records are kept for some days, which can be less than a month."""
    days = int(c.get("mcp.calls_keep_days") or 0)
    n, apps = conn.execute("""SELECT (SELECT count(*) FROM mcp_calls WHERE status = 'ok' AND at >= %s),
                                     EXISTS (SELECT 1 FROM mcp_tokens WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()))""",
                           (since,)).fetchone()
    used = f"{n:,} answer{'s' if n != 1 else ''}" if n else "Nothing"
    row = {"id": "apps", "name": "Connected apps", "at": "", "limit": "",
           "used": used + (f" in the last {days} days" if 0 < days < 31 else "")}
    if not c.get("mcp.enabled", True):
        return row | {"gets": "Nothing, as their server is off"}
    if not (apps or c.get("mcp.server_token", True) and cfg.read_secret("mcp_token", required=False)):
        return row | {"gets": "Nothing, as none is connected"}
    on = level.of(c, "apps")
    return row | {"at": f"Privacy level: {level.NAMES[on]}",
                  "gets": f"What they ask for, {'with the real names' if on == level.AS_WRITTEN else 'with stand-ins'}",
                  "limit": f"{int(c.get('mcp.rate_limit_per_minute') or 60):,} requests a minute for each app"}


def rows(conn, c: cfg.Config) -> list[dict]:
    since = month_start(conn, c)
    return [_own(conn, c, since), _outside(conn, c), _apps(conn, c, since)]
