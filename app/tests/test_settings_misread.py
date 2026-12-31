"""Settings of config.yaml that were misread without a word (#647): the choice for new chats and the three that let more in
stop every import while they can't be read, and a name written with dots, or there twice, is named in the log.

The tests with a page or an import need DATABASE_URL (see conftest.py); skipped without it.
"""
from __future__ import annotations

import asyncio
import json
import re

import pytest
import yaml

from tealeaves import config as cfg, importer_service as svc, runs, telegram_account as tg

from test_settings_that_keep_out import _client, _text, _unread, config_yaml, needs_db  # noqa: F401

SWITCHES = ["include_channels", "include_bots", "include_saved_messages"]
KEY = "import.platforms.telegram.selection"


def _selection(value):
    return f"import: {{platforms: {{telegram: {{selection: {value}}}}}}}\n"


def _said(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "tealeaves.config"]


# ------------------------------------------------------------------------------------------- what can be read

@pytest.mark.parametrize("value", ["ask", "only", "all_except", "all", "'only'", "", "null", "''"])
def test_a_choice_that_can_be_read(config_yaml, monkeypatch, value):
    config_yaml(_selection(value))
    assert _unread() == [] and cfg.Config.load()[KEY] == (yaml.safe_load(value or "null"))
    config_yaml("")
    monkeypatch.setenv(cfg.env_name(KEY), cfg.Config.load()[KEY] if value == "null" else value.strip("'"))
    assert _unread() == []


@pytest.mark.parametrize("value", ["onyl", "Only", "all-except", "true", "[only]", "0"])
def test_a_choice_that_cant_be_read(config_yaml, monkeypatch, value):
    config_yaml(_selection(value))
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.in_env) == (f"{KEY}: {value}", False)
    assert u.example == "import:\n  platforms:\n    telegram:\n      selection: ask"
    assert "The choices for new chats are ask, only and all_except. It is written like this: import: {platforms: {telegram: {selection: ask}}}" in str(u)
    config_yaml(u.example)
    assert _unread() == []
    monkeypatch.setenv(cfg.env_name(KEY), value)  # which wins over the file
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.example, u.in_env) == (f"{cfg.env_name(KEY)}={value}", f"{cfg.env_name(KEY)}=ask", True)


def test_a_choice_that_cant_be_read_pulls_no_chat_that_is_off():
    assert not tg.wanted("onyl", "1", set(), {"1"}) and not tg.wanted("onyl", "2", set(), set()) and tg.wanted("onyl", "3", {"3"}, set())
    assert tg.wanted("all", "1", set(), {"1"}) and tg.wanted("all_except", "2", set(), {"1"}) and not tg.wanted("all_except", "1", set(), {"1"})
    assert [tg.policy(m) for m in ("onyl", "ask", "only", "all_except", "all")] == ["ask", "ask", "skip", "pull", "pull"]


@pytest.mark.parametrize("name", SWITCHES)
@pytest.mark.parametrize("value, on", [("true", True), ("false", False), ("yes", True), ("no", False), ("on", True), ("Off", False),
                                       ("", None), ("null", None)])
def test_true_and_false_are_read_as_before(config_yaml, monkeypatch, name, value, on):
    config_yaml(f"filters:\n  {name}: {value}\n")
    assert _unread() == [] and cfg.Config.load()[f"filters.{name}"] is on
    config_yaml("")
    monkeypatch.setenv(cfg.env_name(f"filters.{name}"), value)
    assert _unread() == [] and cfg.Config.load()[f"filters.{name}"] is on


