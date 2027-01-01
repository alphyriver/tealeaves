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
from tealeaves.api.settings_page import SECTIONS

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ENABLED, ASKS, PULL = "analysis.outside.enabled", "analysis.outside.require_preview", "import.platforms.telegram.api_pull"
SWITCHES = [k for k, (choices, _) in cfg.CAREFUL.items() if choices is cfg.SWITCH]
BUDGET = "analysis.outside.monthly_token_budget"
WORDS = [k for k in cfg.CAREFUL if k not in (*SWITCHES, BUDGET)]
ROUTED = "analysis:\n  routes: {topics: outside}\n"


@pytest.fixture(autouse=True)
def config_yaml(tmp_path, monkeypatch):
    """Writes the config.yaml of this install, which has no TEALEAVES__ variable."""
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX)]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(cfg, "_warned_env", set())
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return (tmp_path / "config.yaml").write_text


def _said_of(name, sign, written):
    """How a notice names a line: without the value where it may be a secret or hold names."""
    hidden = name.startswith(("mcp.", "TEALEAVES__MCP__")) or written.startswith(("[", "{"))
    return name if hidden else f"{name}{sign}{written}"


def _lines(key, written):
    *above, last = key.split(".")
    return "".join(f"{'  ' * n}{name}:\n" for n, name in enumerate(above)) + f"{'  ' * len(above)}{last}: {written}\n"


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get(path).text


def _pages(paths=("/status", "/apps", "/requests", "/settings", *(f"/settings/{s.id}" for s in SECTIONS))):
    return " ".join(map(_page, paths))


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


# ------------------------------------------------------------------------------------------- what can be read

@pytest.mark.parametrize("key, written, value", [
    *((key, str(on).lower(), on) for key in SWITCHES for on in cfg.SWITCH),
    *((key, word, word) for key in WORDS for word in cfg.CAREFUL[key][0]), (PULL, "yes", True), (ENABLED, "off", False),
    (BUDGET, "0", 0), (BUDGET, "1", 1), (BUDGET, "3000000000", 3 * 10 ** 9), (BUDGET, "'1000'", 1000)])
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
    *((key, written) for key in WORDS for written in ("allways", "Never", "false", "0", "[never]")),
    *((BUDGET, written) for written in ("false", "true", "0.5", "-1", "none", "'0'", "[5]"))])
def test_any_other_value_counts_as_the_careful_choice(config_yaml, monkeypatch, caplog, key, written):
    careful = cfg.CAREFUL[key][1]
    config_yaml(_lines(key, written))
    with caplog.at_level(logging.WARNING):
        c = cfg.Config.load()
        cfg.Config.load()
    (said,) = c.careful
    assert c[key] == careful and type(c[key]) is type(careful) and c.unread == []
    assert said.startswith(f"{_said_of(key, ': ', written)} in config.yaml can't be read, so {key} counts as {cfg._as_yaml(careful)}.")
    assert caplog.messages.count(said) == 1
    choices = cfg.CAREFUL[key][0]
    config_yaml(_lines(key, str(3000000 if key == BUDGET else next(v for v in choices if v != careful)).lower()))  # which the variable wins over
    monkeypatch.setenv(cfg.env_name(key), written)
    c = cfg.Config.load()
    assert c[key] == careful and c.careful[0].startswith(f"{_said_of(cfg.env_name(key), '=', written)} in the environment can't be read")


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
    assert c[BUDGET] == 2_000_000 and len(c.careful) == 3
    assert all(said.startswith("analysis.outside: false in config.yaml can't be read") for said in c.careful)


def test_only_true_itself_switches_sending_on():
    for on in ("true", "false", 1):
        assert not cfg.outside_enabled(cfg.Config({"analysis": {"outside": {"enabled": on}, "routes": {"topics": "outside"}}}))


