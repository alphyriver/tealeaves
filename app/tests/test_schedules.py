"""Settings > Schedules (#396): any hours for analysis, over midnight too, the time zone beside every schedule, when each runs
next, and a word when the backup service's clock isn't the app's."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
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


def _says(conn, at="02:30", tz="UTC", clock=None, known=True, now=None):
    """What the backup service writes (postgres/backup.sh) when its clock is `clock`, by default the zone it was given."""
    from tealeaves import config as cfg
    clock = clock or ZoneInfo(tz)
    now = (now or datetime.now(clock)).astimezone(clock)
    due = now.replace(hour=int(at[:2]), minute=int(at[3:]), second=0, microsecond=0)
    due += timedelta(days=due <= now)
    later = datetime.fromtimestamp(due.timestamp() + 182 * 86400, clock)
    cfg.set_state(conn, "backup_schedule", {"at": at, "tz": tz, "known": known, "next": int(due.timestamp()),
                                            "offsets": [f"{due:%z}", f"{later:%z}"]})
    conn.commit()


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
    assert schedules.analysis(_Conf(), now) is None and schedules.analysis(_Conf(llm_hours="00:00-00:00"), now) is None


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
    assert parse(f, "00:00-00:00", "00:00-00:00") == "00:00-00:00"  # config.yaml's whole day is no reason to refuse a save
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
def test_the_pull_says_when_it_runs_next_only_when_it_does(conn, monkeypatch):
    from tealeaves import config as cfg, telegram_account as tg
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    assert "UTC time. Nightly pulls are off." in _page()
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    conn.commit()
    assert re.search(r"UTC time\. Next: (today|tomorrow) at 03:00\.", _page())


@needs_db
def test_the_backups_own_clock_is_shown_and_named_when_it_is_another(conn, monkeypatch):
    assert "The backup service says when it runs once it has started." in _page()
    _says(conn, tz="Etc/UTC")
    page = _page()
    assert "Every night at 02:30, Etc/UTC time" in page and re.search(r"Next: (today|tomorrow) at 02:30\.", page)
    assert "another time zone" not in page  # another name for the same clock
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Tokyo")
    page = _page()
    assert re.search(r"Next: (today|tomorrow) at 11:30, Asia/Tokyo time\.", page)
    assert "Backups use another time zone than the rest of tealeaves. For the same one, set TZ=Asia/Tokyo in .env" in page


@needs_db
def test_the_backup_service_knows_its_clock_better_than_the_name_of_it(conn):
    """A name this app knows can be one that container doesn't, and the other way round: what the service says decides."""
    _says(conn, tz="US/Eastern", clock=timezone.utc, known=False)
    page = _page()
    assert "Every night at 02:30, UTC time" in page and re.search(r"Next: (today|tomorrow) at 02:30\.", page)
    assert "The backup service doesn't know the time zone US/Eastern, so it uses UTC." in page
    _says(conn, tz="JST-9", clock=ZoneInfo("Asia/Tokyo"))
    page = _page()
    assert "Every night at 02:30, JST-9 time" in page and re.search(r"Next: (today|tomorrow) at 17:30, UTC time\.", page)
    assert "doesn't know the time zone" not in page and "Backups use another time zone" in page


@needs_db
def test_the_next_backup_while_tonights_is_being_made_is_tomorrows(conn):
    from tealeaves import schedules
    _says(conn, now=_at(1, tz=timezone.utc))
    for hour, then in ((1, _at(2, 30, tz=timezone.utc)), (3, _at(2, 30, day=6, tz=timezone.utc))):
        assert schedules.backup(conn, None, _at(hour, tz=timezone.utc))["next"] == then


@needs_db
def test_clocks_that_part_only_in_summer_differ_and_nonsense_is_not_known(conn):
    from tealeaves import config as cfg, schedules
    now = _at(12, month=1, tz=ZoneInfo("Europe/London"))
    _says(conn, now=now)
    assert schedules.backup(conn, None, now)["differs"]
    _says(conn, tz="Europe/London", now=now)
    assert not schedules.backup(conn, None, now)["differs"]
    for said in ("02:30", {"at": "25:00", "tz": "UTC", "next": 1}, {"tz": "UTC", "next": 1}, {"at": "02:30", "tz": "UTC"}):
        cfg.set_state(conn, "backup_schedule", said)
        assert schedules.backup(conn, None, now) is None


@needs_db
def test_a_schedule_that_isnt_daily_is_named_and_one_that_cant_be_read_can_still_be_corrected(conn, monkeypatch):
    from tealeaves import config as cfg, telegram_account as tg
    monkeypatch.setattr(tg, "api_credentials", lambda: (1, "hash"))
    client = _client()
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    cfg.set_ui_setting(conn, "import.schedule", "0 3 * * 1")
    conn.execute("INSERT INTO telegram_account (id, session_enc, logged_in_at) VALUES (1, 'x', now()) "
                 "ON CONFLICT (id) DO UPDATE SET session_enc = 'x', logged_in_at = now()")
    conn.commit()
    assert tg.state(tg.DbStore(conn)) == "logged_in"
    conn.commit()
    assert re.search(r"Pulls run on the schedule 0 3 \* \* 1\. The next is .+ at 03:00, UTC time\.", _flat(client.get("/import").text))
    for wrong in ("03:00", "0 3 31 2 *"):   # not cron, and one that never comes due
        cfg.set_ui_setting(conn, "import.schedule", wrong)
        conn.commit()
        assert f"The schedule {wrong} can't be read, so no pull runs by itself. Choose a time." in _page()
        assert f"as the schedule {wrong} can't be read." in _flat(client.get("/import").text)
    assert "Saved." in _flat(client.post("/settings/schedules", data={"import.schedule": "03:00"}, follow_redirects=True).text)
    assert cfg.Config.load(conn).get("import.schedule") == "0 3 * * *"