@pytest.mark.parametrize("name", SWITCHES)
@pytest.mark.parametrize("value", ["'false'", "'true'", "never", "0", "1", "[]", "''"])
def test_anything_else_cant_be_read(config_yaml, monkeypatch, name, value):
    config_yaml(f"filters:\n  {name}: {value}\n")
    (u,) = cfg.Config.load().unread
    assert u.set_as.startswith(f"filters.{name}: ") and u.example == f"filters:\n  {name}: false"
    config_yaml(f"filters:\n  {name}: true\n")  # which the variable would win over
    monkeypatch.setenv(cfg.env_name(f"filters.{name}"), value)
    (u,) = cfg.Config.load().unread
    assert u.example == f"{cfg.env_name(f'filters.{name}')}=false" and not cfg.from_env().problems


def test_one_example_has_all_that_is_wrong(config_yaml):
    config_yaml("filters: {exclude: 'chats:[1]', include_bots: 'no'}\n" + _selection("onyl"))
    (u,) = cfg.Config.load().unread
    assert u.set_as == f"filters.exclude and filters.include_bots: 'no' and {KEY}: onyl"
    assert yaml.safe_load(u.example) == {"filters": {"exclude": {"chats": [1234, 5678]}, "include_bots": False},
                                         "import": {"platforms": {"telegram": {"selection": "ask"}}}}
    assert u.under == "filters: and the one import:"
    config_yaml(u.example)
    assert _unread() == []


@pytest.mark.parametrize("written, shown", [
    ("'false'", "'false'"), ('"true"', "'true'"), ("''", "''"), ("'0'", "'0'"), ("never", "never"), ("1", "1"), ("[a, b]", "[a, b]")])
def test_a_text_is_named_with_the_quotes_that_make_it_one(config_yaml, written, shown):
    config_yaml(f"filters:\n  include_bots: {written}\n")
    (u,) = cfg.Config.load().unread
    assert u.set_as == f"filters.include_bots: {shown}"
    assert ("include_bots takes either true or false, without quotes. The example has false: write true if you want them "
            "imported.") in str(u)


@pytest.mark.parametrize("wrong", [
    "filters: {include_bots: 'false'}\n", _selection("onyl"), "filters: {include_channels: 'true', include_bots: 1}\n" + _selection("onyl"),
    "filters: {exclude: 'chats:[1]', history_from: 2020, include_saved_messages: ''}\n" + _selection("onyl")])
def test_the_example_on_the_page_and_in_the_log_can_be_read(config_yaml, caplog, wrong):
    config_yaml(wrong)
    (u,) = cfg.Config.load().unread
    (said,) = _said(caplog)
    in_log = said.split("It is written like this: ")[1]
    assert yaml.safe_load(in_log) == yaml.safe_load(u.example)
    for example in (u.example, in_log, *in_log.splitlines()):
        config_yaml(example)
        assert _unread() == []


@needs_db
def test_a_choice_made_on_the_chats_page_wins(conn, config_yaml):
    config_yaml(_selection("onyl"))
    assert _unread(conn) == [f"{KEY}: onyl"]
    tg.set_policy(conn, "skip")
    assert _unread(conn) == [] and cfg.Config.load(conn)[KEY] == "only"


# ------------------------------------------------------------------------------------------- dots, and twice

@pytest.mark.parametrize("text, named", [
    ("analysis.session_gap_hours: 4\n", "analysis.session_gap_hours"),
    ("analysis:\n  classifier.backend: lexicon\n", "analysis.classifier.backend"),
    ("analysis.classifier: {backend: lexicon}\n", "analysis.classifier"),
    ("llm:\n  model_server.ids: {a: b}\n", "llm.model_server.ids"),
    ("filters.include_bots: false\n", "filters.include_bots"), (f"{KEY}: only\n", KEY)])
def test_a_name_with_dots_is_named_in_the_log(config_yaml, monkeypatch, caplog, text, named):
    monkeypatch.setattr(cfg, "_warned_unknown", False)
    config_yaml(text)
    c = cfg.Config.load()
    (said,) = _said(caplog)
    assert f"doesn't read: {named}. " in said and "A name with dots in it sets nothing" in said
    assert not c.unread and cfg.env_lines(c) == []  # it only leaves the default, which lets nothing more in


