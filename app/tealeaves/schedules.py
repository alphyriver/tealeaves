"""When each part of tealeaves runs, and in which time zone (#396): the daily pull and the hours for analysis, in the app's
time zone, and the backup service's nightly run, in its own.

The backup service is a container of its own that reads BACKUP_AT and TZ, not config.yaml. It writes both, and the moment
of its next run, to the database (postgres/backup.sh), so the page shows what that service does and not what it should do.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from croniter import croniter

from . import config as cfg, rebuild

# In app state, written by postgres/backup.sh every night anew: {"at": "02:30", "tz": "UTC", "known" (whether that container
# knows the zone), "next" (its next run, in seconds since 1970), "offsets" (its clock's from UTC then and half a year on,
# "+0100")}, and "problem" if it stopped.
BACKUP = "backup_schedule"
PULL = "0 3 * * *"
# A row with a backup that can be restored: one that is done, and one whose daily copy is good though its weekly one failed.
BACKED_UP = "(status = 'done' OR file IS NOT NULL)"
STALE_DAYS = 2  # nights without a word after which the backup service may be gone; a backup this old is a warning on Status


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
    "failed" (its last try did), "silent" (when it last said that it runs, if that is STALE_DAYS or more ago)}. None until a
    backup service has said it. A zone it doesn't know is UTC to it, and "unknown" is its name. Only {"problem"} when the
    service stopped at a setting it can't use."""
    said = cfg.get_state(conn, BACKUP)
    if isinstance(said, dict) and said.get("problem"):
        return {"problem": str(said["problem"])}
    if not isinstance(said, dict) or not (at := _time(said.get("at"))) or not isinstance(said.get("next"), int):
        return None
    tz = str(said.get("tz") or "UTC")
    name, unknown = (tz, "") if said.get("known") else ("UTC", tz)
    due = datetime.fromtimestamp(said["next"], now.tzinfo)
    # Two names can be one clock (UTC and Etc/UTC); half a year on finds those that part in summer.
    differs = said.get("offsets") != [f"{day:%z}" for day in (due, datetime.fromtimestamp(said["next"] + 182 * 86400, now.tzinfo))]
    while due <= now:  # tonight's is being made, and it says the next one when it is done
        due += timedelta(days=1)
    last = conn.execute(f"""SELECT CASE WHEN status = 'done' THEN '' WHEN {BACKED_UP} THEN 'weekly' ELSE 'failed' END FROM backups
                            WHERE status <> 'running' ORDER BY started_at DESC, id DESC LIMIT 1""").fetchone()
    # its own word, not the last backup: one made by hand says nothing of this service, and one that is back has none yet
    seen = conn.execute("SELECT updated_at FROM settings WHERE key = %s", (f"state.{BACKUP}",)).fetchone()[0]
    return {"at": f"{at:%H:%M}", "tz": name, "unknown": unknown, "differs": differs, "wrong": last[0] if last else "",
            "silent": seen.astimezone(now.tzinfo) if (now - seen).days >= STALE_DAYS else None,
            "next": due}


def when(then: datetime, now: datetime) -> str:
    """today at 22:00, tomorrow at 03:00, or 3 Jan at 03:00."""
    days = (then.date() - now.date()).days
    return f"{('today', 'tomorrow')[days] if days in (0, 1) else f'{then:%-d %b}'} at {then:%H:%M}"


def _next(at: time, now: datetime) -> datetime:
    then = datetime.combine(now.date(), at, now.tzinfo)
    return then if then > now else datetime.combine(now.date() + timedelta(days=1), at, now.tzinfo)


def _time(value) -> time | None:
    hours = rebuild.parse_hours(f"{value}-00:00")
    return hours and hours[0]
