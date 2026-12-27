"""Settings in words and values: every field kind parsed, shown in words and offered as choices, the one-line
summary of each section in each state, and the save, confirm and reset routes when the section or key is
wrong, a value is invalid, or summaries only run in set hours.

The route tests need DATABASE_URL (see conftest.py) and are skipped without it; the rest run anywhere.
"""
import html
import os
import re

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


def _cfg(data=None):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, data or {}))


def _f(key):
    from tealeaves.api.settings_page import FIELDS
    return FIELDS[key]


# ---------------------------------------------------------------- words

def test_every_kind_of_value_in_words():
    from tealeaves.api.settings_page import Field, words
    assert words(_f("filters.include_bots"), True) == "on" and words(_f("filters.include_bots"), False) == "off"
    assert words(_f("anonymiser.dates"), "relative") == 'as "3 days ago"' and words(_f("anonymiser.dates"), "exact") == "as the date"
    assert words(_f("import.edit_recheck_days"), 0) == "Never"
    assert words(_f("import.edit_recheck_days"), 14) == "14"  # a config.yaml value the page doesn't offer
    assert words(_f("analysis.outside.enabled"), True) == "Yes, for the jobs I choose"
    assert words(_f("filters.group_size_limit"), 2000) == "2,000 members"
    assert words(_f("filters.group_size_limit"), None) == "not set"
    assert words(_f("filters.history_from"), "2024-01-01") == "2024-01-01"
    assert words(_f("filters.history_from"), None) == "the whole history"
    assert words(_f("me.names"), ["Alex", "Lex"]) == "Alex, Lex" and words(_f("me.names"), []) == "none"
    assert words(_f("import.schedule"), "30 2 * * *") == "02:30"
    assert words(_f("import.schedule"), "0 */6 * * *") == "the schedule 0 */6 * * *"
    assert words(_f("me.telegram_user_id"), 123456) == "123456" and words(_f("me.telegram_user_id"), None) == "not set"
    assert words(Field("x.y", "colour", "Colour"), "teal") == "teal"  # an unknown kind is shown as it is


def test_current_reads_dates_as_relative_or_exact():
    from tealeaves.api.settings_page import current
    assert current(_cfg({"anonymiser": {"dates": "relative"}}), _f("anonymiser.dates")) == "relative"
    assert current(_cfg({"anonymiser": {"dates": "iso"}}), _f("anonymiser.dates")) == "exact"
    assert current(_cfg({"filters": {"group_size_limit": 30}}), _f("filters.group_size_limit")) == 30


def test_choices_keep_a_config_yaml_value_the_page_does_not_offer():
    from tealeaves.api.settings_page import choices
    edits = _f("import.edit_recheck_days")
    assert choices(edits, 7) == edits.choices
    assert choices(edits, 14)[-1] == (14, "14 days")
    preview = _f("analysis.outside.require_preview")
    assert choices(preview, "never")[-1] == ("never", "Send without asking (set in config.yaml)")
    reads = _f("analysis.own_model_reads")
    assert choices(reads, "codes")[-1] == ("codes", "codes")
    assert choices(reads, None) == reads.choices
    assert choices(_f("analysis.outside.enabled"), "maybe") == _f("analysis.outside.enabled").choices  # radios stay


# ---------------------------------------------------------------- parse

def test_parse_each_kind_and_say_what_to_fix():
    from tealeaves.api.settings_page import Field, Invalid, parse
    assert parse(_f("filters.include_bots"), "on", False) is True
    assert parse(_f("filters.include_bots"), None, True) is False  # an unticked box sends nothing
    assert parse(_f("anonymiser.dates"), "on", "exact") == "relative" and parse(_f("anonymiser.dates"), None, "relative") == "exact"
    assert parse(_f("import.edit_recheck_days"), "30", 7) == 30
    assert parse(_f("import.edit_recheck_days"), "14", 14) == 14  # the kept config.yaml value
    assert parse(_f("analysis.outside.enabled"), "True", False) is True
    with pytest.raises(Invalid, match="Look for edits: pick one of the choices."):
        parse(_f("import.edit_recheck_days"), "5", 7)
    hist = _f("filters.history_from")
    assert parse(hist, "", "2024-01-01") is None and parse(hist, " 2024-02-29 ", None) == "2024-02-29"
    with pytest.raises(Invalid, match="pick a date, or leave it empty"):
        parse(hist, "2023-02-29", None)
    assert parse(_f("me.names"), " Alex , ,Lex,", []) == ["Alex", "Lex"]
    assert parse(_f("me.names"), "", ["Alex"]) == []
    sched = _f("import.schedule")
    assert parse(sched, "4:05", "0 3 * * *") == "5 4 * * *"
    assert parse(sched, "", "0 */6 * * *") == "0 */6 * * *"  # a schedule the page can't show is left alone
    for bad in ("", "24:00", "noon", "3:5"):
        with pytest.raises(Invalid, match="enter a time such as 03:00"):
            parse(sched, bad, "0 3 * * *")
    tid = _f("me.telegram_user_id")
    assert parse(tid, "", 42) is None and parse(tid, " 987654 ", None) == 987654
    with pytest.raises(Invalid, match="enter the number only"):
        parse(tid, "@alex", None)
    assert parse(Field("x.y", "colour", "Colour"), "  teal ", None) == "teal"


