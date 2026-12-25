"""The settings page: seven sections in plain words, saved one section at a time, against a real Postgres.

Needs DATABASE_URL (see conftest.py); skipped without it, except the helpers at the top.
"""
import os
import re
from pathlib import Path

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _ui(conn):
    return dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())


def test_a_daily_cron_reads_as_a_time():
    from tealeaves.api.settings_page import daily_time
    assert daily_time("0 3 * * *") == "03:00" and daily_time("30 23 * * *") == "23:30"
    assert daily_time("0 3 * * 1") is None and daily_time("*/5 * * * *") is None and daily_time(None) is None


def test_sending_to_outside_gates_every_route():
    from tealeaves import config as cfg
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {}))
    assert not cfg.outside_enabled(c) and cfg.route(c, "topics") == "local"
    # A config.yaml from before the switch: a route set to outside still sends.
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"routes": {"topics": "outside"}}}))
    assert cfg.outside_enabled(c) and cfg.route(c, "topics") == "outside" and cfg.route(c, "open_loops") == "local"
    # Switched off on the page: the route is kept but nothing goes to Claude.
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"routes": {"topics": "outside"},
                                                               "outside": {"enabled": False}}}))
    assert not cfg.outside_enabled(c) and cfg.route(c, "topics") == "local"


def test_numbers_take_their_unit_and_commas():
    from tealeaves.api.settings_page import FIELDS, Invalid, parse
    f = FIELDS["analysis.label_min_words"]
    assert parse(f, "2,000 words", 2000) == 2000 and parse(f, " 150 ", 2000) == 150
    for bad in ["", "many", "-3", "1.5"]:
        with pytest.raises(Invalid, match="Fewest words for a rating: enter a whole number"):
            parse(f, bad, 2000)


@needs_db
def test_seven_sections_and_the_first_opens_on_a_computer(conn):
    client = _client()
    page = client.get("/settings").text
    nav = page.split('aria-label="Settings sections"')[1].split("</nav>")[0]
    assert re.findall(r'<span class="name">([^<]+)</span>', nav) == [
        "You", "Sign-in", "Importing", "Schedule", "Analysis", "Privacy and sharing", "Server and models"]
    assert "Nothing sent to an outside model" in nav and "Pulls at 03:00" in nav and "single sign-on off; built-in admin on" in nav  # the lines shown on a phone
    assert 'class="settings wide index"' in page and "Your names" in page
    page = _text(client.get("/settings/privacy").text)
    for words in ["Sending to an outside model", "Default: no, everything stays on this server", "Asking before a send",
                  "Changed less often", "Where each job runs", "Checks before sending", "All settings"]:
        assert words in page
    assert client.get("/settings/nope", follow_redirects=False).headers["location"] == "/settings"


@needs_db
def test_saving_a_section_touches_only_its_settings(conn):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "anonymiser.presidio", True)
    conn.commit()
    client = _client()
    res = client.post("/settings/importing", data={
        "filters.group_size_limit": "100 members", "filters.include_channels": "on",
        "filters.history_from": "2021-01-01", "import.edit_recheck_days": "0"}, follow_redirects=False)
    assert "Saved." in _text(client.get(res.headers["location"]).text)
    ui = _ui(conn)
    assert ui["filters.group_size_limit"] == 100 and ui["filters.include_channels"] is True
    assert ui["filters.history_from"] == "2021-01-01" and ui["import.edit_recheck_days"] == 0
    assert "filters.include_bots" not in ui  # unticked and already off: nothing to store
    assert ui["anonymiser.presidio"] is True  # another section's checkbox is left alone
    assert "edits not rechecked" in client.get("/settings").text

    res = client.post("/settings/importing", data={"filters.group_size_limit": "lots",
                                                   "filters.include_bots": "on"}, follow_redirects=False)
    assert "Largest+group+to+analyse%3A+enter+a+whole+number" in res.headers["location"]
    assert "filters.include_bots" not in _ui(conn)  # nothing stored when any value is wrong


@needs_db
def test_sending_to_outside_no_keeps_routes_but_sends_nothing(conn):
    from tealeaves import config as cfg
    client = _client()
    page = client.get("/settings/privacy").text
    assert re.search(r'<select [^>]*name="analysis.routes.topics"[^>]*disabled', page)
    client.post("/settings/privacy", data={"analysis.outside.enabled": "True",
                                           "analysis.outside.require_preview": "per_job_type"})
    page = client.get("/settings/privacy").text
    assert not re.search(r'<select [^>]*name="analysis.routes.topics"[^>]*disabled', page)
    client.post("/settings/privacy", data={"analysis.outside.enabled": "True", "analysis.routes.topics": "outside",
                                           "analysis.outside.require_preview": "per_job_type"})
    assert cfg.route(cfg.Config.load(conn), "topics") == "outside"
    assert "Outside model for topics" in client.get("/settings").text
    client.post("/settings/privacy", data={"analysis.outside.enabled": "False",
                                           "analysis.outside.require_preview": "per_job_type"})
    c = cfg.Config.load(conn)
    assert c.get("analysis.routes.topics") == "outside" and cfg.route(c, "topics") == "local"