@pytest.mark.parametrize("key", cfg.CAREFUL)
@pytest.mark.parametrize("empty", ["", "null"])
def test_an_empty_variable_leaves_what_is_set_elsewhere(config_yaml, monkeypatch, key, empty):
    if empty == "null" and isinstance(cfg.get_path(cfg.DEFAULTS, key), str):
        pytest.skip("a key whose default is text takes the word as it is")
    choices, careful = cfg.CAREFUL[key]
    monkeypatch.setenv(cfg.env_name(key), empty)
    for value in (5, 0) if key == BUDGET else choices:
        config_yaml(_lines(key, str(value).lower()))
        c = cfg.Config.load()
        assert c[key] == value and c.careful == [] and key not in c.env


def test_an_empty_variable_from_compose_leaves_the_one_in_env():
    environ = {cfg.env_name(ENABLED): "false", cfg.env_name("storage.photos"): "/photos",
               cfg.COMPOSE_SETTINGS: f"{cfg.env_name(ENABLED)}=\n{cfg.env_name('storage.photos')}=\n"}
    cfg.take_compose_settings(environ)
    assert environ[cfg.env_name(ENABLED)] == "false" and environ[cfg.env_name("storage.photos")] == ""


@pytest.mark.parametrize("key", cfg.CAREFUL)
@pytest.mark.parametrize("written", ["  ", "''", '""', "' '", " '' "])
def test_a_variable_with_only_quotes_or_spaces_counts_as_the_careful_choice(config_yaml, monkeypatch, key, written):
    choices, careful = cfg.CAREFUL[key]
    config_yaml(_lines(key, str(3000000 if key == BUDGET else next(v for v in choices if v != careful)).lower()))
    monkeypatch.setenv(cfg.env_name(key), written)
    c = cfg.Config.load()
    (said,) = c.careful
    assert c[key] == careful and said.startswith(f"{_said_of(cfg.env_name(key), '=', written)} in the environment can't be read")


def test_a_variable_from_compose_with_only_spaces_is_kept_as_it_is():
    environ = {cfg.env_name(ASKS): "never", cfg.COMPOSE_SETTINGS: f"{cfg.env_name(ASKS)}=  \n\n{cfg.env_name(ENABLED)}=\n\n"}
    cfg.take_compose_settings(environ)
    assert environ[cfg.env_name(ASKS)] == "  " and cfg.env_name(ENABLED) not in environ


@pytest.mark.parametrize("group", ["analysis.outside", "analysis.claude", "analysis"])
@pytest.mark.parametrize("written", ["false", "never", "1000", "''", "!!bool a"])
def test_a_variable_named_after_a_group(config_yaml, monkeypatch, group, written):
    config_yaml(ROUTED + "  outside: {enabled: true, require_preview: never}\n")
    monkeypatch.setenv(name := cfg.env_name(group), written)
    c = cfg.Config.load()
    assert (c[ENABLED], c[ASKS], c[BUDGET]) == (False, "always", 2_000_000) and not cfg.from_env().unknown
    assert c.careful[0] == (f"{name} in the environment can't be read, so {ENABLED} counts as false. {cfg.env_name(ENABLED)} takes "
                            "true or false, without quotes.")
    monkeypatch.setenv(cfg.env_name(ENABLED), "true")  # one set by its own name wins
    c = cfg.Config.load()
    assert cfg.outside_enabled(c) and c[ASKS] == "always"


SECRET = "invented-secret-token-123"


@needs_db
@pytest.mark.parametrize("names", [("mcp", "anonymiser", "analysis", "import"), ("mcp.server_token", "anonymiser.name_model", "analysis.claude"),
                                   ("mcp.enabled",)], ids=["groups", "under a group", "a switch"])  # those that can be wrong at once: a page takes a while
