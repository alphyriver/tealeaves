"""A date or a time in config.yaml means the same with quotes and without (#635). YAML's own reading of one, a date object or
a number, stopped the app at its start. A value that still can't be used is named with its key.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
from __future__ import annotations

import os

import pytest
import yaml

from tealeaves import config as cfg

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def config_yaml(tmp_path, monkeypatch):
    """Writes the config.yaml of this install, which has no TEALEAVES__ variable."""
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX)]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return (tmp_path / "config.yaml").write_text


def _app():
    """The web app: used in a with, it starts as the container does."""
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _kept(conn, key):
    conn.rollback()  # what the start wrote since
    return conn.execute("SELECT value FROM settings WHERE key = %s AND source = 'yaml'", (key,)).fetchone()[0]


@pytest.mark.parametrize("written", ["2020-01-01", "'2020-01-01'", '"2020-01-01"'])
def test_the_app_starts_with_a_date_with_or_without_quotes(conn, config_yaml, written):
    config_yaml(f"filters:\n  history_from: {written}\n")
    with _app() as client:
        assert 'value="2020-01-01"' in client.get("/settings/importing").text
    assert _kept(conn, "filters.history_from") == "2020-01-01"
    c = cfg.Config.load(conn)
    assert c.get("filters.history_from") == "2020-01-01" and cfg.is_set(c, "filters.history_from")
    assert "TEALEAVES__FILTERS__HISTORY_FROM=2020-01-01" in cfg.env_lines(c)


@pytest.mark.parametrize("written", ["2020-01-01 10:00:00", "2020-01-01T10:00:00Z", "2020-1-5 9:30:00 +8", "2020-02-30",
                                     "13:30", "12:30:45", "1:30.5", "-1:30", "0x_"])
def test_a_date_or_time_is_the_text_that_is_written_wherever_it_stands(conn, config_yaml, monkeypatch, written):
    config_yaml(f"me:\n  display_name: {written}\n  names: [{written}, Robin]\nfilters:\n  exclude:\n    {written}: {written}\n")
    with _app() as client:
        assert client.get("/settings").status_code == 200
    assert _kept(conn, "me.display_name") == written and _kept(conn, "me.names") == [written, "Robin"]
    assert _kept(conn, "filters.exclude") == {"chats": [], written: written}
    monkeypatch.setenv("TEALEAVES__ME__NAMES", f"[{written}]")  # and in .env
    assert cfg.Config.load().get("me.names") == [written]


def test_numbers_stay_numbers(config_yaml):
    config_yaml("llm:\n  temperature: 0.5\n  timeout_seconds: 1_200\nfilters:\n  exclude:\n    chats: [-1001234567890]\n")
    c = cfg.Config.load()
    assert (c["llm.temperature"], c["llm.timeout_seconds"], c["filters.exclude.chats"]) == (0.5, 1200, [-1001234567890])


@pytest.mark.parametrize("value", ["!!binary Um9iaW4=", "[!!binary Um9iaW4=]", "!!set {Robin}", ".nan", ".inf", r'"Robin\0"',
                                   r'"Robin\ud800"'])
def test_a_value_that_cant_be_kept_stops_the_start_and_is_named(conn, config_yaml, value):
    config_yaml(f"analysis:\n  session_gap_hours: 4\n  values_dictionary: {value}\n")
    with pytest.raises(cfg.SettingError) as e, _app():
        pass
    assert str(e.value) == ("analysis.values_dictionary in config.yaml has a value that can't be kept. A value is text, a "
                            "number other than .inf and .nan, true, false, a list or a map.")
    assert e.value.__suppress_context__  # the log doesn't add the value itself
    config_yaml("analysis:\n  session_gap_hours: 4\n")  # and nothing stays locked for the next start
    with _app():
        assert _kept(conn, "analysis.session_gap_hours") == 4


@pytest.mark.parametrize("text", ["timezone:Europe/Berlin\n", "- timezone\n", "2020-01-01\n"])
def test_a_file_without_settings_is_named_at_the_start(conn, config_yaml, text):
    config_yaml(text)
    with pytest.raises(cfg.SettingError, match="config.yaml has no settings that can be read. Each is a name, a colon"), _app():
        pass


def test_a_line_that_isnt_yaml_is_named_with_the_file(conn, config_yaml):
    config_yaml("timezone: UTC\nme:\n\tdisplay_name: Robin\n")
    with pytest.raises(yaml.YAMLError, match=r'config\.yaml", line 3') as e, _app():
        pass
    assert "Robin" not in str(e.value)


def test_a_file_that_isnt_utf_8_is_named(conn, config_yaml, tmp_path):
    (tmp_path / "config.yaml").write_bytes("me:\n  display_name: Zoë\n".encode("latin-1"))
    with pytest.raises(yaml.YAMLError, match=r'in ".*config\.yaml"'), _app():
        pass
    (tmp_path / "config.yaml").write_bytes("me:\n  display_name: Zoë\n".encode())
    assert cfg.Config.load().get("me.display_name") == "Zoë"


@pytest.mark.parametrize("text", ["", "# nothing set yet\n", "null\n"])
def test_an_empty_file_sets_nothing(conn, config_yaml, text):
    config_yaml(text)
    with _app():
        assert cfg.own_yaml() == {} and not cfg.in_yaml("timezone")
