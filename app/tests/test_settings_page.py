"""The settings page: five sections in plain words, saved one section at a time, against a real Postgres.

Needs DATABASE_URL (see conftest.py); skipped without it, except the helpers at the top.
"""
import os
import re
from html import unescape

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
def test_six_sections_and_the_first_opens_on_a_computer(conn):
    client = _client()
    page = client.get("/settings").text
    nav = page.split('aria-label="Settings sections"')[1].split("</nav>")[0]
    assert re.findall(r'<span class="name">([^<]+)</span>', nav) == [
        "Account", "Importing", "Schedules", "Analysis", "Sharing", "Models", "Server"]
    assert re.findall(r'<span class="sum">([^<]+)</span>', nav) == [  # what each is set to now
        "No names, Telegram not connected", "Pulled when you ask", "UTC time", "Tracked people", "Outside model off",
        "qwen2.5:14b writes summaries", "Mostly set in .env"]
    assert 'class="settings wide index"' in page and "Your names" in page and "in seven sections" in page
    page = _text(client.get("/settings/sharing").text)
    for words in ["Sending to an outside model", "No, only my own model", "Asking before a send",
                  "Where each job runs", "Privacy checks",
                  "3 more settings appear when this is Yes: asking before a send, where each job runs and the monthly budget."]:
        assert words in page
    assert client.get("/settings/nope", follow_redirects=False).headers["location"] == "/settings"
    for old, new in (("you", "account"), ("schedule", "schedules"), ("privacy", "sharing")):
        res = client.get(f"/settings/{old}", follow_redirects=False)
        assert (res.status_code, res.headers["location"]) == (308, f"/settings/{new}")


@needs_db
def test_account_says_who_is_connected_and_leads_to_sign_in(conn, monkeypatch):
    from tealeaves import telegram_account as tg
    client = _client()
    page = client.get("/settings/account").text
    assert "Not connected." in page and ">Connect Telegram</a>" in page
    assert "account, single sign-on off." in _text(page) or "accounts, single sign-on off." in _text(page)
    assert '<a href="/settings/signin">Manage sign-in</a>' in page
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    client.post("/settings/account", data={"me.names": "Alex, Al", "me.telegram_user_id": ""})
    page = client.get("/settings/account").text
    assert "2 names, Telegram connected" in page and ">Change the connection</a>" in page
    sign_in = client.get("/settings/signin").text  # a page of its own, under Account
    assert re.search(r'href="/settings/account" aria-current="true"', sign_in) and 'href="/settings/account">Account</a>' in sign_in
    assert "data-savebar" not in sign_in and "data-savebar" in page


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
    assert re.search(r'<option value="0" selected>Never', client.get("/settings/importing").text)

    res = client.post("/settings/importing", data={"filters.group_size_limit": "lots",
                                                   "filters.include_bots": "on"}, follow_redirects=False)
    assert "Largest+group+to+analyse%3A+enter+a+whole+number" in res.headers["location"]
    assert "filters.include_bots" not in _ui(conn)  # nothing stored when any value is wrong


@needs_db
def test_sending_to_outside_no_keeps_routes_but_sends_nothing(conn):
    from tealeaves import config as cfg
    client = _client()
    page = client.get("/settings/sharing").text  # shown only with Yes, by the style sheet, and settable in one save
    when_yes = page.split('class="when-yes"')[1].split('id="checks"')[0]
    for name in ("analysis.outside.require_preview", "analysis.routes.topics", "analysis.outside.monthly_token_budget"):
        assert re.search(rf'name="{name}"(?![^>]*disabled)', when_yes), name
    client.post("/settings/sharing", data={"analysis.outside.enabled": "True",
                                           "analysis.outside.require_preview": "per_job_type"})
    assert "Outside model, no job chosen" in client.get("/settings").text
    client.post("/settings/sharing", data={"analysis.outside.enabled": "True", "analysis.routes.topics": "outside",
                                           "analysis.outside.require_preview": "per_job_type"})
    assert cfg.route(cfg.Config.load(conn), "topics") == "outside"
    assert "Outside model, for chosen jobs" in client.get("/settings").text
    client.post("/settings/sharing", data={"analysis.outside.enabled": "False",
                                           "analysis.outside.require_preview": "per_job_type"})
    c = cfg.Config.load(conn)
    assert c.get("analysis.routes.topics") == "outside" and cfg.route(c, "topics") == "local"


