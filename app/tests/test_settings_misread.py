"""Settings of config.yaml that were misread without a word (#647): the choice for new chats and the three that let more in
stop every import while they can't be read, and a name written with dots, or there twice, is named in the log.

The tests with a page or an import need DATABASE_URL (see conftest.py); skipped without it.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import yaml

from tealeaves import config as cfg, importer_service as svc, telegram_account as tg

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
    client.post("/settings/importing", data={"filters.group_size_limit": "60"})
    conn.rollback()
    c = cfg.Config.load(conn)
    assert c["filters.group_size_limit"] == 60 and c.unread and c["filters.include_bots"] == "false"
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
