"""A reminder to look at your follow-ups (#593). Here: an entry for the calendar that you use already, as an iCalendar file
(RFC 5545). tealeaves makes the file and sends it nowhere. It holds the word "Follow-ups", when to remind you, and the
address of the page with the next three, never a name, a text or how many there are."""
from __future__ import annotations

import ipaddress
import re
import uuid
from datetime import datetime, time, timedelta, timezone
from urllib.parse import urlsplit

DAYS = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday", "SA": "Saturday", "SU": "Sunday"}
USUAL = (("SU",), time(18, 0))  # once a week: one that comes daily is soon swiped away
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