@pytest.mark.parametrize("written", [SECRET, f"'{SECRET}'", f"{{a: {SECRET}}}", f"[{SECRET}]", f"[{SECRET}", "8123456789"])
def test_a_notice_names_the_line_alone(conn, config_yaml, monkeypatch, caplog, names, written):
    value = SECRET if SECRET in written else written

    def named(said: list[str]) -> None:
        """careful names each line and no other, and so do the pages."""
        lines, page = cfg.Config.load(conn).careful, _pages()
        assert {line.partition(" can't be read")[0] for line in lines} == set(said)
        assert "careful-settings" in page and all(line in _text(page) for line in said) and value not in page + " ".join(lines)
    with caplog.at_level(logging.DEBUG):
        for name in names:
            monkeypatch.setenv(cfg.env_name(name), written)
        named([f"{cfg.env_name(name)} in the environment" for name in names])
        for name in names:
            monkeypatch.delenv(cfg.env_name(name))
        in_file = [n for n in names if written != f"[{SECRET}" and (n.startswith("mcp.") or not written.startswith("{"))]
        if in_file:  # no YAML can't be there, nor a map where one goes
            config_yaml(lines := "".join(_lines(name, written) for name in in_file))
            named([f"{name} in config.yaml" for name in in_file])
            config_yaml(lines * 2)
            assert value not in " ".join(cfg.Config.load(conn).careful) + _pages()
    assert value not in caplog.text


@needs_db
def test_what_config_yaml_says_beside_a_saved_value(conn, config_yaml):
    for key, value in ((ASKS, "per_job_type"), (BUDGET, 5000), ("anonymiser.dates", "exact"), ("analysis.own_model_reads", "names")):
        cfg.set_ui_setting(conn, key, value)
    conn.commit()
    sharing = "analysis: {outside: {require_preview: %s, monthly_token_budget: %s}, own_model_reads: %s}\nanonymiser: {dates: %s}\n"
    config_yaml(sharing % ("always", 2_000_000, "stand_ins", "relative"))
    careful = _page("/settings/sharing")
    assert "2,000,000 tokens" in careful
    config_yaml(sharing % ((f"[{SECRET}]",) * 4))
    assert _page("/settings/sharing") == careful


@pytest.mark.parametrize("name, points_to", [
    ("analysis.claude", ENABLED), ("analysis.claude.enabled", ENABLED), ("analysis.claude.require_preview", ASKS)])
def test_the_notice_of_a_retired_variable_points_to_one_that_works(monkeypatch, name, points_to):
    monkeypatch.setenv(cfg.env_name(name), "true")
    assert cfg.from_env().retired == [f"{cfg.env_name(name)} (now {cfg.env_name(points_to)})"]


@pytest.mark.parametrize("written, points_to", [("false", ENABLED), ("{enabled: false}", "analysis.outside")])
def test_the_notice_of_a_retired_name_in_the_file_points_to_one_that_works(config_yaml, monkeypatch, caplog, written, points_to):
    monkeypatch.setattr(cfg, "_warned_old_names", False)
    config_yaml(f"analysis: {{claude: {written}}}\n")
    cfg.Config.load()
    assert f"analysis.claude (now {points_to})." in caplog.text


@pytest.mark.parametrize("written", ["!!map a", "!!map [a]", "!!bool a", "!!int ''", "!!null 1"])
@pytest.mark.parametrize("name", ["mcp", "analysis", "anonymiser", "import", ENABLED, "analysis.claude.monthly_token_budget",
                                  "analysis.session_gap_hours"])
def test_a_variable_with_a_tag_that_doesnt_fit(config_yaml, monkeypatch, name, written):
    config_yaml(ROUTED + "  outside: {enabled: true}\n")
    monkeypatch.setenv(cfg.env_name(BUDGET), "")
    monkeypatch.setenv(cfg.env_name(name), written)
    c = cfg.Config.load()
    assert c[BUDGET] == 2_000_000
    if name in ("analysis", ENABLED) and written != "!!null 1":
        assert not cfg.outside_enabled(c) and c.careful


def test_an_empty_variable_named_after_a_group_changes_nothing(config_yaml, monkeypatch):
    config_yaml(ROUTED)
    monkeypatch.setenv(name := cfg.env_name("analysis.outside"), "")
    c = cfg.Config.load()
    assert cfg.outside_enabled(c) and c.careful == [] and cfg.from_env().unknown == [name]


def test_an_empty_variable_beside_its_older_name(monkeypatch):
    monkeypatch.setenv(cfg.env_name(ENABLED), "")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLAUDE__ENABLED", "false")
    assert cfg.Config.load()[ENABLED] is False