@needs_db
def test_the_privacy_checks_show_and_save_while_the_outside_model_is_off(conn):
    """They decide what a connected app gets too, so they never wait for a Yes to the outside model."""
    from tealeaves import config as cfg
    client = _client()
    page = client.get("/settings/sharing").text
    when_yes, rest = page.split('class="when-yes"')[1].split('id="checks"')
    assert when_yes.count("</div>") == when_yes.count("<div")  # closed again: its own <div is before this text, the checks' at its end
    hint = page.split('class="until-yes">')[1].split("</p>")[0]  # it names every setting it stands in for
    assert all(title.lower() in hint for title in re.findall("<h3>([^<]+)</h3>", when_yes))
    assert "anonymiser." not in when_yes and "sent to an outside model or a connected app goes through these" in rest
    for name in ("anonymiser.presidio", "anonymiser.llm_sweep", "anonymiser.llm_sweep_mcp", "anonymiser.dates"):
        assert f'name="{name}"' in rest
    client.post("/settings/sharing", data={"analysis.outside.enabled": "False", "anonymiser.presidio": "on",
                                           "anonymiser.llm_sweep": "on", "anonymiser.dates": "on",
                                           "anonymiser.llm_sweep_mcp": "on"})
    c = cfg.Config.load(conn)
    assert c.get("anonymiser.llm_sweep_mcp") is True and not cfg.outside_enabled(c)
    assert {k for k in _ui(conn) if k.startswith("anonymiser.")} == {"anonymiser.llm_sweep_mcp"}


@needs_db
def test_going_back_for_every_setting_never_switches_the_outside_model_on(conn, tmp_path, monkeypatch):
    from tealeaves import config as cfg
    yaml = tmp_path / "config.yaml"
    yaml.write_text("analysis:\n  outside:\n    enabled: true\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(yaml))
    client = _client()
    cfg.set_ui_setting(conn, "analysis.outside.enabled", False)
    cfg.set_ui_setting(conn, "analysis.outside.monthly_token_budget", 5000)
    conn.commit()
    said = "Sending+to+an+outside+model+stays+No+here%2C+though+config.yaml+says+Yes."
    where = client.post("/settings/sharing/reset", follow_redirects=False).headers["location"]
    assert "1+setting+uses+the+config.yaml+value+again." in where and said in where
    assert _ui(conn) == {"analysis.outside.enabled": False} and not cfg.outside_enabled(cfg.Config.load(conn))
    where = client.post("/settings/sharing/reset", follow_redirects=False).headers["location"]
    assert "Nothing+changed." in where and said in where
    page = client.get("/settings/sharing").text  # its own button still does it
    assert 'formaction="/settings/sharing/reset/analysis.outside.enabled"' in page
    where = client.post("/settings/sharing/reset/analysis.outside.enabled", follow_redirects=False).headers["location"]
    assert "Sending+to+an+outside+model+uses+the+config.yaml+value+again." in where and said not in where
    assert cfg.outside_enabled(cfg.Config.load(conn))


@needs_db
def test_going_back_for_every_setting_can_switch_the_outside_model_off(conn):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    conn.commit()
    where = _client().post("/settings/sharing/reset", follow_redirects=False).headers["location"]
    assert "stays+No" not in where and not cfg.outside_enabled(cfg.Config.load(conn))


@needs_db
def test_never_is_only_kept_from_config_yaml(conn):
    from tealeaves import config as cfg
    client = _client()
    page = client.get("/settings/sharing").text
    assert 'value="never"' not in page
    res = client.post("/settings/sharing", data={"analysis.outside.enabled": "False",
                                                 "analysis.outside.require_preview": "never"}, follow_redirects=False)
    assert "pick+one+of+the+choices" in res.headers["location"]
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "never")
    conn.commit()
    page = client.get("/settings/sharing").text
    assert re.search(r'<option value="never" selected>Send without asking</option>', page)