def test_a_name_of_your_own_may_have_dots(config_yaml):
    config_yaml("llm: {model_server: {ids: {local-reader-1.5: my.model}}}\n")
    assert cfg.unknown_keys(cfg.own_yaml()) == [] and cfg.Config.load()["llm.model_server.ids"] == {"local-reader-1.5": "my.model"}


@pytest.mark.parametrize("text, named", [
    ("analysis: {session_gap_hours: 4}\nanalysis: {topics_max: 5}\n", "analysis"),
    ("analysis:\n  session_gap_hours: 4\n  session_gap_hours: 5\n", "analysis.session_gap_hours"),
    ("timezone: UTC\nanalysis: {topics_max: 5, topics_max: 6}\ntimezone: UTC\n", "analysis.topics_max, timezone"),
    ("llm: {model_server: {ids: {a: b, a: c}}}\n", "llm.model_server.ids.a"),
    ("analysis: {claude: {enabled: false}, claude: {enabled: false}}\n", "analysis.claude"),
    ("import: {schedule: 0 3 * * *}\nimport: {platforms: {telegram: {selection: only}}}\n", "import")])
def test_a_name_that_is_there_twice_is_named_in_the_log_once(config_yaml, monkeypatch, caplog, text, named):
    monkeypatch.setattr(cfg, "_warned_old_names", True)
    config_yaml(text)
    assert cfg.Config.load().unread == [] and cfg.Config.load().unread == []
    (said,) = [line for line in _said(caplog) if "counts as" not in line]  # which test_settings_read_strictly.py looks at
    assert f"only the last of each is read: {named}. " in said


def test_a_merged_name_and_an_alias_of_itself_are_there_once(config_yaml):
    config_yaml("x: &a {topics_max: 5}\nanalysis:\n  <<: *a\n  topics_max: 6\nllm: {model_server: {ids: &i {a: *i}}}\n? [a, b]\n: 1\n")
    assert cfg.more_than_once() == frozenset()


@pytest.mark.parametrize("text, named", [
    ("filters: {include_bots: false, include_bots: true}\n", "filters.include_bots"),
    ("import: {platforms: {telegram: {selection: only, selection: all_except}}}\n", KEY),
    (_selection("only") + _selection("all_except"), KEY),
    ("filters: {include_bots: false}\nfilters: {include_bots: true}\n", "filters")])
def test_one_that_keeps_chats_out_stops_imports_when_it_is_there_twice(config_yaml, monkeypatch, text, named):
    config_yaml(text)
    assert _unread() == [f"{named} (there more than once)"]
    if named == KEY:
        monkeypatch.setenv(cfg.env_name(KEY), "only")  # which wins over both
        assert _unread() == []


# ------------------------------------------------------------------------------------------- what is said, and what is imported

@needs_db
def test_the_pages_show_what_to_correct(conn, config_yaml, monkeypatch):
    config_yaml(_selection("onyl"))
    client = _client()
    for page in ("/", "/status", "/import"):
        text = _text(client.get(page).text)
        assert (f"In config.yaml, {KEY}: onyl can't be read. Write it like this, with your own values, under the one import: of the file. "
                "What waits is imported within a minute. The choices for new chats are ask, only and all_except. "
                "import: platforms: telegram: selection: ask") in text, page
    assert client.get("/chats").status_code == 200
    config_yaml("")
    monkeypatch.setenv(cfg.env_name("filters.include_bots"), "never")
    text = _text(client.get("/status").text)
    assert "In .env, TEALEAVES__FILTERS__INCLUDE_BOTS=never can't be read." in text and "need a look" not in text


