"""A reminder to look at your follow-ups (#593), in one of two ways.

- **An entry for the calendar** that you use already, as an iCalendar file (RFC 5545). tealeaves makes the file and sends it nowhere.
  It holds the word "Follow-ups", when to remind you, and the address of the page with the next three, never a name, a text or
  how many there are.
- **A message** to your phone or by email, through the service whose address you give (notify.py). It holds how many things there
  are and the same link, and nothing else. The importer sends it, in a thread of its own (run), as an import can take hours: it has
  session.key and goes to the internet already. At most one a day, and none when there is nothing to follow up.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import threading
import uuid
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg, db, follow_ups, logs, notify

log = logging.getLogger(__name__)

DAYS = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday", "SA": "Saturday", "SU": "Sunday"}
USUAL = (("SU",), time(18, 0))  # once a week: one that comes daily is soon swiped away
MORNING = time(8, 0)
PAGE = "/follow-ups/next"
ADDRESS_MOST = 200


def link(address: str) -> str:
    """The page with the next three, at the address under which the owner reaches tealeaves, written in one way whatever way it was
    typed. ValueError when that isn't the address of a website: http or https and a host, perhaps with a port, and nothing else
    that could hold a password or a search."""
    try:
        at = urlsplit(address.strip())
        host, port = at.hostname or "", at.port
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host)}]"
        else:
            host = host.encode("idna").decode()  # a name with other letters, as the browser asks for it
        ok = at.scheme in ("http", "https") and at.path in ("", "/") and not (at.query or at.fragment or "@" in at.netloc) \
            and len(address) <= ADDRESS_MOST and address.strip().isprintable() and (host[0] == "[" or re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", host))
    except (ValueError, IndexError):  # a port that is none, half an IPv6 address, or no host at all
        ok = False
    if not ok:
        raise ValueError("give the address that you open tealeaves with, such as https://tealeaves.example.com")
    return f"{at.scheme}://{host}{f':{port}' if port not in (None, {'http': 80, 'https': 443}[at.scheme]) else ''}{PAGE}"


def calendar_entry(days: list[str], at: time, address: str, now: datetime) -> str:
    """The file: an entry that repeats on these days (keys of DAYS) at this time, with an alarm. Its time names no zone,
    which means that of wherever the device is; some calendars take their own zone. now: in the owner's time zone; the first one is the next of these days from then on. One made again for the same address
    takes the place of the earlier one in a calendar that goes by the entry's id."""
    days = [d for d in DAYS if d in days]
    if not days:
        raise ValueError("tick at least one day")
    url = link(address)
    first = next(day for n in range(8) if list(DAYS)[(day := datetime.combine(now.date() + timedelta(days=n), at)).weekday()] in days
                 and day > now.replace(tzinfo=None))
    stamp = now.astimezone(timezone.utc)
    return "".join(_fold(line) + "\r\n" for line in (
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tealeaves//Follow-ups//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
        f"UID:{uuid.uuid5(uuid.NAMESPACE_URL, url)}", f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}", f"SEQUENCE:{int(stamp.timestamp())}",
        f"DTSTART:{first:%Y%m%dT%H%M%S}", "DURATION:PT15M", f"RRULE:FREQ=WEEKLY;BYDAY={','.join(days)}",
        "SUMMARY:Follow-ups", f"DESCRIPTION:{_text(url)}", f"URL:{url}", "TRANSP:TRANSPARENT", "CLASS:PRIVATE",
        # A length of time, as some calendars leave out an alarm that gives a moment
        "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Follow-ups", "TRIGGER:PT0S", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR"))


def _text(value: str) -> str:
    for c in "\\;,":
        value = value.replace(c, "\\" + c)
    return value


def _fold(line: str) -> str:
    """A line may have 75 characters; a longer one goes on in the next, after a space."""
    return "\r\n ".join([line[:75], *(line[i:i + 74] for i in range(75, len(line), 74))])


# ---------------------------------------------------------------- the message

LATE = timedelta(hours=3)  # one that the server was off for is sent up to so long after its time, and then not that day
AGAIN = (timedelta(minutes=10), timedelta(hours=1))  # after a try that failed; after the last one it is given up for the day
TAKEN = timedelta(minutes=5)  # one that was taken so long ago and says nothing was cut short, as a try lasts a minute at most
WAITS = timedelta(minutes=10)  # a test that nobody sent in that time isn't sent any more
NO_KEY = "no_key"  # session.key was replaced, so the address can't be read
KEPT_DAYS = 90


def _fernet() -> Fernet:
    """SecretMissing also where session.key holds something else than a key: the library says so in words of its own."""
    try:
        return Fernet(cfg.read_secret("session.key").encode())
    except ValueError:
        raise cfg.SecretMissing("session.key isn't a key") from None


def _row(conn) -> tuple:
    """(enabled, days, at, due_at, base_url, service, address_enc), and what the page begins with before anything is saved."""
    return conn.execute("SELECT enabled, days, at, due_at, base_url, service, address_enc FROM reminder").fetchone() \
        or (False, *USUAL, MORNING, None, None, None)


def load(conn) -> dict:
    """What is set, without the address: {"enabled", "days", "at", "due_at", "base_url", "service", "readable"}. readable: whether the
    address can be read with the session.key that is here."""
    row = _row(conn)
    return dict(zip(("enabled", "days", "at", "due_at", "base_url", "service"), row)) | {"readable": bool(row[6]) and _address(row[6]) is not None}


def _address(enc) -> str | None:
    try:
        return _fernet().decrypt(bytes(enc)).decode()
    except (InvalidToken, ValueError, OSError, cfg.SecretMissing):
        return None


def save(conn, enabled: bool, days: list[str], at: time, due_at: time, base_url: str, address: str = "") -> None:
    """Set it. address: a new one, or "" to keep the one that is there. ValueError, in words for the page, for what can't be."""
    days = [d for d in DAYS if d in days]
    base_url = link(base_url).removesuffix(PAGE)
    service = notify.name(address) if address.strip() else None
    conn.execute("INSERT INTO reminder DEFAULT VALUES ON CONFLICT DO NOTHING")
    was = conn.execute("SELECT address_enc FROM reminder FOR UPDATE").fetchone()[0]
    if enabled and not service and (was is None or _address(was) is None):
        raise ValueError("give the address of the service that it goes to")
    conn.execute("""UPDATE reminder SET enabled = %s, days = %s, at = %s, due_at = %s, base_url = %s, service = coalesce(%s, service),
                      address_enc = coalesce(%s, address_enc), updated_at = now()""",
                 (enabled, days, at, due_at, base_url, service, _fernet().encrypt(address.strip().encode()) if service else None))


def remove_address(conn) -> None:
    """Take the address away, and with it switch the message off."""
    conn.execute("UPDATE reminder SET enabled = false, service = NULL, address_enc = NULL, updated_at = now()")


def ask_for_test(conn) -> None:
    """A test, which the importer sends within seconds: the number that the day's message would have now, also when it is 0. One that
    waits already is enough."""
    conn.execute("DELETE FROM reminder_messages WHERE day IS NULL AND next_at < now() - %s", (WAITS,))
    conn.execute("""INSERT INTO reminder_messages (next_at) SELECT now() WHERE NOT EXISTS (
                      SELECT 1 FROM reminder_messages WHERE day IS NULL AND next_at IS NOT NULL)""")


def last(conn, test: bool) -> dict | None:
    """The newest test, or the newest message of a day, since the reminder was last set: {"day", "tries", "result", "at", "waits" (until
    when, for the next try)}. result: None while it is on its way; one that was cut short had no answer."""
    row = conn.execute("""SELECT day, tries, CASE WHEN next_at IS NULL AND tried_at < now() - %s THEN coalesce(result, 'no_answer') ELSE result END,
                                 coalesce(tried_at, asked_at), next_at
                          FROM reminder_messages WHERE (day IS NULL) = %s AND NOT (day IS NULL AND coalesce(next_at < now() - %s, false))
                            AND coalesce(tried_at, asked_at) >= coalesce((SELECT updated_at FROM reminder), '-infinity')
                          ORDER BY id DESC LIMIT 1""", (TAKEN, test, WAITS)).fetchone()
    return row and dict(zip(("day", "tries", "result", "at", "waits"), row))


WENT_WRONG = {notify.NO_ANSWER: "the service didn't answer", notify.REFUSED: "the service refused it, or the address isn't right",
              NO_KEY: "the address can't be read with this session.key, so enter it again"}


def in_words(conn) -> dict:
    """What is set, for Settings: {"on", "text", "wrong": why the last message of a day didn't arrive, or ""}."""
    r, newest = load(conn), last(conn, False)
    if not r["enabled"]:
        return {"on": False, "text": "Off", "wrong": ""}
    days = "Every day" if len(r["days"]) == len(DAYS) else " and ".join(", ".join(DAYS[d] + "s" for d in DAYS if d in r["days"]).rsplit(", ", 1))
    due = f"at {r['due_at']:%H:%M} on a day when something is due"
    text = f"{days} at {r['at']:%H:%M}, and {due}" if r["days"] else due[0].upper() + due[1:]
    wrong = NO_KEY if not r["readable"] else newest and not newest["waits"] and newest["result"]
    return {"on": True, "text": f"{text}, to {r['service']}", "wrong": WENT_WRONG.get(wrong, "")}


def _due_today(conn, today: date) -> int:
    """How many have today as their date: yours that are due, and those that you put off until today."""
    return follow_ups.for_today(conn, today)


def _message(conn, now: datetime, test: bool = False) -> tuple[int, bool] | None:
    """(How many, whether that is those due today) for the message of this day as it is now, or None when there is nothing to say."""
    days = _row(conn)[1]
    if list(DAYS)[now.weekday()] in days or test:
        if n := follow_ups.next_ones(conn, now)["shown"]:
            return n, False
    if n := _due_today(conn, now.date()):
        return n, True
    return (0, False) if test else None


def plan(conn, now: datetime) -> bool:
    """Put today's message on the list when its time has come: on a day that you ticked, and on the morning of a day on which something
    is due; at the earlier of the two when both are. now: in the owner's time zone."""
    enabled, days, at, due_at, *_ = _row(conn)
    times = [at] if list(DAYS)[now.weekday()] in days else []
    times = [t for t in (*times, due_at) if timedelta() <= now - datetime.combine(now.date(), t, now.tzinfo) <= LATE] if enabled else []
    if not times or conn.execute("SELECT 1 FROM reminder_messages WHERE day = %s", (now.date(),)).fetchone():
        return False
    if at not in times and not _due_today(conn, now.date()) or not _message(conn, now):
        return False
    conn.execute("DELETE FROM reminder_messages WHERE asked_at < now() - make_interval(days => %s)", (KEPT_DAYS,))
    return conn.execute("INSERT INTO reminder_messages (day, next_at) VALUES (%s, now()) ON CONFLICT (day) DO NOTHING", (now.date(),)).rowcount > 0


def send_next(now: datetime) -> bool:
    """Send one message that is due, if there is one. It is taken first, in a transaction of its own, so that nobody else sends it, and
    what became of it is noted after. Should this stop in between, it isn't sent again, nor is one that may have arrived."""
    with db.tx() as conn:
        conn.execute("DELETE FROM reminder_messages WHERE day IS NULL AND next_at < now() - %s", (WAITS,))
        row = conn.execute("""SELECT id, day, tries + 1 FROM reminder_messages WHERE next_at <= now() ORDER BY day IS NULL DESC, id LIMIT 1
                              FOR UPDATE SKIP LOCKED""").fetchone()
        if row is None:
            return False
        mid, day, tries = row
        enabled, _, _, _, base_url, _, enc = _row(conn)
        what = _message(conn, now, test=day is None)
        if day is not None and day != now.date() and tries > 1:  # the day is over: how the tries before went stays
            conn.execute("UPDATE reminder_messages SET next_at = NULL WHERE id = %s", (mid,))
            return True
        if day is not None and (day != now.date() or not enabled or what is None):  # over, switched off, or done meanwhile
            conn.execute("DELETE FROM reminder_messages WHERE id = %s", (mid,))
            return True
        conn.execute("UPDATE reminder_messages SET next_at = NULL, tries = tries + 1, tried_at = now() WHERE id = %s", (mid,))
        address = enc and _address(enc)
    result = notify.send(address, *what, link(base_url)) if address and base_url else NO_KEY
    log.info("the reminder%s: %s", " (a test)" if day is None else "", {notify.SENT: "sent", NO_KEY: "its address can't be read"}.get(result, "not sent"))
    wait = AGAIN[tries - 1] if day is not None and result in (notify.NO_ANSWER, notify.REFUSED) and tries <= len(AGAIN) else None
    with db.tx() as conn:
        conn.execute("UPDATE reminder_messages SET result = %s, next_at = now() + %s WHERE id = %s",
                     (notify.NO_ANSWER if result == notify.UNCLEAR else result, wait, mid))
    return True


def run(stop: threading.Event, every_s: float = 5, plan_every: int = 12) -> None:
    """The importer's thread for it. A test is sent within seconds; whether a day's message is due is looked at once a minute."""
    n, said = 0, None
    while not stop.wait(every_s):
        try:
            with db.tx() as conn:
                now = datetime.now(cfg.tz(cfg.Config.load(conn)))
                if n % plan_every == 0:
                    plan(conn, now)
            while send_next(now):
                pass
            said = None
        except Exception as e:  # the database is away, for example: said once, and tried again
            if (why := logs.what(e)) != said:
                log.error("the reminder couldn't be looked at: %s", why)
            said = why
        n += 1
