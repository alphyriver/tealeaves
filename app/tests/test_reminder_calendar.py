"""The entry for your calendar that reminds you of your follow-ups (#593): what is in the file, and nothing more."""
import os
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from tealeaves import reminder

AT = datetime(2026, 12, 30, 18, 0, tzinfo=ZoneInfo("Asia/Tokyo"))  # a Wednesday
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _read(text: str) -> dict:
    """The entry's fields, read as a calendar does: lines end in CRLF and have at most 75 characters, and one that begins with a
    space goes on with the one before."""
    lines = text.split("\r\n")
    assert lines.pop() == "" and "\n" not in "".join(lines) and max(map(len, lines)) <= 75
    lines = re.sub("\n ", "", "\n".join(lines)).split("\n")
    assert lines[0] == "BEGIN:VCALENDAR" and lines[-1] == "END:VCALENDAR"
    event = lines[lines.index("BEGIN:VEVENT") + 1:lines.index("END:VEVENT")]
    alarm = event[event.index("BEGIN:VALARM") + 1:event.index("END:VALARM")]
    return dict(line.split(":", 1) for line in event if line not in alarm) | {"alarm": dict(line.split(":", 1) for line in alarm)}


def test_the_entry_has_the_days_the_time_the_link_and_nothing_else():
    found = _read(reminder.calendar_entry(["SU", "WE"], time(18, 0), "https://tea.example.com/", AT))
    assert found.pop("UID") and found.pop("SEQUENCE").isdigit()
    assert found.pop("alarm") == {"ACTION": "DISPLAY", "DESCRIPTION": "Follow-ups", "TRIGGER": "PT0S"}
    found = {k: v for k, v in found.items() if k not in ("BEGIN", "END")}
    assert found == {"DTSTAMP": "20261230T090000Z", "DTSTART": "20270103T180000", "DURATION": "PT15M", "RRULE": "FREQ=WEEKLY;BYDAY=WE,SU",
                     "SUMMARY": "Follow-ups", "DESCRIPTION": "https://tea.example.com/follow-ups/next",
                     "URL": "https://tea.example.com/follow-ups/next", "TRANSP": "TRANSPARENT", "CLASS": "PRIVATE"}


@pytest.mark.parametrize("days, at, first", [(["WE"], time(18, 1), "20261230T180100"), (["WE"], time(18, 0), "20270106T180000"),
                                             (["TU"], time(0, 0), "20270105T000000"), (["TH", "FR"], time(7, 30), "20261231T073000")])
def test_the_first_one_is_the_next_of_its_days(days, at, first):
    """It has to be one of the days of its rule: a calendar counts it as the first in any case."""
    assert _read(reminder.calendar_entry(days, at, "http://192.168.1.10:8000", AT))["DTSTART"] == first


def test_a_repeating_rule_library_reads_it():
    rrule = pytest.importorskip("dateutil.rrule")
    found = _read(reminder.calendar_entry(["MO", "SA"], time(9, 15), "https://tea.example.com", AT))
    rule = rrule.rrulestr(f"DTSTART:{found['DTSTART']}\nRRULE:{found['RRULE']}")
    assert [d.isoformat() for d in rule[:3]] == ["2027-01-02T09:15:00", "2027-01-04T09:15:00", "2027-01-09T09:15:00"]


def test_one_made_again_takes_the_place_of_the_first():
    first, again, other = (_read(reminder.calendar_entry(["SU"], time(18, 0), address, AT + timedelta(minutes=minutes))) for address, minutes in
                           (("https://tea.example.com", 0), ("HTTPS://Tea.Example.com:443/", 0.1), ("https://other.example.com", 5)))
    assert first["UID"] == again["UID"] != other["UID"] and int(again["SEQUENCE"]) > int(first["SEQUENCE"])


def test_a_long_address_goes_on_in_the_next_line():
    address = "https://" + "a" * 60 + "." + "b" * 60 + ".example.com:8443"
    assert _read(reminder.calendar_entry(["SU"], time(18, 0), address, AT))["URL"] == address + "/follow-ups/next"


@pytest.mark.parametrize("address, url", [("https://b\u00fccher.example", "https://xn--bcher-kva.example"), ("http://[FD00::1]:8000/", "http://[fd00::1]:8000"),
                                          (" https://tea:8443 ", "https://tea:8443"), ("http://tea:443", "http://tea:443")])
def test_an_address_is_written_in_one_way(address, url):
    assert reminder.link(address) == url + "/follow-ups/next"


@pytest.mark.parametrize("address", ["", "tea.example.com", "javascript:alert(1)", "ftp://tea.example.com", "https://", "https://me:secret@tea.example.com",
                                     "https://tea.example.com/?key=1", "https://tea.example.com/#x", "https://tea.example.com/people", "https://tea.example.com:port",
                                     "https://tea.example.com\r\nATTACH:x", "https://tea example.com", "https://[::1", "https://a;b,c", "https://-", "https://a|b{}`^`", "https://" + "a" * 200 + ".example"])
def test_an_address_that_isnt_one_is_refused(address):
    with pytest.raises(ValueError, match="address that you open tealeaves with"):
        reminder.calendar_entry(["SU"], time(18, 0), address, AT)


@needs_db
def test_the_page_makes_the_file_and_says_what_is_missing(conn):
    from test_follow_ups import _client, _flat
    c = _client()
    page = c.get("/follow-ups/calendar").text
    assert 'value="SU" checked' in page and page.count(" checked") == 1 and 'value="18:00"' in page and 'value="http://testserver"' in page
    r = c.get("/follow-ups/calendar/follow-ups.ics", params={"day": ["MO", "XX", "FR"], "at": "07:30", "address": "https://tea.example.com"})
    assert r.headers["content-type"].startswith("text/calendar") and r.headers["content-disposition"] == 'attachment; filename="follow-ups.ics"'
    found = _read(r.text)
    assert found["RRULE"] == "FREQ=WEEKLY;BYDAY=MO,FR" and found["DTSTART"].endswith("T073000")
    good = {"day": ["MO"], "at": "07:30", "address": "https://tea.example.com"}
    for wrong, says in (({"day": []}, "Tick at least one day."), ({"at": "25:00"}, "Say at what time, such as 18:00."), *(({"at": at}, "Say at what time") for at in ("noon", "1800Z", "18.30", "18-05", "")),
                        ({"address": "tea"}, "Give the address that you open tealeaves with")):
        r = c.get("/follow-ups/calendar/follow-ups.ics", params=good | wrong)
        assert r.status_code == 400 and says in _flat(r.text) and ('value="MO" checked' in r.text) == ("day" not in wrong)
    assert 'href="/follow-ups/calendar"' in c.get("/follow-ups/next").text