@needs_db
def test_saving_settings_doesnt_turn_on_what_cant_be_read(conn, config_yaml):
    import re
    config_yaml("filters:\n  include_bots: 'false'\n")
    client = _client()
    box = re.search(r'<input[^>]*name="filters\.include_bots"[^>]*>', client.get("/settings/importing").text)[0]
    assert "checked" not in box
    client.post("/settings/analysis", data={"analysis.rollup_history_runs": "5"})  # another section says nothing of the box
    conn.rollback()
    assert cfg.Config.load(conn).unread
    client.post("/settings/importing", data={"filters.group_size_limit": "60"})
    conn.rollback()
    c = cfg.Config.load(conn)
    assert c["filters.group_size_limit"] == 60 and c["filters.include_bots"] is False
    client.post("/settings/importing", data={"filters.group_size_limit": "60", "filters.include_bots": "on"})
    conn.rollback()
    c = cfg.Config.load(conn)
    assert not c.unread and c["filters.include_bots"] is True


def _bot():
    return {"name": "Helper", "type": "bot_chat", "id": 1234, "messages": [
        {"id": 1, "type": "message", "date": "2026-06-01T10:00:00", "date_unixtime": "1780300800", "from": "Helper",
         "from_id": "user1234", "text": "hi"}]}


WRONG = ["filters: {include_bots: 'false'}\n", _selection("onyl")]


@needs_db
@pytest.mark.parametrize("wrong", WRONG)
@pytest.mark.parametrize("way", ["json", "html", "folder"])
def test_no_way_in_stores_anything(conn, config_yaml, tmp_path, wrong, way):
    config_yaml(wrong)
    export = tmp_path / "export"
    export.mkdir()
    if way == "html":
        (export / "messages.html").write_text(
            '<div class="page_header"><div class="text bold">Helper</div></div><div class="history">'
            '<div class="message default clearfix" id="message1"><div class="body">'
            '<div class="pull_right date details" title="01.06.2026 10:00:00 UTC+00:00">10:00</div>'
            '<div class="from_name">Helper</div><div class="text">hi</div></div></div></div>')
    else:
        (export / "result.json").write_text(json.dumps(
            {"personal_information": {"user_id": 1, "first_name": "Me"}, "chats": {"list": [_bot()]}}))
    with pytest.raises(cfg.SettingError, match="can't be read, so nothing is imported"):
        svc.import_path(export / "result.json" if way == "json" else export, cfg.Config.load(conn), tmp_path / "work")
    conn.rollback()
    assert conn.execute("SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM chats)").fetchone() == (0, 0)


@needs_db
@pytest.mark.parametrize("wrong", WRONG)
def test_a_pull_stops_before_it_asks_telegram_for_anything(conn, config_yaml, monkeypatch, wrong):
    from tealeaves.importers import telegram_api
    config_yaml(wrong)
    monkeypatch.setattr(cfg, "read_secret", lambda *a, **k: pytest.fail("the pull went on"))
    with pytest.raises(cfg.SettingError, match="nothing is imported"):
        asyncio.run(telegram_api.pull(conn, cfg.Config.load(conn)))
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM imports").fetchone()[0] == 0


# ------------------------------------------------------------------------------------------- the hint in Settings, and names that let more in (#655)

BOTS = "filters.include_bots"
UNREAD = 'data-savebar="unread">'
ELSEWHERE = "Nothing is imported, because a setting has to be corrected. Status says which."
IN_SETTINGS = "Bots: {} in config.yaml can't be read, so nothing is imported. Save the box as you want it, or correct the file."


def _bots(page: str) -> bool:
    """Whether the box is ticked."""
    import re
    return "checked" in re.search(r'<input[^>]*name="filters\.include_bots"[^>]*>', page)[0]


@needs_db
@pytest.mark.parametrize("text, named", [
    ("filters: {include_bots: 'false'}\n", f"{BOTS}: 'false'"), ("filters: {include_bots: 'true'}\n", f"{BOTS}: 'true'"),
    ("filters: {include_bots: false, include_bots: true}\n", f"{BOTS} (there more than once)")])