def test_a_number_is_read_with_its_unit_and_a_very_long_value_is_refused():
    from tealeaves.api.settings_page import NUMBER_MAX, Field, Invalid, parse
    size = Field("x.y", "int", "Size", low=1, high=5000)
    for raw, n in (("3 hours", 3), ("2,000 words", 2000), (" 12 ", 12), ("1 000", 1000), ("7%", 7)):
        assert parse(size, raw, None) == n, raw
    assert parse(size, "3" + "x" * (NUMBER_MAX - 1), None) == 3
    for bad in ("", "many", "0", "5001", "3 to 4", "about 3", "\u00b2", "3" + "x" * NUMBER_MAX, "9" * 5000):
        with pytest.raises(Invalid, match="Size: enter a whole number from 1 to 5,000."):
            parse(size, bad, None)
    for bad in ("\u00b2", "9" * 5000):
        with pytest.raises(Invalid, match="enter the number only"):
            parse(_f("me.telegram_user_id"), bad, None)


# ---------------------------------------------------------------- summary

def test_each_section_sums_itself_up_in_a_few_words():
    from tealeaves.api.settings_page import BY_ID, ROUTE_ROWS, SIGN_IN, labels, summary
    s = lambda sid, data, telegram=False: summary(BY_ID[sid], _cfg(data), telegram)  # noqa: E731
    assert s("account", {}) == "No names, Telegram not connected"
    assert s("account", {"me": {"names": ["Alex"]}}, True) == "1 name, Telegram connected"
    pulls = {"platforms": {"telegram": {"api_pull": True}}}
    assert s("importing", {}) == "Pulled when you ask"
    assert s("importing", {"import": pulls}, True) == "Pulled every day"
    assert s("importing", {"import": pulls}) == "Pulls wait for Telegram"
    weekly = s("importing", {"import": {**pulls, "schedule": "0 3 * * 1"}}, True)
    assert weekly.startswith("Next pull ") and weekly.endswith(" at 03:00")
    assert s("importing", {"import": {**pulls, "schedule": "0 3 31 2 *"}}, True) == "No pull by itself: its schedule can't be read"
    assert s("schedules", {}) == "UTC time" and s("schedules", {"timezone": "Asia/Tokyo"}) == "Asia/Tokyo time"
    assert s("analysis", {}) == "Tracked people" and s("analysis", {"analysis": {"tracked_only_llm": False}}) == "Everyone"
    assert s("sharing", {"analysis": {"outside": {"enabled": False}}}) == "Outside model off"
    assert s("sharing", {"analysis": {"outside": {"enabled": True}}}) == "Outside model, no job chosen"
    assert s("sharing", {"analysis": {"outside": {"enabled": True}, "routes": {"topics": "outside"}}}) == \
        "Outside model, for chosen jobs"
    assert s("server", {}) == "Mostly in config.yaml" and summary(SIGN_IN, _cfg(), False) == ""
    assert labels()["session_summary"] and set(labels()) == {j for j, _ in ROUTE_ROWS}


# ---------------------------------------------------------------- routes

def _ui(conn):
    return dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())


@needs_db
def test_saving_an_unknown_section_or_resetting_an_unknown_key_changes_nothing(conn):
    client = _client()
    for url in ("/settings/nowhere", "/settings/nowhere/reset/me.names", "/settings/account/reset/no.such.key",
                "/settings/account/reset/filters.group_size_limit"):  # a real key, but not on that section
        res = client.post(url, data={"me.names": "Alex"}, follow_redirects=False)
        assert (res.status_code, res.headers["location"]) == (303, "/settings"), url
    res = client.post("/settings/schedule", data={"import.schedule": "05:00"}, follow_redirects=False)  # opened before 0.12.0
    assert res.headers["location"].startswith("/settings/schedules?error=") and "nothing+was+saved" in res.headers["location"]
    assert _ui(conn) == {}


@needs_db
def test_your_names_and_telegram_id_are_saved_and_checked(conn):
    client = _client()
    res = client.post("/settings/account", data={"me.names": "Alex, Lex", "me.telegram_user_id": "@alex"},
                      follow_redirects=False)
    assert "enter+the+number+only" in res.headers["location"]
    assert _ui(conn) == {}  # nothing is stored unless every value is valid
    res = client.post("/settings/account", data={"me.names": "Alex, Lex", "me.telegram_user_id": "123456"},
                      follow_redirects=False)
    assert res.headers["location"] == "/settings/account?msg=Saved."  # no figures to rebuild for this section
    assert _ui(conn) == {"me.names": ["Alex", "Lex"], "me.telegram_user_id": 123456}
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    res = client.post("/settings/account", data={"me.names": "Alex,Lex", "me.telegram_user_id": "123456"},
                      follow_redirects=False)
    assert res.headers["location"] == "/settings/account?msg=Nothing+changed."
    res = client.post("/settings/account/reset/me.telegram_user_id", follow_redirects=False)
    assert "Telegram+user+id+uses+the+config.yaml+value+again." in res.headers["location"]
    assert _ui(conn) == {"me.names": ["Alex", "Lex"]}


@needs_db
def test_a_new_gap_with_set_hours_says_how_many_days_it_takes(conn):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.llm_hours", "01:00-07:00")
    conn.commit()
    form = {"analysis.tracked_only_llm": "True", "analysis.session_gap_hours": "8"}
    page = _text(_client().post("/settings/analysis", data=form).text)
    assert "Conversation gap: 3 hours to 8 hours" in page
    assert "Summaries run only 01:00 to 07:00, UTC time, so this takes about 1 day." in page
    assert "There are too few recent summaries to time" in page
    assert "analysis.session_gap_hours" not in _ui(conn)  # waits for the confirm
