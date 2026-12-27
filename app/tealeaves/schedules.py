"""When each part of tealeaves runs, and in which time zone (#396): the daily pull and the hours for analysis, in the app's
time zone, and the backup service's nightly run, in its own.

The backup service is a container of its own that reads BACKUP_AT and TZ, not config.yaml. It writes both to the
database when it starts (postgres/backup.sh), so the page shows what that service does and not what it should do.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter

from . import config as cfg, rebuild

BACKUP = "backup_schedule"  # in app state: {"at": "02:30", "tz": "UTC"}, and "problem" if it stopped; written by postgres/backup.sh
PULL = "0 3 * * *"
STALE_DAYS = 2  # nights without a try after which the backup service may be gone; a backup this old is a warning on Status


def pull_schedule(c) -> str:
    """The cron line the daily pull goes by; an empty setting is the default."""
    return str(c.get("import.schedule") or PULL)


def next_pull(c, now: datetime) -> datetime | None:
    """When the next daily pull is due, whether or not nightly pulls are on; None for a schedule that can't be read."""
    try:
        return croniter(pull_schedule(c), now).get_next(datetime)
    except ValueError:
        return None


def analysis(c, now: datetime) -> dict | None:
    """The hours for analysis: {"start", "end", "over" (past midnight), "open" (now), "next" (the next change)}; None when
    analysis runs whenever there is work, as it also does between two times that are the same."""
    hours = rebuild.parse_hours(c.get("analysis.llm_hours"))
    if hours is None or hours[0] == hours[1]:
        return None
    is_open = rebuild.in_llm_hours(c, now)
    return {"start": f"{hours[0]:%H:%M}", "end": f"{hours[1]:%H:%M}", "over": hours[1] < hours[0], "open": is_open,
            "next": _next(hours[1] if is_open else hours[0], now)}


def backup(conn, c, now: datetime) -> dict | None:
    """The backup service's own schedule: {"at", "tz", "next" (in the app's zone), "differs" (its clock isn't the app's),
    "failed" (its last try did), "silent" (when it last tried, or said when it runs, if that is STALE_DAYS or more ago:
    it says so once, at its start, and can be gone since)}. None until a backup service has said it. A zone it can't know is UTC to it, and
    "unknown" is its name. Only {"problem"} when the service stopped at a setting it can't use."""
    said = cfg.get_state(conn, BACKUP)
    if isinstance(said, dict) and said.get("problem"):
        return {"problem": str(said["problem"])}
    if not isinstance(said, dict) or not (at := _time(said.get("at"))):
        return None
    name, unknown = str(said.get("tz") or "UTC"), ""
    try:
        zone = ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # no such zone, or a name that isn't one
        name, unknown, zone = "UTC", name, ZoneInfo("UTC")
    # Two names can be one clock (UTC and Etc/UTC); half a year on finds those that part in summer.
    differs = any(day.utcoffset() != day.astimezone(zone).utcoffset() for day in (now, _later(now, 182)))
    last = conn.execute("SELECT status FROM backups WHERE status <> 'running' ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
    seen = conn.execute("SELECT coalesce((SELECT max(started_at) FROM backups), (SELECT updated_at FROM settings WHERE key = %s))",
                        (f"state.{BACKUP}",)).fetchone()[0]
    return {"at": f"{at:%H:%M}", "tz": name, "unknown": unknown, "differs": differs, "failed": last == ("failed",),
            "silent": seen.astimezone(now.tzinfo) if (now - seen).days >= STALE_DAYS else None,
            "next": _next(at, now.astimezone(zone)).astimezone(now.tzinfo)}


def when(then: datetime, now: datetime) -> str:
    """today at 22:00, tomorrow at 03:00, or 3 Jan at 03:00."""
    days = (then.date() - now.date()).days
    return f"{('today', 'tomorrow')[days] if days in (0, 1) else f'{then:%-d %b}'} at {then:%H:%M}"


def _next(at: time, now: datetime) -> datetime:
    then = datetime.combine(now.date(), at, now.tzinfo)
    return then if then > now else datetime.combine(now.date() + timedelta(days=1), at, now.tzinfo)


def _later(now: datetime, days: int) -> datetime:
    return datetime.combine(now.date() + timedelta(days=days), now.time(), now.tzinfo)


def _time(value) -> time | None:
    hours = rebuild.parse_hours(f"{value}-00:00")
    return hours and hours[0]