@needs_db
def test_changed_here_says_the_default_and_can_go_back(conn):
    client = _client()
    client.post("/settings/importing", data={"filters.group_size_limit": "120"})
    page = _text(client.get("/settings/importing").text)
    assert "1 setting in this section differs from its default. Use the default for all" in page
    assert "Largest group to analyse: 120 members here, 50 members by default. Use the default" in page
    assert "Largest group to analyse Changed here" in page and page.count("Changed here") == 1
    res = client.post("/settings/importing/reset/filters.group_size_limit", follow_redirects=False)
    assert "Largest+group+to+analyse+uses+the+default+again." in res.headers["location"]
    assert "filters.group_size_limit" not in _ui(conn)
    assert "Changed here" not in client.get("/settings/importing").text
    assert client.post("/settings/importing/reset/anonymiser.presidio",
                       follow_redirects=False).headers["location"] == "/settings"


@needs_db
def test_a_whole_section_can_go_back_to_the_defaults(conn):
    client = _client()
    client.post("/settings/importing", data={"filters.group_size_limit": "120", "filters.include_bots": "on",
                                             "import.edit_recheck_days": "30"})
    client.post("/settings/account", data={"me.names": "Alex"})
    conn.execute("DELETE FROM jobs")
    conn.commit()
    assert "3 settings in this section differ from their defaults. Use the default for all" in _text(client.get("/settings/importing").text)
    res = client.post("/settings/importing/reset", follow_redirects=False)
    assert "3+settings+use+the+default+again.+The+figures+are+being+rebuilt." in res.headers["location"]
    assert _ui(conn).keys() & {"filters.group_size_limit", "filters.include_bots", "import.edit_recheck_days", "me.names"} == {"me.names"}
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'rollups'").fetchone()[0] == 1
    assert "Nothing+changed." in client.post("/settings/importing/reset", follow_redirects=False).headers["location"]


@needs_db
def test_going_back_asks_first_where_saving_the_same_value_would(conn):
    client = _client()
    client.post("/settings/analysis", data={"analysis.session_gap_hours": "6", "confirmed": "1"})
    conn.execute("DELETE FROM jobs")
    conn.commit()
    for url in ("/settings/analysis/reset", "/settings/analysis/reset/analysis.session_gap_hours"):
        page = client.post(url).text
        assert "Conversation gap: 6 hours to 3 hours" in _text(page) and f'action="{url}"' in page
        assert _ui(conn)["analysis.session_gap_hours"] == 6
    res = client.post(url, data={"confirmed": "1"}, follow_redirects=False)
    assert "grouped+into+conversations+again" in res.headers["location"] and "analysis.session_gap_hours" not in _ui(conn)


@needs_db
@pytest.mark.parametrize("url", ["/settings/account/reset", "/settings/account/reset/me.names"])
def test_going_back_asks_first_where_it_clears_your_names(conn, url):
    """#623: the names replace your own in anything that leaves, so neither button clears them in one click."""
    client = _client()
    client.post("/settings/account", data={"me.names": "Alex, Lex <3"})
    shown = client.post(url)
    page = _text(shown.text)
    assert shown.status_code == 200 and "Remove your names?" in page and "Nothing changes until you confirm." in page
    assert "This removes Alex Lex &lt;3 Your names are used" in page and "can leave as it is written" in page
    assert "goes back too" not in page and "config.yaml" not in page and f'action="{url}"' in shown.text
    assert _ui(conn) == {"me.names": ["Alex", "Lex <3"]}
    for sent in ({"confirmed": "1"}, {"cleared": "Alex"}):  # one that the page didn't show is asked about too
        assert "Remove your names?" in client.post(url, data=sent, follow_redirects=False).text
    assert _ui(conn) == {"me.names": ["Alex", "Lex <3"]}
    res = client.post(url, data={"cleared": ["Alex", "Lex <3"]}, follow_redirects=False)
    assert res.status_code == 303 and "the+default+again." in res.headers["location"] and _ui(conn) == {}


