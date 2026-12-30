"""The settings of config.CAREFUL take only their own choices: any other value counts as the careful one, and the log and the
Status page name the line to correct. Imports go on meanwhile. The tests with a page or a request need DATABASE_URL (see
conftest.py); skipped without it.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re

import pytest

from tealeaves import config as cfg

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ENABLED, ASKS, PULL = "analysis.outside.enabled", "analysis.outside.require_preview", "import.platforms.telegram.api_pull"
SWITCHES = [k for k, (choices, _) in cfg.CAREFUL.items() if choices is cfg.SWITCH]
WORDS = [k for k in cfg.CAREFUL if k not in SWITCHES]


@pytest.fixture(autouse=True)
def config_yaml(tmp_path, monkeypatch):
    """Writes the config.yaml of this install, which has no TEALEAVES__ variable."""
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX)]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(cfg, "_warned_env", set())
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return (tmp_path / "config.yaml").write_text


def _lines(key, written):
    *above, last = key.split(".")
    return "".join(f"{'  ' * n}{name}:\n" for n, name in enumerate(above)) + f"{'  ' * len(above)}{last}: {written}\n"


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get(path).text


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


# ------------------------------------------------------------------------------------------- what can be read

@pytest.mark.parametrize("key, written, value", [
    *((key, str(on).lower(), on) for key in SWITCHES for on in cfg.SWITCH),
    *((key, word, word) for key in WORDS for word in cfg.CAREFUL[key][0]), (PULL, "yes", True), (ENABLED, "off", False)])
def test_a_choice_is_used_as_it_is(config_yaml, monkeypatch, key, written, value):
    config_yaml(_lines(key, written))
    c = cfg.Config.load()
    assert c[key] == value and c.careful == []
    config_yaml("")
    monkeypatch.setenv(cfg.env_name(key), written)
    c = cfg.Config.load()
    assert c[key] == value and c.careful == [] and not cfg.from_env().problems


@pytest.mark.parametrize("key", cfg.CAREFUL)
@pytest.mark.parametrize("empty", ["", "null", "''"])
def test_an_empty_one_is_unset(config_yaml, monkeypatch, key, empty):
    config_yaml(_lines(key, empty))
    c = cfg.Config.load()
    assert c.careful == [] and c[key] in (None, "", cfg.get_path(cfg.DEFAULTS, key))
    if cfg.get_path(cfg.DEFAULTS, key) == cfg.CAREFUL[key][1]:
        assert c[key] == cfg.CAREFUL[key][1]


def test_unset_keeps_the_defaults(config_yaml):
    c = cfg.Config.load()
    assert c.careful == [] and c[ASKS] == "per_job_type" and c[PULL] is False and not cfg.outside_enabled(c)
    config_yaml("analysis:\n  routes: {topics: outside}\n  outside:\n")
    c = cfg.Config.load()
    assert c.careful == [] and cfg.outside_enabled(c)


# ------------------------------------------------------------------------------------------- what can't

@pytest.mark.parametrize("key, written", [
    *((key, written) for key in SWITCHES for written in ("'true'", "'false'", "1", "0", "flase", "[true]", "{a: b}")),
    *((key, written) for key in WORDS for written in ("allways", "Never", "false", "0", "[never]"))])
def test_any_other_value_counts_as_the_careful_choice(config_yaml, monkeypatch, caplog, key, written):
    careful = cfg.CAREFUL[key][1]
    config_yaml(_lines(key, written))
    with caplog.at_level(logging.WARNING):
        c = cfg.Config.load()
        cfg.Config.load()
    (said,) = c.careful
    assert c[key] == careful and type(c[key]) is type(careful) and c.unread == []
    assert said.startswith(f"{key}: ") and f" in config.yaml can't be read, so {key} counts as {cfg._as_yaml(careful)}." in said
    assert caplog.messages.count(said) == 1
    choices = cfg.CAREFUL[key][0]
    config_yaml(_lines(key, str(next(v for v in choices if v != careful)).lower()))  # which the variable wins over
    monkeypatch.setenv(cfg.env_name(key), written)
    c = cfg.Config.load()
    assert c[key] == careful and c.careful[0].startswith(f"{cfg.env_name(key)}={written} in the environment can't be read")


def test_a_variable_that_is_no_yaml(monkeypatch):
    monkeypatch.setenv(cfg.env_name(PULL), "[true")
    c = cfg.Config.load()
    assert c[PULL] is False and len(c.careful) == 1 and not cfg.from_env().problems


def test_the_line_says_what_the_setting_takes(config_yaml):
    config_yaml("analysis:\n  outside: {enabled: 'true', require_preview: allways}\n")
    assert cfg.Config.load().careful == [
        "analysis.outside.enabled: 'true' in config.yaml can't be read, so analysis.outside.enabled counts as false. It takes true or "
        "false, without quotes.",
        "analysis.outside.require_preview: allways in config.yaml can't be read, so analysis.outside.require_preview counts as "
        "always. It takes always, per_job_type or never."]


def test_a_value_where_the_settings_under_a_name_belong(config_yaml, monkeypatch):
    config_yaml("analysis:\n  routes: {topics: outside}\n  outside: false\n")
    monkeypatch.setenv(cfg.env_name(ASKS), "never")
    c = cfg.Config.load()
    assert not cfg.outside_enabled(c) and c[ASKS] == "never"
    (said,) = c.careful
    assert said.startswith("analysis.outside: false in config.yaml can't be read")


def test_only_true_itself_switches_sending_on():
    for on in ("true", "false", 1):
        assert not cfg.outside_enabled(cfg.Config({"analysis": {"outside": {"enabled": on}, "routes": {"topics": "outside"}}}))


# ------------------------------------------------------------------------------------------- what follows from it

@needs_db
def test_a_saved_value_and_the_pages(conn):
    cfg.set_ui_setting(conn, ENABLED, True)
    cfg.set_ui_setting(conn, "analysis.routes.topics", "outside")
    cfg.set_ui_setting(conn, ASKS, "allways")
    conn.commit()
    c = cfg.Config.load(conn)
    assert c[ASKS] == "always" and cfg.outside_enabled(c)
    status = _text(_page("/status"))
    assert "A setting can't be read, so the careful choice is used." in status
    assert "analysis.outside.require_preview: allways in Settings can't be read" in status
    assert "Nothing is imported" not in status
    always = _page("/requests"), _page("/settings/sharing")
    cfg.set_ui_setting(conn, ASKS, "always")
    conn.commit()
    assert "careful-settings" not in _page("/status")
    for page, path in zip(always, ("/requests", "/settings/sharing")):
        assert _text(page) == _text(_page(path)) and "allways" not in page


@needs_db
@pytest.mark.parametrize("written", ["allways", "Never", "false"])
def test_every_request_waits_for_approval(conn, config_yaml, monkeypatch, written):
    from conftest import checks_that_run
    from test_cov_outbound import MESSAGES, SCHEMA, Model, _clean, _job
    from tealeaves.privacy import gate, outbound
    checks_that_run(monkeypatch)
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    monkeypatch.setattr(outbound, "approved_types", lambda conn: ["topics"])  # which only per_job_type goes by
    model, job = Model(), _job(conn, "topics")

    def send():
        outbound.send_to_outside(conn, cfg.Config.load(conn), model, job, "topics", _clean(), MESSAGES, SCHEMA, [])
    config_yaml(f"analysis:\n  outside: {{enabled: true, require_preview: {written}}}\n")
    with pytest.raises(outbound.HeldForApproval):
        send()
    assert model.calls == [] and outbound.hold_for_mcp(conn, cfg.Config.load(conn), "topics", _clean()) == "held"
    config_yaml("analysis:\n  outside: {enabled: true, require_preview: never}\n")
    send()
    conn.execute("DELETE FROM outbound_pending WHERE job_id IS NULL")
    assert len(model.calls) == 1 and outbound.hold_for_mcp(conn, cfg.Config.load(conn), "topics", _clean()) == "go"


@needs_db
def test_the_nightly_pull_stays_off(conn, config_yaml):
    config_yaml(_lines(PULL, "'false'"))
    off = _text(_page("/import"))
    config_yaml(_lines(PULL, "false"))
    assert off == _text(_page("/import"))
    conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (PULL, json.dumps("true")))
    c = cfg.Config.load(conn)
    assert c[PULL] is False and c.careful[0].startswith(f"{PULL}: 'true' in Settings can't be read")