def test_settings_says_that_a_switch_cant_be_read_and_saves_the_box_as_it_is(conn, config_yaml, text, named):
    config_yaml(text)
    client = _client()
    page = client.get("/settings/importing").text
    assert IN_SETTINGS.format(named) in _text(page) and not _bots(page) and _text(page).count("can't be read") == 1
    assert UNREAD in page  # Save works before anything on the page changes
    saved = client.post("/settings/importing", data={"filters.group_size_limit": "50"})
    assert "Saved." in _text(saved.text) and "can't be read" not in _text(saved.text) and not _bots(saved.text)
    assert UNREAD not in saved.text and "data-savebar>" in saved.text
    conn.rollback()
    c = cfg.Config.load(conn)
    assert not c.unread and c[BOTS] is False


@needs_db
@pytest.mark.parametrize("text, said", [
    ("filters: {include_bots: true}\nfilters: {include_bots: false}\n", True), ("filters: true\n", True), ("filters: [a]\n", True),
    (_selection("onyl"), True), ("filters: {exclude: 'chats:[1]', include_bots: 'false'}\n", True), ("history_from: 2020-01-01\n", True),
    ("filters: {include_bots: 'false', history_from: 2020}\n", False), ("filters: {include_bots: true, bot: no}\n", False), ("", False)])
def test_settings_says_so_too_when_no_box_can_correct_it(conn, config_yaml, text, said):
    config_yaml(text)
    client = _client()
    assert (ELSEWHERE in _text(client.get("/settings/importing").text)) is said
    assert ELSEWHERE not in _text(client.get("/settings/analysis").text)


@needs_db
def test_a_switch_that_can_be_read_is_left_alone(conn, config_yaml):
    config_yaml("filters: {include_bots: false, include_channels: 'false'}\n")
    client = _client()
    client.post("/settings/importing", data={"filters.group_size_limit": "50"})
    conn.rollback()
    assert [k for k, in conn.execute("SELECT key FROM settings WHERE source = 'ui'")] == ["filters.include_channels"]


@needs_db
def test_a_switch_in_the_environment_is_corrected_there(conn, config_yaml, monkeypatch):
    monkeypatch.setenv(cfg.env_name(BOTS), "never")
    client = _client()
    text = _text((page := client.get("/settings/importing").text))
    assert UNREAD not in page  # a save of this page corrects nothing
    assert (f"Bots: {cfg.env_name(BOTS)}=never in the server's environment can't be read, so nothing is imported. Status has the "
            "line to correct.") in text
    client.post("/settings/importing", data={"filters.group_size_limit": "50"})
    conn.rollback()
    assert cfg.Config.load(conn).unread
    # a misspelled name of a variable, which can keep out what is ticked here
    monkeypatch.delenv(cfg.env_name(BOTS))
    monkeypatch.setenv(BOT := "TEALEAVES__FILTERS__INCLUDE_BOT", "false")
    cfg.set_ui_setting(conn, BOTS, True)
    conn.commit()
    said = f"{BOT}=false in the environment looks like a misspelled {BOTS}, which is true."
    line = f"{BOT}=false looks like a misspelled {BOTS} , so nothing is imported. Correct it"
    client.post("/settings/importing", data={"filters.group_size_limit": "50", BOTS: "on"})
    page = client.get("/settings/importing").text
    assert f"{line}, or save the box unticked." in _text(page) and not _bots(page) and "Bots: off here" not in _text(page)
    status = _text(client.get("/status").text)
    assert (f"Nothing is imported, because a setting seems to be misspelled. {said} Going on could bring in what that line is meant to "
            "keep out. Correct it or take it out, then run docker compose up -d.") in status and "match no setting" not in status
    monkeypatch.setenv(cfg.env_name(BOTS), "true")  # which locks the box
    assert f"{line}." in _text(client.get("/settings/importing").text)
    monkeypatch.delenv(cfg.env_name(BOTS))
    client.post("/settings/importing", data={"filters.group_size_limit": "50"})
    conn.rollback()
    assert not cfg.Config.load(conn).unread