@needs_db
def test_a_backup_service_that_stopped_says_why_in_place_of_a_next_run(conn):
    from tealeaves import config as cfg
    cfg.set_state(conn, "backup_schedule", {"at": "4:00", "tz": "UTC", "problem": "BACKUP_AT must be HH:MM, not 4:00"})
    conn.commit()
    page = _page()
    assert "The backup service stopped: BACKUP_AT must be HH:MM, not 4:00. Correct it in .env" in page
    assert "Every night at" not in page


@needs_db
def test_where_the_time_zone_is_set(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    assert "The default, as none is set. To change it, set TEALEAVES__TIMEZONE in .env and run docker compose up -d ." in _page()
    (tmp_path / "config.yaml").write_text("me: {names: [Alex]}\n")   # a file that says nothing of a zone
    assert "The default, as none is set." in _page()
    (tmp_path / "config.yaml").write_text("timezone: Europe/Berlin\n")
    assert "Set in config.yaml." in _page()


@needs_db
def test_the_whole_day_from_config_is_no_reason_to_refuse_another_field(conn, monkeypatch):
    from tealeaves import config as cfg
    monkeypatch.setenv("TEALEAVES_CONFIG", "/nowhere/config.yaml")
    cfg.set_ui_setting(conn, "analysis.llm_hours", "22:00-22:00")
    conn.commit()
    assert "Jobs may run now." in _page() and "until" not in _page().split("Jobs may run now")[1][:20]
    said = _client().post("/settings/schedules", data={
        "import.schedule": "04:30", "analysis.llm_hours": "between", "analysis.llm_hours.from": "22:00",
        "analysis.llm_hours.to": "22:00"}, follow_redirects=True).text
    assert "Saved." in _flat(said)
    c = cfg.Config.load(conn)
    assert (c.get("import.schedule"), c.get("analysis.llm_hours")) == ("30 4 * * *", "22:00-22:00")


@needs_db
def test_an_empty_schedule_is_the_default_and_a_failed_backup_is_said(conn, monkeypatch):
    from tealeaves import config as cfg, schedules
    monkeypatch.setenv("TEALEAVES__IMPORT__SCHEDULE", "")
    assert schedules.pull_schedule(cfg.Config.load(conn)) == "0 3 * * *"
    _says(conn)
    conn.execute("INSERT INTO backups (status, started_at) VALUES ('done', now() - interval '1 day'), ('running', now())")
    conn.commit()
    assert "The last backup failed" not in _page()
    conn.execute("INSERT INTO backups (status, started_at) VALUES ('failed', now() - interval '1 hour')")
    conn.commit()
    assert "The last backup failed. Status says why." in _page()
    conn.execute("INSERT INTO backups (status, started_at, file) VALUES ('failed', now(), 'a.dump.age')")   # only its weekly copy
    conn.commit()
    assert "The last backup has no weekly copy. Status says why." in _page()


@needs_db
def test_a_form_left_open_whose_times_have_moved_saves_nothing(conn):
    from tealeaves import config as cfg
    said = _client().post("/settings/importing", data={"import.schedule": "05:00"}, follow_redirects=True)
    assert "Settings moved while that page was open, so nothing was saved." in _flat(said.text)
    assert said.url.path == "/settings/schedules" and cfg.Config.load(conn).get("import.schedule") == "0 3 * * *"


@needs_db
def test_a_backup_service_that_went_quiet_promises_no_next_run(conn):
    _says(conn)
    quiet = "Nothing has been heard from the backup service since"

    def page():
        conn.commit()
        text = _page().split("Backups")[-1]
        assert ("Next:" in text) is (quiet not in text)
        return text
    conn.execute("INSERT INTO backups (status, started_at) VALUES ('done', now() - interval '9 days')")
    assert quiet not in page()   # it is back since today, and has just said when it runs
    conn.execute("UPDATE settings SET updated_at = now() - interval '50 hours' WHERE key = 'state.backup_schedule'")
    assert quiet in page()
    conn.execute("INSERT INTO backups (status, started_at) VALUES ('done', now())")
    assert quiet in page()   # a backup made by hand doesn't bring the service back


@needs_db
def test_a_pull_is_promised_only_while_telegram_is_connected(conn, monkeypatch):
    from tealeaves import config as cfg, telegram_account as tg
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    conn.commit()
    for state in ("signed_out", "logged_in"):
        monkeypatch.setattr(tg, "state", lambda store, state=state: state)
        waits = "Pulls wait until Telegram is connected. Connect Telegram" in _page()
        assert waits is (state != "logged_in") and ("UTC time. Next:" in _page()) is not waits
        assert ("Pulls wait for Telegram" in _page()) is waits and ("Pulled every day" in _page()) is not waits