@needs_db
def test_clearing_your_names_says_what_is_known_from_elsewhere_and_what_else_goes_back(conn):
    from tealeaves.privacy import own_names
    own_names.keep(conn, 900001, "alex", ["lex"])
    conn.commit()
    client = _client()
    client.post("/settings/account", data={"me.names": "Alex", "me.telegram_user_id": "123456"})
    page = _text(client.post("/settings/account/reset").text)
    assert "Remove your name? " in page and "Alex , which is still replaced: your Telegram account or an export has it too" in page
    assert "can leave" not in page  # nothing is lost
    assert "This goes back too Telegram user id: 123456 to not set" in page and "Remove the name and use the default for all" in page
    client.post("/settings/account", data={"me.names": "Lex, Al", "me.telegram_user_id": "123456"})
    page = _text(client.post("/settings/account/reset").text)
    assert "Lex , which is still replaced" in page and "Al Your names" in page and "can leave as it is written" in page
    # its own button takes the Telegram id alone, without a question, and the names stay
    client.post("/settings/account/reset/me.telegram_user_id", follow_redirects=False)
    assert _ui(conn) == {"me.names": ["Lex", "Al"]}


@needs_db
def test_going_back_to_the_names_in_config_yaml_asks_about_those_it_lacks(conn, tmp_path, monkeypatch):
    yaml = tmp_path / "config.yaml"
    yaml.write_text("me:\n  names: [Alex, Lex]\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(yaml))
    client = _client()
    client.post("/settings/account", data={"me.names": "alex, Al"})
    page = _text(client.post("/settings/account/reset").text)
    assert "This removes Al Your names" in page and "Your names will be those in config.yaml: Alex, Lex." in page
    client.post("/settings/account", data={"me.names": "Alex"})  # config.yaml has it too, so none is cleared
    assert client.post("/settings/account/reset", follow_redirects=False).status_code == 303 and _ui(conn) == {}


@needs_db
def test_when_the_pull_and_the_summaries_run_changes_no_figure(conn):
    client = _client()
    client.post("/settings/schedules", data={"import.schedule": "04:30", "analysis.llm_hours": "between",
                                             "analysis.llm_hours.from": "01:00", "analysis.llm_hours.to": "07:00"})
    assert _ui(conn) == {"import.schedule": "30 4 * * *", "analysis.llm_hours": "01:00-07:00"}
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


@needs_db
def test_the_daily_pull_is_a_time(conn):
    from tealeaves import config as cfg
    client = _client()
    client.post("/settings/schedules", data={"import.schedule": "04:30"})
    assert _ui(conn)["import.schedule"] == "30 4 * * *"
    assert 'value="04:30"' in client.get("/settings/schedules").text
    res = client.post("/settings/schedules", data={"import.schedule": "25:00"}, follow_redirects=False)
    assert "enter+a+time" in res.headers["location"]
    cfg.set_ui_setting(conn, "import.schedule", "0 3 * * 1")
    conn.commit()
    assert "on the schedule 0 3 * * 1" in _text(client.get("/settings/schedules").text)
    client.post("/settings/schedules", data={"import.schedule": ""})
    assert _ui(conn)["import.schedule"] == "0 3 * * 1"  # left alone when no time is picked


@needs_db
def test_a_row_says_its_default_where_its_value_comes_from_and_what_a_change_does(conn, tmp_path, monkeypatch):
    """#395. Folded, so the page stays short."""
    client = _client()
    (tmp_path / "config.yaml").write_text("filters: {group_size_limit: 80}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("TEALEAVES__IMPORT__EDIT_RECHECK_DAYS", "30")
    client.post("/settings/importing", data={"filters.include_bots": "on", "filters.group_size_limit": "80"})
    page = client.get("/settings/importing").text

    def details(row, page=page):
        block = page.split(f'id="{row}"')[1].split('<div class="how">')[0]
        assert '<details class="facts"><summary' in block  # closed until opened
        return unescape(_text(block.split("<dl>")[1]))

    assert details("group_limit") == (
        "Default 50 members Now from config.yaml Change A change is used with the next import. The figures are worked out "
        "again. In .env TEALEAVES__FILTERS__GROUP_SIZE_LIMIT=80")
    also = details("also")
    assert "Channels Default: off. Now from the default. Bots Default: off. Now from a change here." in also
    assert "TEALEAVES__FILTERS__INCLUDE_BOTS=true" in also and also.count("A change is used") == 1
    assert ("Default 7 days Now from the server's environment Change Change the line below, then run docker compose up -d . "
            "A change is used with the next pull. In .env TEALEAVES__IMPORT__EDIT_RECHECK_DAYS=30") == details("edits")
    assert "Change Used right away. In .env" in details("pull_time", client.get("/settings/schedules").text)
    monkeypatch.setenv("TEALEAVES__ANALYSIS__SESSION_GAP_HOURS", "5")  # set in a file, so nothing starts on a save
    gap = details("gap", client.get("/settings/analysis").text)
    assert "Each chat is grouped again with its next import" in gap and "The figures follow with the next import." in gap
    assert "Default No, only my own model, unless a job is set to the outside model Now from the default" in details(
        "outside", client.get("/settings/sharing").text)
    assert 'class="facts"' not in page.split('id="tg_chats"')[1].split('<div class="how">')[0]  # no setting, no details


@needs_db
def test_server_lists_what_is_set_in_files_with_the_line_for_each(conn, monkeypatch):
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berlin")
    html = _client().get("/settings/server").text
    page = unescape(_text(html))
    assert re.findall(r'<details class="server-yaml"><summary>([^<:]+): \d+</summary>', html) == [
        "Everyday settings", "Models", "Privacy and sharing", "Deployment"]
    assert re.search(r"Time zone The time zone that .*?TEALEAVES__TIMEZONE Europe/Berlin From the server's environment "
                     r"Default: UTC", page)
    assert "Temperature for ratings The same for ratings. TEALEAVES__LLM__RATING_TEMPERATURE 0.0 From the default" in page
    assert '<a href="/apps">Turn it on or off</a>' in html and "Model timeout" in page
    assert "TEALEAVES__FILTERS__GROUP_SIZE_LIMIT" not in page.split("Set in files")[1]  # it has a control


@needs_db
def test_server_shows_where_the_figures_go_after_an_update(conn, monkeypatch):
    """#430: without a line, an install from before 0.13.0 goes on sending them to the bundled VictoriaMetrics."""
    from tealeaves import config as cfg
    from tealeaves.metrics import push

    def figures():
        page = unescape(_text(_client().get("/settings/server").text))
        return re.search(r"TEALEAVES__METRICS__VICTORIAMETRICS_URL (.*?) Default: empty", page)[1]

    assert figures() == "empty From the default"
    cfg.set_state(conn, push.USES_BUNDLED, True)
    conn.commit()
    assert figures() == f"{push.BUNDLED} From before 0.13.0, when it was the default"
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://me:s3cret@192.168.1.10:8428")
    assert figures() == "http://192.168.1.10:8428 From the server's environment"


@needs_db
def test_every_value_in_a_row_of_several_has_a_visible_label(conn, monkeypatch):
    """A row with several values names each one beside its control (#220): no bare "On", no bare number."""
    from tealeaves import config as cfg
    from tealeaves.api.settings_page import SECTIONS, offered
    client = _client()
    shown = set()
    for reader, sec in [(r, s) for r in ("", "none") for s in SECTIONS]:  # without a model of your own, others are offered (#8)
        monkeypatch.setenv("LLM_READER", reader)
        multi = [r for r in sec.rows if len(r.fields) > 1]
        if not multi:
            continue
        html = client.get(f"/settings/{sec.id}").text
        for r in multi:
            for f in (f for f in r.fields if offered(f, cfg.Config(cfg.DEFAULTS))):
                shown.add(f.key)
                fid = "f-" + f.key.replace(".", "-")
                if f.kind in ("bool", "tick", "radio"):
                    assert f.label in unescape(html), (sec.id, f.key)
                    continue
                assert re.search(rf'<label for="{fid}">{re.escape(f.label)}</label>', html), (sec.id, f.key)
                assert re.search(rf'<(select|input)[^>]*id="{fid}"', html), (sec.id, f.key)
    assert shown == {f.key for s in SECTIONS for r in s.rows if len(r.fields) > 1 for f in r.fields}
    # The reviewing model's kinds were five bare selects before: each now has its own name beside it.
    html = client.get("/settings/sharing").text
    for name in ("Conversation labels", "Short conversations", "Model comparison pairs", "Trait ratings",
                 "Politeness ratings"):
        assert re.search(rf'<label for="f-analysis-routes-check_[a-z]+">{name}</label>', html), name
