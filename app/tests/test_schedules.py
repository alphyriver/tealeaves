"""Settings > Schedules (#396): any hours for analysis, over midnight too, the time zone beside every schedule, when each runs
next, and a word when the backup service's clock isn't the app's."""
from __future__ import annotations

import re
from datetime import datetime
from html import unescape
from zoneinfo import ZoneInfo

import pytest

from test_overview import _client
from test_run_pins import needs_db

BERLIN = ZoneInfo("Europe/Berlin")


def _at(hour, minute=0, day=5, month=6, tz=BERLIN):
    return datetime(2026, month, day, hour, minute, tzinfo=tz)


class _Conf:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key.rsplit(".", 1)[1], default)


def _flat(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _page():
    return _flat(_client().get("/settings/schedules").text)


@pytest.mark.parametrize("window, now, is_open, then", [
    ("22:00-06:00", _at(23), True, "tomorrow at 06:00"), ("22:00-06:00", _at(5), True, "today at 06:00"),
    ("22:00-06:00", _at(12), False, "today at 22:00"), ("01:00-07:00", _at(7), False, "tomorrow at 01:00")])
def test_the_hours_say_whether_they_are_open_and_when_that_changes(window, now, is_open, then):
    from tealeaves import schedules
    hours = schedules.analysis(_Conf(llm_hours=window), now)
    assert hours["open"] is is_open and schedules.when(hours["next"], now) == then
    assert f"{hours['start']}-{hours['end']}" == window
    assert schedules.analysis(_Conf(), now) is None


def test_a_time_further_off_has_its_date():
    from tealeaves import schedules
    assert schedules.when(_at(3, day=1, month=7), _at(12)) == "1 Jul at 03:00"


def test_the_hours_are_checked_and_kept_as_config_writes_them():
    from tealeaves.api.settings_page import FIELDS, Invalid, parse, submitted, words
    f = FIELDS["analysis.llm_hours"]
    form = {f.key: "between", f.key + ".from": "22:00", f.key + ".to": "06:00"}
    assert parse(f, submitted(f, form), None) == "22:00-06:00" and words(f, "22:00-06:00") == "22:00 to 06:00"
    assert parse(f, submitted(f, form | {f.key: "any"}), "22:00-06:00") is None and words(f, None) == "whenever there's work"
    assert parse(f, "01:00-07:00", "1:00 - 7:00") == "1:00 - 7:00"  # the same hours written another way are no change
    for wrong, why in (({f.key + ".to": ""}, "enter both times"), ({f.key + ".to": "22:00"}, "the two times are the same")):
        with pytest.raises(Invalid, match=why):
            parse(f, submitted(f, form | wrong), None)


@needs_db
def test_the_hours_can_be_set_over_midnight_and_taken_back(conn):
    from tealeaves import config as cfg
    c = _client()
    html = c.get("/settings/schedules").text
    assert re.search(r'value="any" checked>', html) and 'name="analysis.llm_hours.from" value="01:00"' in html
    assert "Jobs may run now." in _flat(html)
    hours = {"analysis.llm_hours": "between", "analysis.llm_hours.from": "22:00", "analysis.llm_hours.to": "06:00"}
    assert "Saved." in _flat(c.post("/settings/schedules", data=hours, follow_redirects=True).text)
    assert cfg.Config.load(conn).get("analysis.llm_hours") == "22:00-06:00"
    html = c.get("/settings/schedules").text
    assert re.search(r'value="between" checked>', html) and 'name="analysis.llm_hours.to" value="06:00"' in html
    assert re.search(r"UTC time\. (Jobs may run now, until|Next:) (today|tomorrow) at (22|06):00\.", _flat(html))
    c.post("/settings/schedules", data=hours | {"analysis.llm_hours": "any"})
    conn.commit()
    assert cfg.Config.load(conn).get("analysis.llm_hours") is None
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0  # no figure reads them, so none is made again


@needs_db
def test_hours_set_in_the_environment_are_shown_and_locked(conn, monkeypatch):
    monkeypatch.setenv("TEALEAVES__ANALYSIS__LLM_HOURS", "22:00-06:00")
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Tokyo")
    html = _client().get("/settings/schedules").text
    assert html.count('name="analysis.llm_hours') == 4 and len(re.findall(r'name="analysis\.llm_hours[^>]* disabled>', html)) == 4
    page = _flat(html)
    assert "Asia/Tokyo , where it is" in page and "Set in the server's environment." in page and "TEALEAVES__ANALYSIS__LLM_HOURS" in page


@needs_db
def test_the_pull_says_when_it_runs_next_only_when_it_does(conn):
    from tealeaves import config as cfg
    assert "UTC time. Nightly pulls are off." in _page()
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    conn.commit()
    assert re.search(r"UTC time\. Next: (today|tomorrow) at 03:00\.", _page())


@needs_db
def test_the_backups_own_clock_is_shown_and_named_when_it_is_another(conn, monkeypatch):
    from tealeaves import config as cfg
    assert "The backup service says when it runs once it has started." in _page()
    cfg.set_state(conn, "backup_schedule", {"at": "02:30", "tz": "Etc/UTC"})
    conn.commit()
    page = _page()
    assert "Every night at 02:30, Etc/UTC time" in page and re.search(r"Next: (today|tomorrow) at 02:30\.", page)
    assert "another time zone" not in page  # another name for the same clock
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Tokyo")
    page = _page()
    assert re.search(r"Next: (today|tomorrow) at 11:30, Asia/Tokyo time\.", page)
    assert "Backups use another time zone than the rest of tealeaves. For the same one, set TZ=Asia/Tokyo in .env" in page
    cfg.set_state(conn, "backup_schedule", {"at": "02:30", "tz": "Asia/Nowhere"})
    conn.commit()
    assert "The backup service doesn't know the time zone Asia/Nowhere, so it uses UTC." in _page()


@needs_db
def test_clocks_that_part_only_in_summer_differ_and_nonsense_is_not_known(conn):
    from tealeaves import config as cfg, schedules
    now = _at(12, month=1, tz=ZoneInfo("Europe/London"))
    cfg.set_state(conn, "backup_schedule", {"at": "02:30", "tz": "UTC"})
    assert schedules.backup(conn, None, now)["differs"]
    for said in ("02:30", {"at": "25:00", "tz": "UTC"}, {"tz": "UTC"}):
        cfg.set_state(conn, "backup_schedule", said)
        assert schedules.backup(conn, None, now) is None