def test_a_lower_limit_stays_beside_a_variable_that_cant_be_read(config_yaml, monkeypatch):
    config_yaml(_lines(BUDGET, 1000))
    monkeypatch.setenv(cfg.env_name(BUDGET), "many")
    c = cfg.Config.load()
    assert c[BUDGET] == 1000 and "counts as 1000. It takes a whole number, and 0 is no limit." in c.careful[0]


@pytest.mark.parametrize("written, limit", [
    ("500000.0", 500_000), ("'500_000'", 500_000), ("' 500000 '", 500_000), ("'+500000'", 500_000), ("'0500'", 500),
    ("1000.7", 1000), ("3000000.0", 2_000_000), ("'3_000_000'", 2_000_000), ("true", 2_000_000), ("5e5", 2_000_000),
    ("abc", 2_000_000), (".inf", 2_000_000), ("-.inf", 2_000_000), (".nan", 2_000_000), ("2020-01-01", 2_000_000),
    pytest.param(f"'{'9' * 5000}'", 2_000_000, id="long"),
    pytest.param(f"0x{'f' * 5000}", 2_000_000, id="long hex")])
def test_a_lower_limit_stays_in_whichever_way_it_is_written(config_yaml, monkeypatch, written, limit):
    config_yaml(_lines(BUDGET, written))
    c = cfg.Config.load()
    (said,) = c.careful
    assert c[BUDGET] == limit and type(c[BUDGET]) is int and f"counts as {limit}. It takes a whole number" in said
    config_yaml(_lines(BUDGET, 3000000))
    monkeypatch.setenv(cfg.env_name(BUDGET), written)
    c = cfg.Config.load()
    assert c[BUDGET] == limit and len(c.careful) == 1


OLD_BUDGET = "analysis.claude.monthly_token_budget"


@pytest.mark.parametrize("environ", [
    {"analysis.outside": "true", ENABLED: "true", OLD_BUDGET: "1000"}, {"analysis.claude": "true", ENABLED: "true", OLD_BUDGET: "1000"},
    {BUDGET: "''", OLD_BUDGET: "1000"}, {BUDGET: "abc", OLD_BUDGET: "'1_000'"},
    {"analysis.outside": "{monthly_token_budget: 1000}"}, {"analysis": "{claude: {monthly_token_budget: 1000}}"}])
def test_the_lowest_limit_in_any_variable_stays(monkeypatch, environ):
    for name, value in environ.items():
        monkeypatch.setenv(cfg.env_name(name), value)
    c = cfg.Config.load()
    assert c[BUDGET] == 1000 and f"so {BUDGET} counts as 1000." in " ".join(c.careful)


@pytest.mark.parametrize("text", [
    "  outside: {monthly_token_budget: abc}\n  claude: {monthly_token_budget: 1000}\n",
    "  outside: false\n  claude: {monthly_token_budget: 1000.0}\n",
    "  outside: {monthly_token_budget: 1000, monthly_token_budget: 0}\n",
    "  claude: {monthly_token_budget: '1_000'}\n  claude: {monthly_token_budget: 5000}\n",
    "  outside: {monthly_token_budget: 5000}\n  outside: {monthly_token_budget: 1000}\n"])
def test_the_lowest_limit_in_the_file_stays(config_yaml, monkeypatch, text):
    config_yaml("analysis:\n" + text)
    c = cfg.Config.load()
    assert c[BUDGET] == 1000 and f"so {BUDGET} counts as 1000." in " ".join(c.careful)
    monkeypatch.setenv(cfg.env_name(BUDGET), "abc")
    assert cfg.Config.load()[BUDGET] == 1000
    monkeypatch.setenv(cfg.env_name(BUDGET), "3000000")  # one that can be read wins, as before
    assert cfg.Config.load()[BUDGET] == 3_000_000


@needs_db
@pytest.mark.parametrize("name", [BUDGET, OLD_BUDGET])
def test_a_saved_lower_limit_stays(conn, monkeypatch, name):
    conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, '1000', 'ui')", (name,))
    monkeypatch.setenv(cfg.env_name(BUDGET), "abc")
    assert cfg.Config.load(conn)[BUDGET] == 1000