@needs_db
def test_never_is_only_kept_from_config_yaml(conn):
    from tealeaves import config as cfg
    client = _client()
    page = client.get("/settings/privacy").text
    assert 'value="never"' not in page
    res = client.post("/settings/privacy", data={"analysis.outside.enabled": "False",
                                                 "analysis.outside.require_preview": "never"}, follow_redirects=False)
    assert "pick+one+of+the+choices" in res.headers["location"]
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "never")
    conn.commit()
    page = client.get("/settings/privacy").text
    assert re.search(r'<option value="never" selected>Send without asking \(set in config.yaml\)</option>', page)


@needs_db
def test_changed_here_says_what_config_yaml_says_and_can_go_back(conn):
    client = _client()
    client.post("/settings/importing", data={"filters.group_size_limit": "120"})
    page = _text(client.get("/settings/importing").text)
    assert "Changed here. config.yaml says 50 members. Use the config.yaml value" in page
    res = client.post("/settings/importing/reset/filters.group_size_limit", follow_redirects=False)
    assert "uses+the+config.yaml+value+again" in res.headers["location"]
    assert "filters.group_size_limit" not in _ui(conn)
    assert "Changed here" not in client.get("/settings/importing").text
    assert client.post("/settings/importing/reset/anonymiser.presidio",
                       follow_redirects=False).headers["location"] == "/settings"


@needs_db
def test_the_daily_pull_is_a_time(conn):
    from tealeaves import config as cfg
    client = _client()
    client.post("/settings/schedule", data={"import.schedule": "04:30"})
    assert _ui(conn)["import.schedule"] == "30 4 * * *"
    assert 'value="04:30"' in client.get("/settings/schedule").text
    res = client.post("/settings/schedule", data={"import.schedule": "25:00"}, follow_redirects=False)
    assert "enter+a+time" in res.headers["location"]
    cfg.set_ui_setting(conn, "import.schedule", "0 3 * * 1")
    conn.commit()
    assert "on the schedule 0 3 * * 1" in _text(client.get("/settings/schedule").text)
    client.post("/settings/schedule", data={"import.schedule": ""})
    assert _ui(conn)["import.schedule"] == "0 3 * * 1"  # left alone when no time is picked


@needs_db
def test_server_settings_are_listed_with_their_keys(conn):
    page = _text(_client().get("/settings/server").text)
    assert "Set on the server" in page and "Time zone for every figure UTC timezone" in page
    assert "Model timeout" in page and "llm.timeout_seconds" in page
    assert ("How the model answers temperature 0.2, ratings 0; JSON schema off, prompt cache off, thinking as the "
            "model does llm.temperature") in page


@needs_db
def test_server_settings_keep_names_and_keys_whole(conn):
    # #86: names broke mid-word ("embeddin g") and a key list split inside a key, leaving a comma on its own line.
    html = _client().get("/settings/server").text
    assert ('<td><span class="cfgkey"><code>mcp.enabled</code>,</span> <span class="cfgkey"><code>mcp.rate_limit_per_minute'
            '</code>,</span> <span class="cfgkey"><code>mcp.public_url</code>,</span> '
            '<span class="cfgkey"><code>mcp.internal_url</code></span></td>') in html
    assert "<code>analysis.models.outside, " not in html
    css = (Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "static" / "tealeaves.css").read_text()
    assert ".server-table tbody th { font: 1rem var(--serif); width: 10rem; overflow-wrap: normal; }" in css
    assert ".server-table .cfgkey { white-space: nowrap; }" in css
    assert ".server-table td:last-child { width: 14.5rem; }" in css


def test_model_answer_settings_in_words():
    from tealeaves import config as cfg
    from tealeaves.api.settings_page import _sampling
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"json_schema": True, "cache_prompt": True,
                                                          "thinking": "off", "temperature": 0}}))
    assert _sampling(c) == "temperature 0, ratings 0; JSON schema on, prompt cache on, thinking off"


@needs_db
def test_every_value_in_a_row_of_several_has_a_visible_label(conn):
    """A row with several values names each one beside its control (#220): no bare "On", no bare number."""
    from tealeaves.api.settings_page import SECTIONS
    client = _client()
    for sec in SECTIONS:
        multi = [r for r in sec.rows if len(r.fields) > 1]
        if not multi:
            continue
        html = client.get(f"/settings/{sec.id}").text
        for r in multi:
            for f in r.fields:
                fid = "f-" + f.key.replace(".", "-")
                if f.kind in ("bool", "radio"):
                    assert f.label in html, (sec.id, f.key)
                    continue
                assert re.search(rf'<label for="{fid}">{re.escape(f.label)}</label>', html), (sec.id, f.key)
                assert re.search(rf'<(select|input)[^>]*id="{fid}"', html), (sec.id, f.key)
    # The reviewing model's kinds were five bare selects before: each now has its own name beside it.
    html = client.get("/settings/privacy").text
    for name in ("Conversation labels", "Short conversations", "Model comparison pairs", "Trait ratings",
                 "Politeness ratings"):
        assert re.search(rf'<label for="f-analysis-routes-check_[a-z]+">{name}</label>', html), name