@needs_db
def test_a_misspelled_line_of_the_file_is_named_and_gone_with_a_save(conn, config_yaml, caplog):
    config_yaml("filters: {include_bots: true, include_bot: false}\n")
    said = f"filters.include_bot: false in config.yaml looks like a misspelled {BOTS}, which is true."
    client = _client()
    page = client.get("/settings/importing").text
    assert f"filters.include_bot: false looks like a misspelled {BOTS} , so nothing is imported. Correct it, or save the box." in _text(
        page) and not _bots(page)
    assert f"{said} Nothing is imported until that line is corrected or taken out." in _said(caplog)
    for path in ("/", "/status", "/import"):
        assert f"{said} Going on could bring in" in _text(client.get(path).text), path
    client.post("/settings/importing", data={"filters.group_size_limit": "50"})
    conn.rollback()
    assert not cfg.Config.load(conn).unread and cfg.Config.load(conn)[BOTS] is False


@pytest.mark.parametrize("text, variables, named", [
    ("filters: {include_bots: true}\n", {"FILTERS__INCLUDE_BOT": "false"}, "TEALEAVES__FILTERS__INCLUDE_BOT=false"),
    ("filters: {include_bots: true}\n", {"FILTERS__BOTS": "no"}, "TEALEAVES__FILTERS__BOTS=no"),
    ("filters: {include_bots: true}\n", {"INCLUDE_BOTS": "'false'"}, "TEALEAVES__INCLUDE_BOTS='false'"),
    ("filters: {include_bots: true}\n", {"FILTERS_INCLUDE_BOTS": "{a"}, "TEALEAVES__FILTERS_INCLUDE_BOTS"),
    ("filters: {include_channels: true, include_chanels: false}\n", {}, "filters.include_chanels: false"),
    ("filters: {include_saved_messages: true, saved-messages: false}\n", {}, "filters.saved-messages: false"),
    ("filters: {include_bots: true}\ninclude_bots: false\n", {}, "include_bots: false"),
    ("filters: {include_bots: true}\nfilter: {include_bots: false}\n", {}, "filter.include_bots: false"),
    ("filters: {include_bots: true}\nfilters.include_bots: false\n", {}, f"{BOTS}: false"),
    (_selection("all_except") + f"{KEY}: only\n", {}, f"{KEY}: only"),
    ("import: {platforms: {telegram: {selection: all_except, selction: ask}}}\n", {}, "import.platforms.telegram.selction: ask"),
    ("import: {platforms: {telegram: {selection: all}, telegram.selection: all_except}}\n", {}, f"{KEY}: all_except"),
    ("", {"IMPORT__PLATFORMS__TELEGRAM__SELECTION": "all_except", "IMPORT__SELECTION": "only"}, "TEALEAVES__IMPORT__SELECTION=only"),
    ("", {"FILTERS__INCLUDE_BOTS": "true", "FILTERS__INCLUDE_BOT": "false"}, "TEALEAVES__FILTERS__INCLUDE_BOT=false"),
    ("filters: {include_channels: true, chanels: false}\n", {}, "filters.chanels: false"),
    ("filters: {include_saved_messages: true, include_saved: false}\n", {}, "filters.include_saved: false"),
    ("filters: {include_bots: true}\n", {"FILTER": "{include_bots: false}"}, "TEALEAVES__FILTER"),
    (_selection("all_except"), {"IMPORT__PLATFORM__TELEGRAM": "{selection: only}"}, "TEALEAVES__IMPORT__PLATFORM__TELEGRAM")])
def test_a_misspelled_name_that_asks_for_less_stops_imports(config_yaml, monkeypatch, text, variables, named):
    config_yaml(text)
    for name, value in variables.items():
        monkeypatch.setenv(cfg.ENV_PREFIX + name, value)
    assert _unread() == [named]


