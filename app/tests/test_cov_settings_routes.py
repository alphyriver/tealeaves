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
    dates = _f("anonymiser.dates")
    assert choices(dates, "iso")[-1] == ("iso", "iso")
    assert choices(dates, None) == dates.choices
    assert choices(_f("analysis.outside.enabled"), "maybe") == _f("analysis.outside.enabled").choices  # radios stay


# ---------------------------------------------------------------- parse

def test_parse_each_kind_and_say_what_to_fix():
    from tealeaves.api.settings_page import Field, Invalid, parse
    assert parse(_f("filters.include_bots"), "on", False) is True
    assert parse(_f("filters.include_bots"), None, True) is False  # an unticked box sends nothing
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


# ---------------------------------------------------------------- summary

def test_each_section_sums_itself_up_in_one_line():
    from tealeaves.api.settings_page import BY_ID, Row, Section, labels, summary
    s = lambda sid, data, approved=0: summary(BY_ID[sid], _cfg(data), approved)  # noqa: E731
    assert s("you", {}) == "No names set"
    assert s("you", {"me": {"names": ["Alex", "Lex"], "telegram_user_id": 5}}) == "Your names: Alex, Lex; Telegram id set"
    assert s("importing", {"filters": {"group_size_limit": 1200, "include_bots": True, "include_channels": True},
                           "import": {"edit_recheck_days": 0}}) == "Groups up to 1,200; also channels, bots; edits not rechecked"
    assert s("importing", {"import": {"edit_recheck_days": None}}).endswith(
        "no channels, bots or Saved Messages; edits rechecked for 7 days")
    assert s("schedule", {"import": {"schedule": "0 */6 * * *"}, "analysis": {"llm_hours": "01:00-07:00"}}) == \
        "Pulls on the schedule 0 */6 * * *; summaries only 01:00 to 07:00"
    assert s("schedule", {"import": {"schedule": "0 3 * * *"}, "analysis": {"llm_hours": None}}) == \
        "Pulls at 03:00; summaries whenever there's work"
    assert s("analysis", {"analysis": {"tracked_only_llm": False}}) == "Summaries for everyone; life events in summaries not available yet"
    assert s("privacy", {"analysis": {"outside": {"enabled": False}, "own_model_reads": "stand_ins"}}) == \
        "Nothing sent to an outside model; your own model reads stand-ins"
    assert s("privacy", {"analysis": {"outside": {"enabled": True}, "routes": {"topics": "outside", "open_loops": "outside"}}},
             1) == "Outside model for open loops, topics; 1 kind approved; your own model reads real names"
    assert s("privacy", {"analysis": {"outside": {"enabled": True}}}, 2) == \
        "Outside model on, but no job set to it; 2 kinds approved; your own model reads real names"
    assert s("server", {"timezone": "Europe/Oslo", "analysis": {"models": {"local": "qwen"}},
                        "llm": {"base_url": "http://gw:4000"}}) == "Europe/Oslo time; qwen through http://gw:4000"
    assert summary(Section("later", "Later", "", [Row("r", "R", "", "")]), _cfg(), 0) == ""
    assert labels()["session_summary"] and set(labels()) == {j for j, _ in __import__(
        "tealeaves.api.settings_page", fromlist=["ROUTE_ROWS"]).ROUTE_ROWS}


# ---------------------------------------------------------------- routes

def _ui(conn):
    return dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())


@needs_db
def test_saving_an_unknown_section_or_resetting_an_unknown_key_changes_nothing(conn):
    client = _client()
    for url in ("/settings/nowhere", "/settings/nowhere/reset/me.names", "/settings/you/reset/no.such.key",
                "/settings/you/reset/filters.group_size_limit"):  # a real key, but not on that section
        res = client.post(url, data={"me.names": "Alex"}, follow_redirects=False)
        assert (res.status_code, res.headers["location"]) == (303, "/settings"), url
    assert _ui(conn) == {}


@needs_db
def test_your_names_and_telegram_id_are_saved_and_checked(conn):
    client = _client()
    res = client.post("/settings/you", data={"me.names": "Alex, Lex", "me.telegram_user_id": "@alex"},
                      follow_redirects=False)
    assert "enter+the+number+only" in res.headers["location"]
    assert _ui(conn) == {}  # nothing is stored unless every value is valid
    res = client.post("/settings/you", data={"me.names": "Alex, Lex", "me.telegram_user_id": "123456"},
                      follow_redirects=False)
    assert res.headers["location"] == "/settings/you?msg=Saved."  # no figures to rebuild for this section
    assert _ui(conn) == {"me.names": ["Alex", "Lex"], "me.telegram_user_id": 123456}
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    res = client.post("/settings/you", data={"me.names": "Alex,Lex", "me.telegram_user_id": "123456"},
                      follow_redirects=False)
    assert res.headers["location"] == "/settings/you?msg=Nothing+changed."
    res = client.post("/settings/you/reset/me.telegram_user_id", follow_redirects=False)
    assert "Your+Telegram+user+id+uses+the+config.yaml+value+again." in res.headers["location"]
    assert _ui(conn) == {"me.names": ["Alex", "Lex"]}


@needs_db
def test_a_new_gap_with_set_hours_says_how_many_nights_it_takes(conn):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.llm_hours", "01:00-07:00")
    conn.commit()
    form = {"analysis.tracked_only_llm": "True", "analysis.session_gap_hours": "8"}
    page = _text(_client().post("/settings/analysis", data=form).text)
    assert "Conversation gap: 3 hours to 8 hours" in page
    assert "Summaries run only 01:00 to 07:00, so this takes about 1 night." in page
    assert "There are too few recent summaries to time" in page
    assert "analysis.session_gap_hours" not in _ui(conn)  # waits for the confirm