@pytest.mark.parametrize("compose, limit", [("  ", 1000), ("abc", 1000), ("", 1000), ("5000", 5000), ("0", 0)])
def test_a_limit_from_compose_over_one_in_env(monkeypatch, compose, limit):
    monkeypatch.setenv(name := cfg.env_name(BUDGET), "1000")
    monkeypatch.setenv(cfg.LIMIT_IN_ENV, "")  # so that it is taken back after the test
    monkeypatch.setenv(cfg.COMPOSE_SETTINGS, f"{name}={compose}\n")
    for _ in range(2):  # a command started by another reads it again
        cfg.take_compose_settings()
        c = cfg.Config.load()
        assert c[BUDGET] == limit and len(c.careful) == (compose in ("  ", "abc"))


@pytest.mark.parametrize("key", cfg.CAREFUL)
def test_one_that_is_there_twice_counts_as_the_careful_choice(config_yaml, monkeypatch, key):
    choices, careful = cfg.CAREFUL[key]
    other = "0" if key == BUDGET else str(next(v for v in choices if v != careful)).lower()
    first, *_, last = (once := _lines(key, other)).splitlines(keepends=True)
    top = key.split(".")[0]
    for text, name in ((_lines(key, str(careful).lower()) + last, key), (once + once, top), (once + first, top)):
        config_yaml(text)
        c = cfg.Config.load()
        assert c[key] == careful and c.careful == [
            f"{name} is in config.yaml more than once, so {key} counts as {cfg._as_yaml(careful)}. Put what belongs under one "
            "name together, and take the others out."]
    monkeypatch.setenv(cfg.env_name(key), other)
    c = cfg.Config.load()
    assert str(c[key]).lower() == other and c.careful == []  # a variable wins over the file


def test_a_key_there_twice_is_named_in_the_log_once(config_yaml, caplog):
    config_yaml("analysis: {claude: {enabled: true, enabled: true}}\n")
    with caplog.at_level(logging.WARNING):
        said = cfg.Config.load().careful + cfg.Config.load().careful
    assert [line for line in caplog.messages if "more than once" in line] == said[:1]
    assert said[0].startswith(f"analysis.claude.enabled is in config.yaml more than once, so {ENABLED} counts as false.")


def test_a_map_there_twice_leaves_the_keys_that_are_not_in_it(config_yaml):
    config_yaml(ROUTED + "analysis:\n  routes: {topics: outside}\n")
    c = cfg.Config.load()
    assert c.careful == [] and cfg.outside_enabled(c)


@pytest.mark.parametrize("twice", ["  outside: false\n  outside: {require_preview: never}\n",
                                   "  claude: {enabled: false}\n  claude: {enabled: true}\n",
                                   "  claude: false\n  claude: {enabled: true}\n"])
def test_other_ways_to_have_it_twice(config_yaml, twice):
    config_yaml(ROUTED + twice)
    c = cfg.Config.load()
    assert not cfg.outside_enabled(c)
    assert c.careful[0].startswith(f"analysis.{twice.split(':')[0].strip()} is in config.yaml more than once, so {ENABLED} counts as")


@pytest.mark.parametrize("written, name", [
    ("  claude: false\n", "analysis.claude"), ("  claude: false\n  outside:\n", "analysis.claude"),
    ("  claude: false\n  outside: {require_preview: never}\n", "analysis.claude"),
    ("  outside: false\n  claude: {enabled: true}\n", "analysis.outside")])
def test_an_older_name_beside_the_new_one(config_yaml, written, name):
    config_yaml(ROUTED + written)
    c = cfg.Config.load()
    assert not cfg.outside_enabled(c)
    assert c.careful[0].startswith(f"{name}: false in config.yaml can't be read, so {ENABLED} counts as false.")


@pytest.mark.parametrize("written", ["  claude: false\n  outside: {enabled: true}\n", "  claude: {enabled: true}\n  outside:\n",
                                     "  claude:\n"])
def test_what_the_new_name_says_holds(config_yaml, written):
    config_yaml(ROUTED + written)
    c = cfg.Config.load()
    assert cfg.outside_enabled(c) and c.careful == []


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
