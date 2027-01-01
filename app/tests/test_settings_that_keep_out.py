"""filters.exclude and filters.history_from say what stays out, so nothing is imported while one of them can't be read
(#639, #640). Going on without it would bring in a chat or the messages that were meant to stay out, and nothing said so.

The tests with a page or an import need DATABASE_URL (see conftest.py); skipped without it.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tealeaves import config as cfg, importer_service as svc

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

EXCLUDE, SINCE = "TEALEAVES__FILTERS__EXCLUDE", "TEALEAVES__FILTERS__HISTORY_FROM"
TITLE = "Nothing is imported, because a setting can't be read."


@pytest.fixture(autouse=True)
def config_yaml(tmp_path, monkeypatch):
    """Writes the config.yaml of this install, which has no TEALEAVES__ variable."""
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX)]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(cfg, "_warned_env", set())
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return (tmp_path / "config.yaml").write_text


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


def _unread(conn=None):
    return [u.set_as for u in cfg.Config.load(conn).unread]


# ------------------------------------------------------------------------------------------- what can be read

@pytest.mark.parametrize("written, ids", [
    ("{chats: [1234, 5678]}", [1234, 5678]), ("{chats: ['1234']}", ["1234"]), ("{chats:[1234]}", [1234]),
    ("{chats: [html-0123456789abcdef]}", ["html-0123456789abcdef"]),
    ("{chats: []}", []), ("{chats: }", None), ("{}", None), ("null", None), ("", None), ("[]", None),
    ("{people: [], chats: [1234]}", [1234]), ("{people: , chats: []}", [])])  # people: was in the example before 0.6.0
def test_a_list_of_chats_that_can_be_read(config_yaml, monkeypatch, written, ids):
    config_yaml(f"filters:\n  exclude: {written}\n")
    assert _unread() == [] and (cfg.Config.load().get("filters.exclude.chats") or None) == (ids or None)
    config_yaml("")
    monkeypatch.setenv(EXCLUDE, written)
    assert _unread() == [] and (cfg.Config.load().get("filters.exclude.chats") or None) == (ids or None)


def test_a_list_with_a_line_for_each_chat(config_yaml):
    config_yaml("filters:\n  exclude:\n    chats:\n      - 1234   # an old group\n      - 5678\n")
    assert _unread() == [] and cfg.Config.load()["filters.exclude.chats"] == [1234, 5678]


@pytest.mark.parametrize("written", [
    "chats:[1234]", "[1234]", "1234", "{chats:1234}", "{chats: 1234}", "{chats: '1234'}", "{chats: 1234, 5678}", "{chat: [1234]}",
    "{chats: [1234 5678]}", "{chats: [Robin]}", "{chats: [-1001234]}", "{chats: [0]}", "{chats: [true]}", "{chats: [1.5]}",
    "{chats: [null]}", "{chats: {1234: }}", "{chats: [1234], people: [5678]}"])
def test_a_list_of_chats_that_cant_be_read(config_yaml, monkeypatch, written):
    config_yaml(f"filters:\n  exclude: {written}\n")
    assert _unread() == ["filters.exclude"]
    config_yaml("filters:\n  exclude: {chats: [1]}\n")  # which the variable would win over
    monkeypatch.setenv(EXCLUDE, written)
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.in_env, u.example) == (EXCLUDE, True, EXCLUDE + "={chats: [1234, 5678]}")


@pytest.mark.parametrize("name, value", [("CHATS", "1234"), ("CHATS", "[1234"), ("CHATS", "[Robin]"), ("CHAT", "[1234]")])
def test_a_variable_for_the_chats_alone(monkeypatch, name, value):
    monkeypatch.setenv(f"{EXCLUDE}__{name}", value)
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.example) == (
        f"{EXCLUDE}__{name}", f"{EXCLUDE}__CHATS=[1234, 5678]" if name == "CHATS" else EXCLUDE + "={chats: [1234, 5678]}")
    monkeypatch.delenv(f"{EXCLUDE}__{name}")
    monkeypatch.setenv(f"{EXCLUDE}__CHATS", "[1234]")
    assert _unread() == []


@pytest.mark.parametrize("written, day", [("2020-01-01", "2020-01-01"), ("'2020-01-01'", "2020-01-01"), ("", None), ("null", None),
                                          ("''", "")])
def test_a_start_date_that_can_be_read(config_yaml, monkeypatch, written, day):
    config_yaml(f"filters:\n  history_from: {written}\n")
    assert _unread() == [] and cfg.Config.load()["filters.history_from"] == day
    config_yaml("")
    monkeypatch.setenv(SINCE, written)
    assert _unread() == [] and cfg.Config.load()["filters.history_from"] == day


@pytest.mark.parametrize("written", ["01.01.2020", "January 2020", "2020-1-5", "2020/01/01", "2020-02-30", "2020", "2020-06", "20200101",
                                     "2020-01-01 10:00", "[2020]", "false", "２０２０-01-01"])
def test_a_start_date_that_cant_be_read(config_yaml, monkeypatch, written):
    config_yaml(f"filters:\n  history_from: {written}\n")
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.example) == (f"filters.history_from: {written}", "filters:\n  history_from: 2020-01-01")
    config_yaml("filters:\n  history_from: 2020-01-01\n")  # which the variable would win over
    monkeypatch.setenv(SINCE, written)
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.example) == (f"{SINCE}={written}", f"{SINCE}=2020-01-01")


def test_a_start_date_that_isnt_yaml_in_the_environment(monkeypatch):
    monkeypatch.setenv(SINCE, "@2020")
    assert _unread() == [f"{SINCE}=@2020"]
    assert not cfg.from_env().problems  # which says that another value is used in its place
    assert cfg.Config.load().env == {"filters.history_from": SINCE}  # so Settings can't change it


@pytest.mark.parametrize("text, named", [
    ("filters:\n  exclude:\n  chats: [1234]\n", "filters.chats"), ("filters:\nexclude:\n  chats: [1234]\n", "exclude"),
    ("filters:\n  exclude.chats: [1234]\n", "filters.exclude.chats"), ("filters.exclude: {chats: [1234]}\n", "filters.exclude"),
    ("filters.exclude.chats: [1234]\n", "filters.exclude.chats"), ("filters:\n  exclude:{chats:[1234]}\n", "filters"),
    ("filters: [exclude]\n", "filters"), ("history_from: 2020-01-01\n", "history_from: 2020-01-01"),
    ("filters.history_from: 2020-01-01\n", "filters.history_from: 2020-01-01"),
    ("filters:\n  exclude: {chats: [1]}\n  exclude.chats: [1234]\n", "filters.exclude.chats"),
    ("import:\n  exclude: {chats: [1234]}\n", "import.exclude"), ("filters:\n  Exclude: {chats: [1234]}\n", "filters.Exclude"),
    ("filters:\n  exclude_chats: [1234]\n", "filters.exclude_chats"),
    ("filters:\n  history-from: 2020-01-01\n", "filters.history-from: 2020-01-01")])
def test_a_setting_in_another_place_of_the_file_sets_nothing_and_is_named(config_yaml, text, named):
    config_yaml(text)
    assert _unread() == [named]


def test_a_name_without_a_value_in_another_place_is_fine(config_yaml):
    config_yaml("exclude:\nfilters:\n  chats: []\n  exclude.chats: []\n")
    assert _unread() == []


@pytest.mark.parametrize("name", ["FILTERS__CHATS", "EXCLUDE__CHATS", "FILTERS__EXCLUDE_CHATS", "HISTORY_FROM", "FILTERS"])
def test_a_variable_that_nothing_reads_is_named(monkeypatch, name):
    monkeypatch.setenv(cfg.ENV_PREFIX + name, "2020-01-01" if name == "HISTORY_FROM" else "[1234]")
    assert {u.set_as.split("=")[0] for u in cfg.Config.load().unread} == {cfg.ENV_PREFIX + name}


@pytest.mark.parametrize("text, named", [
    ("filters:\n  exclude:\n    chats: [1234]\n    chats: [5678]\n", "filters.exclude"),
    ("filters:\n  exclude: {chats: [1234]}\n  exclude: {chats: [5678]}\n", "filters.exclude"),
    ("filters:\n  exclude: {chats: [1234]}\ntimezone: UTC\nfilters:\n  group_size_limit: 20\n", "filters"),
    ("filters:\n  history_from: 2020-01-01\n  history_from: 2021-01-01\n", "filters.history_from")])
def test_a_name_that_is_there_twice_doesnt_lose_the_first(config_yaml, text, named):
    config_yaml(text)
    c = cfg.Config.load()
    assert [u.set_as for u in c.unread] == [f"{named} (there more than once)"]
    cfg.env_lines(c)  # and it can be printed


def test_a_name_that_takes_the_place_of_a_merged_one_is_there_once(config_yaml):
    config_yaml("x: &a {chats: [1]}\nfilters:\n  exclude:\n    <<: *a\n    chats: [1234]\n")
    assert _unread() == [] and cfg.Config.load()["filters.exclude.chats"] == [1234]


def test_the_example_added_to_the_end_of_the_file_doesnt_undo_the_rest(config_yaml):
    text = "filters:\n  group_size_limit: 20\n  exclude: chats:[1234]\n  history_from: 01.01.2020\n"
    config_yaml(text)
    (u,) = cfg.Config.load().unread
    assert (u.set_as, u.example) == ("filters.exclude and filters.history_from: 01.01.2020",
                                     "filters:\n  exclude:\n    chats: [1234, 5678]\n  history_from: 2020-01-01")
    config_yaml(text + u.example)
    assert _unread() == ["filters (there more than once)"]
    config_yaml(u.example)
    assert _unread() == []


@pytest.mark.parametrize("text, variables, named", [
    ("filters:\n  exclude: chats:[1]", {"EXCLUDE__CHATS": "[Robin]"}, [f"{EXCLUDE}__CHATS"]),
    ("", {"EXCLUDE": "{chat: [1]}", "EXCLUDE__CHATS": "[2]"}, [EXCLUDE]),
    ("filters:\n  exclude: chats:[1]", {"EXCLUDE": "chats:[1]"}, [EXCLUDE]),
    ("filters: {history_from: 2020}", {"HISTORY_FROM": "2021"}, [f"{SINCE}=2021"]),
    ("filters.exclude: {chats: [1]}", {"EXCLUDE": "{chats: [1]}"}, []),
    ("filters.exclude: {chats: [1]}", {"HISTORY_FROM": "2020-01-01"}, ["filters.exclude"])])
def test_the_place_that_has_to_be_corrected_is_named(config_yaml, monkeypatch, text, variables, named):
    config_yaml(text + "\n")
    for name, value in variables.items():
        monkeypatch.setenv(f"TEALEAVES__FILTERS__{name}", value)
    assert _unread() == named


@needs_db
def test_a_date_picked_in_settings_wins_over_one_in_the_wrong_place(conn, config_yaml):
    config_yaml("history_from: 2020-01-01\n")
    assert _unread(conn) == ["history_from: 2020-01-01"]
    cfg.set_ui_setting(conn, "filters.history_from", "2020-01-01")
    assert _unread(conn) == []


@needs_db
def test_what_wins_over_the_file_counts(conn, config_yaml, monkeypatch):
    config_yaml("filters:\n  exclude: chats:[1234]\n  history_from: 01.01.2020\n")
    assert _unread(conn) == ["filters.exclude and filters.history_from: 01.01.2020"]
    cfg.set_ui_setting(conn, "filters.history_from", "2020-01-01")
    monkeypatch.setenv(f"{EXCLUDE}__CHATS", "[1234]")
    c = cfg.Config.load(conn)
    assert c.unread == [] and (c["filters.exclude"], c["filters.history_from"]) == ({"chats": [1234]}, "2020-01-01")
    config_yaml("filters:\n  exclude: {chat: [1234]}\n")  # the variable's list is added to this one
    assert _unread(conn) == ["filters.exclude"]


def test_an_empty_filters_takes_a_variable(config_yaml, monkeypatch):
    config_yaml("filters:\n")
    monkeypatch.setenv(f"{EXCLUDE}__CHATS", "[1234]")
    assert _unread() == [] and cfg.Config.load()["filters.exclude.chats"] == [1234]


# ------------------------------------------------------------------------------------------- what is said

@needs_db
def test_the_app_starts_and_the_log_names_it_once_without_what_is_in_the_list(conn, config_yaml, caplog):
    config_yaml("filters:\n  exclude: {chats: [Robin]}\n  history_from: 01.01.2020\n")
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"), _client() as client:
        for page in ("/", "/status", "/import", "/chats", "/people", "/settings/importing", "/settings/server"):
            assert client.get(page).status_code == 200, page
    assert [r.getMessage() for r in caplog.records if r.name == "tealeaves.config"] == [
        "filters.exclude and filters.history_from: 01.01.2020 in config.yaml can't be read, so nothing is imported until it is "
        "corrected. It is written like this: filters: {exclude: {chats: [1234, 5678]}, history_from: 2020-01-01}"]


@needs_db
def test_the_pages_show_what_to_correct(conn, config_yaml, monkeypatch):
    config_yaml("filters:\n  exclude: chats:[1234]\n")
    client = _client()
    for page in ("/", "/status", "/import"):
        text = _text(client.get(page).text)
        assert TITLE in text and ("In config.yaml, filters.exclude can't be read. Write it like this, with your own values, under the "
                                  "one filters: of the file. What waits is imported within a minute. The id of a chat is a number, without "
                                  "the -100 or the minus sign that some apps put in front. filters: exclude: chats: [1234, 5678]") in text, page
    config_yaml("")
    monkeypatch.setenv(SINCE, "01.01.2020")
    text = _text(client.get("/status").text)
    assert (f"In .env, {SINCE}=01.01.2020 can't be read. Write it like this, with your own values, then run docker compose up -d. "
            f"{SINCE}=2020-01-01") in text
    assert "need a look" not in text  # the notice for other variables, which says that another value is used
    monkeypatch.setenv(SINCE, "2020-01-01")
    for page in ("/", "/status", "/import"):
        assert TITLE not in _text(client.get(page).text), page


@needs_db
def test_import_says_that_an_upload_and_a_pull_wait(conn, config_yaml, monkeypatch):
    from tealeaves import telegram_account as tg
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    monkeypatch.setattr(tg, "api_credentials", lambda: (1, "hash"))
    monkeypatch.setattr(tg.DbStore, "load", lambda self: {
        "session_enc": b"x", "logged_in_at": datetime(2026, 11, 1, tzinfo=timezone.utc)})
    config_yaml("filters:\n  history_from: 01.01.2020\n")
    client = _client()
    res = client.post("/import/pull", follow_redirects=False)
    assert "once+what+the+notice+above+says+is+done" in res.headers["location"]
    config_yaml("")
    assert "within+a+minute" in client.post("/import/pull", follow_redirects=False).headers["location"]
    assert "The importer picks it up within a minute" in _text(client.get("/import?uploaded=1").text)
    config_yaml("filters:\n  history_from: 01.01.2020\n")
    assert "The importer picks it up once what the notice above says is done" in _text(client.get("/import?uploaded=1").text)


@needs_db
def test_saving_the_section_doesnt_clear_a_date_that_cant_be_read(conn, config_yaml):
    config_yaml("filters:\n  history_from: 01.01.2020\n")
    client = _client()
    assert ("It is set to 01.01.2020 , which is no date that tealeaves can read, so nothing is imported. Pick a date here, or "
            "correct it in config.yaml.") in _text(client.get("/settings/importing").text)
    # the browser would empty the control, and the page would then count an unsaved change
    assert re.search(r'name="filters.history_from" value=""', client.get("/settings/importing").text)
    client.post("/settings/importing", data={"filters.history_from": "", "filters.group_size_limit": "60"})  # a browser shows it empty
    conn.rollback()
    c = cfg.Config.load(conn)
    assert c["filters.group_size_limit"] == 60 and c["filters.history_from"] == "01.01.2020" and c.unread
    client.post("/settings/importing", data={"filters.history_from": "2020-01-01"})
    conn.rollback()
    assert _unread(conn) == []
    client.post("/settings/importing", data={"filters.history_from": ""})  # a date that can be read is cleared
    conn.rollback()
    assert cfg.Config.load(conn)["filters.history_from"] is None


# ------------------------------------------------------------------------------------------- what is imported

def _export():
    def chat(cid, name):
        return {"name": name, "type": "personal_chat", "id": cid, "messages": [
            {"id": n, "type": "message", "date": f"{year}-06-01T10:00:00", "date_unixtime": str((year - 1970) * 31556952 + 13000000),
             "from": name, "from_id": f"user{cid}", "text": "hi"} for n, year in ((1, 2019), (2, 2021))]}
    return {"personal_information": {"user_id": 1, "first_name": "Me"},
            "chats": {"list": [chat(1234, "Robin"), chat(5678, "Kim")]}}


def _stored(conn):
    conn.rollback()
    return conn.execute("""SELECT c.platform_chat_id, m.platform_message_id FROM messages m JOIN chats c ON c.id = m.chat_id
                           ORDER BY 1, 2""").fetchall()


@needs_db
@pytest.mark.parametrize("wrong, right, stored", [
    ("exclude: chats:[1234]", "exclude: {chats: [1234]}", [("5678", "1"), ("5678", "2")]),
    ("history_from: 01.01.2020", "history_from: 2020-01-01", [("1234", "2"), ("5678", "2")])])
def test_exports_and_pulls_wait_until_it_is_corrected(conn, config_yaml, monkeypatch, tmp_path, wrong, right, stored):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "result.json").write_text(json.dumps(_export()))
    config_yaml(f"import:\n  inbox_dir: {inbox}\nfilters:\n  {wrong}\n")
    svc.request_pull(conn)
    conn.commit()
    pulls, rounds, tidied = [], [], []
    monkeypatch.setattr(svc, "run_api_pull", lambda c, started_by=None: pulls.append(started_by) or {"status": "done"})
    monkeypatch.setattr(svc, "_housekeep_photos", lambda c: tidied.append(1))
    monkeypatch.setattr(svc, "time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(svc, "signal", SimpleNamespace(signal=lambda s, h: None, SIGTERM=15))
    monkeypatch.setattr(svc, "_stopping", False)

    def idle(seconds):
        rounds.append((_stored(conn), list(pulls), (inbox / "result.json").exists()))
        if len(rounds) == 2:
            raise SystemExit(0)
        config_yaml(f"import:\n  inbox_dir: {inbox}\nfilters:\n  {right}\n")
    monkeypatch.setattr(svc, "_idle", idle)
    with pytest.raises(SystemExit):
        svc.main()
    assert rounds == [([], [], True), (stored, ["pull_now"], False)] and tidied == [1, 1]


@needs_db
def test_nothing_is_stored_by_another_way_in(conn, config_yaml, tmp_path):
    from tealeaves.importers import telegram_desktop
    config_yaml("filters:\n  exclude: chats:[1234]\n  history_from: 2020\n")
    path = tmp_path / "result.json"
    path.write_text(json.dumps(_export()))
    with pytest.raises(cfg.SettingError, match="filters.exclude and filters.history_from: 2020 in config.yaml"):
        telegram_desktop.import_file(conn, path, cfg.Config.load(conn))
    assert _stored(conn) == [] and conn.execute("SELECT count(*) FROM chats").fetchone()[0] == 0