@pytest.mark.parametrize("text, variables", [
    ("filters: {include_bot: false}\n", {}), ("filters: {include_bot: true}\n", {}), ("filters: {include_bots: false, include_bot: true}\n", {}),
    ("filters: {include_bots: true, include_bot: true}\n", {}), ("filters: {include_bots: true, include_bot: }\n", {}),
    ("filters: {include_bots: true, include_chanels: false}\n", {}), ("filters: {include_bots: true, collection: false}\n", {}),
    ("filters: {include_bots: true}\n", {"FILTERS__INCLUDE_BOT": "true"}), ("filters: {include_bots: true}\n", {"FILTERS__INCLUDE_BOT": " "}),
    ("filters: {include_bot: false}\n", {"FILTERS__INCLUDE_BOTS": "true"}),  # which wins over the whole file
    ("filters: {include_bots: true, bots: []}\n", {}), ("filters: {include_channels: true}\n", {"FILTERS__CHANNELS": "{}"}),
    ("filters: {include_bots: true}\njunk: &a {b: *a}\n", {}),
    # names of something else
    (_selection("all_except") + "model_selection: small\nwhatsapp: {selection: only}\n", {"IMPORT__PLATFORMS__WHATSAPP__SELECTION": "only"}),
    ("import: {platforms: {telegram: {selection: all_except}, instagram: {selection: ask}}}\nanalysis: {selection: cards}\n", {}),
    ("filters: {include_channels: true, include_channels_from: 2020}\nnotifications.channel: ops\n", {"ALERTS__CHANNEL": "ops"}),
    ("filters: {include_bots: true, no_include_bots: false}\nanalysis: {include_bots: false}\nnotes: {bots: a text}\n", {}),
    (_selection("only") + f"{KEY}: ask\n", {}), (_selection("ask") + f"{KEY}: only\n", {}), (_selection("all_except") + f"{KEY}: all\n", {})])
def test_a_misspelled_name_that_lets_nothing_more_in_is_only_logged(config_yaml, monkeypatch, text, variables):
    config_yaml(text)
    for name, value in variables.items():
        monkeypatch.setenv(cfg.ENV_PREFIX + name, value)
    assert _unread() == []


@needs_db
@pytest.mark.parametrize("text, variables, named", [
    ("filters: {include_channels: true, channels: [Quillon Vash, Quillon group]}\n", {}, "filters.channels in config.yaml"),
    ("filters: {include_bots: true, bots: quillon-token}\n", {}, "filters.bots in config.yaml"),
    ("filters: {include_bots: true}\n", {"BOT": "123456:ABC-quillon-token"}, "TEALEAVES__BOT in the environment"),
    ("filters: {include_bots: true}\n", {"FILTERS__INCLUDE_BOT": "false # quillon-token"}, "TEALEAVES__FILTERS__INCLUDE_BOT in the environment"),
    ("filters: {include_bots: true}\n", {"FILTER": "{include_bots: false, exclude: {chats: [Quillon Vash]}}"}, "TEALEAVES__FILTER in the environment")])
def test_the_notice_of_a_misspelled_name_shows_no_value_but_a_choice(conn, config_yaml, monkeypatch, caplog, text, variables, named):
    """It can be a list of names, or a token."""
    config_yaml(text)
    for name, value in variables.items():
        monkeypatch.setenv(cfg.ENV_PREFIX + name, value)
    client = _client()
    pages = {path: _text(client.get(path).text) for path in ("/", "/status", "/import", "/settings/importing", "/settings/server")}
    said = " ".join(_said(caplog))
    assert f"{named} looks like a misspelled" in said and all(f"{named} looks like a misspelled" in pages[p] for p in ("/", "/status", "/import"))
    assert named.split()[0] + " looks like a misspelled" in pages["/settings/importing"]
    assert not re.search("quillon|vash", " ".join([said, caplog.text, *pages.values()]), re.I)


@needs_db
def test_a_page_from_before_the_file_changed_undoes_nothing(conn, config_yaml):
    """Settings was open with the box ticked, then include_bot: false was written, and something else is saved in that tab."""
    config_yaml("filters: {include_bots: true}\n")
    client = _client()
    page = client.get("/settings/importing").text
    shown = dict(re.findall(r'name="(filters\.\w+\.shown)" value="(\w+)"', page))
    assert shown == {f"{BOTS}.shown": "on", "filters.include_channels.shown": "off", "filters.include_saved_messages.shown": "off"}
    config_yaml("filters: {include_bots: true, include_bot: false}\n")
    for form in ({BOTS: "on", **shown}, {BOTS: "on"}):  # the second as a page from before this version sends it
        client.post("/settings/importing", data={"filters.group_size_limit": "60", **form})
        conn.rollback()
        assert _unread(conn) == ["filters.include_bot: false"] and cfg.Config.load(conn)["filters.group_size_limit"] == 60
    client.post("/settings/importing", data={"filters.group_size_limit": "60", **shown})  # unticked there
    conn.rollback()
    assert _unread(conn) == [] and cfg.Config.load(conn)[BOTS] is False
    # and ticked on a page that showed the notice
    cfg.set_ui_setting(conn, BOTS, None)
    conn.execute("DELETE FROM settings WHERE key = %s", (BOTS,))
    conn.commit()
    client.post("/settings/importing", data={"filters.group_size_limit": "60", BOTS: "on", f"{BOTS}.shown": "unread"})
    conn.rollback()
    assert _unread(conn) == [] and cfg.Config.load(conn)[BOTS] is True


@needs_db
def test_a_value_saved_in_settings_wins_over_a_misspelled_line_of_the_file(conn, config_yaml):
    config_yaml("filters: {include_bots: true, include_bot: false}\n")
    assert _unread(conn) == ["filters.include_bot: false"]
    cfg.set_ui_setting(conn, BOTS, True)
    assert _unread(conn) == [] and cfg.Config.load(conn)[BOTS] is True


# ------------------------------------------------------------------------------------------- what a page says of a value (#655)

@needs_db
@pytest.mark.parametrize("text, key, saved, differs", [
    ("analysis: {own_model_reads: standins}\n", "analysis.own_model_reads", "stand_ins", False),
    ("analysis: {own_model_reads: standins}\n", "analysis.own_model_reads", "names", True),
    ("anonymiser: {dates: relatve}\n", "anonymiser.dates", "exact", True), ("anonymiser: {dates: relatve}\n", "anonymiser.dates", "relative", False)])
def test_what_differs_from_the_file_goes_by_how_the_file_is_read(conn, config_yaml, text, key, saved, differs):
    config_yaml(text)
    cfg.set_ui_setting(conn, key, saved)
    conn.commit()
    assert ("Changed here" in _text(_client().get("/settings/sharing").text)) is differs


@needs_db
@pytest.mark.parametrize("recorded, route", [
    (True, "outside"), (1, "outside"), ("yes", "outside"), ("false", "outside"), (False, "local"), (0, "local"), ("", "local"), (None, "outside")])
def test_an_old_run_is_read_as_it_was_then(conn, recorded, route):
    """Until #657 any value but an empty one switched the outside model on, and the run that recorded it used that model."""
    config = {"analysis": {"outside": {"enabled": recorded}, "routes": {"open_loops": "outside"}}}
    conn.execute("""INSERT INTO analysis_runs (kind, status, started_at, code_version, config_hash, config, result)
                    VALUES ('open_loops', 'done', now(), 'test', 'test', %s, %s)""", (json.dumps(config), json.dumps({"person_id": 7})))
    assert runs.person_route(conn, "open_loops", 7) == route
