"""The privacy checks on an install that says it has no model of its own (#8): what leaves goes without the extra check, once the
others catch enough names on your own chats, and only after you said so in Settings. Invented names only. Needs DATABASE_URL (see
conftest.py)."""
import json
import os
import re
import time
from pathlib import Path

import pytest
import yaml

pytestmark = [pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)"), pytest.mark.real_reader_place]

from test_ask import _client  # noqa: E402
from test_cov_cli import _archive_with_names, _NameModel, _run  # noqa: E402
from test_cov_mcp_server import _finding, _prepared, archive, secrets  # noqa: E402, F401 - fixtures
from test_every_check import SENT, SWEPT, Model  # noqa: E402
from test_names_train import _group_archive, _group_cfg, _group_run, _run_groups  # noqa: E402
from test_overview import _flat  # noqa: E402
from test_privacy_gate import GLINER, GROUPED, MADE_WITH, _routes  # noqa: E402

from tealeaves import config as cfg, models  # noqa: E402
from tealeaves.api.pages import privacy_level  # noqa: E402
from tealeaves.privacy import anonymiser as an, gate, level, names, outbound  # noqa: E402

KEY = "anonymiser.without_own_model"
TEXT = "had tea with toviq and Zorbina, then quellmark came"   # the name model finds the first, and its capital the second
AT_HOME = [{"alias": "local-reader", "model": "ollama/qwen3:14b"}]


class Service(names.RemoteDetector):
    """The names service, which finds toviq."""
    up = True

    def __init__(self):
        super().__init__("http://127.0.0.1:1", 1)

    def health(self):
        return {"ok": self.up, **GLINER}

    def find(self, texts):
        return [[(t.index("toviq"), t.index("toviq") + 5, 0.9)] if "toviq" in t else [] for t in texts]


def _say(conn, value=True, key=KEY) -> None:
    conn.execute("""INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (key, json.dumps(value)))
    conn.commit()


def _measured(conn, **over) -> None:
    """A test on your own chats, as anonymiser-eval --archive keeps it with the settings of now."""
    c = cfg.Config.load(conn)
    cfg.set_state(conn, "anonymiser_archive_recall", {
        "mentions": 400, "capitalised": 100, "missed_with_model_caps": 8, "missed_with_model_caps_lower": 6, "sweep": False,
        "model": GLINER, "at": time.time(), "passes": gate.passes(c), "made_with": {"reader": None, "parts": MADE_WITH["parts"]}, **over})
    conn.commit()


def _status(conn) -> dict:
    st = gate.status(conn, cfg.Config.load(conn))
    conn.commit()
    return st


def _shut(conn) -> dict:
    """{check: state} of those that keep the text here."""
    st = _status(conn)
    assert not st["open"]
    assert gate.reasons(st)  # each has its words
    return {ch["key"]: ch["state"] for ch in st["checks"] if not ch["ok"]}


@pytest.fixture()
def service(monkeypatch):
    found = Service()
    monkeypatch.setattr(names, "for_anonymiser", lambda c: found if c.get("anonymiser.name_model.enabled") else None)
    return found


@pytest.fixture()
def none_here(conn, service, no_presidio, monkeypatch):
    """LLM_READER=none, a gateway without a model of yours, and a name model."""
    import tealeaves.llm
    SWEPT.clear()
    SENT.clear()
    an._sweep_cache_clear()
    _routes(monkeypatch, [])
    monkeypatch.setenv("LLM_READER", "none")
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    monkeypatch.setattr(tealeaves.llm, "LLM", Model)
    return service


@pytest.fixture()
def alone(conn, none_here):
    """The same once you have said so, and the other checks catch enough."""
    _say(conn)
    _measured(conn)
    return none_here


def _to_the_outside_model(conn) -> None:
    for key, value in (("analysis.routes.session_summary", "outside"), ("analysis.outside.enabled", True), ("analysis.outside.require_preview", "never")):
        _say(conn, value, key)


def _ask_outside(conn, c=None):
    """One request of a job. c: the settings that it started with, which are those of now otherwise."""
    from tealeaves.analysis import llm_jobs
    _to_the_outside_model(conn)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', gen_random_uuid(), 'running') RETURNING id").fetchone()[0]
    ctx = llm_jobs.Ctx(conn, c or cfg.Config.load(conn), Model(), job_id=job)
    ctx.budget = lambda *a, **k: type("Any", (), {"check": lambda self, user, **k: None})()
    return ctx.run("session_summary", "Summarise this.", TEXT, [])


# ---------------------------------------------------------------- when it counts

@pytest.mark.parametrize("line,value,on", [
    ("none", True, True), ("none", False, False), (None, True, False), ("ollama_chat/qwen2.5:14b", True, False), ("none", "true", False),
    ("none", 1, False), ("none", None, False), ("none", ["yes"], False)])
def test_it_takes_the_line_and_your_word_and_only_true_counts(conn, monkeypatch, line, value, on):
    monkeypatch.setenv("LLM_READER", line) if line else monkeypatch.delenv("LLM_READER", raising=False)
    _say(conn, value)
    c = cfg.Config.load(conn)
    assert cfg.without_own_model(c) is on
    assert gate.every_check(c) == {"sweep": not on, "caps": True} and ("extra_check" in gate.all_of_them(c)) is not on


def test_settings_that_were_not_loaded_in_the_usual_way_are_read_as_strictly(monkeypatch):
    monkeypatch.setenv("LLM_READER", "none")
    assert [cfg.without_own_model(cfg.Config({"anonymiser": {"without_own_model": v}})) for v in (True, "true", 1, "false")] == [True, False, False, False]


def test_every_install_starts_without_it(conn, monkeypatch):
    for line in ("", "none"):
        monkeypatch.setenv("LLM_READER", line)
        assert not cfg.without_own_model(cfg.Config.load(conn))


def test_a_line_that_cannot_be_read_switches_nothing_on(conn, monkeypatch):
    monkeypatch.setenv("LLM_READER", "none")
    for line, on in (("true", True), ("yes please", False), ("'true'", False)):
        monkeypatch.setenv("TEALEAVES__ANONYMISER__WITHOUT_OWN_MODEL", line)
        assert cfg.without_own_model(cfg.Config.load(conn)) is on, line


# ---------------------------------------------------------------- what has to pass

def test_the_other_checks_open_the_gate_once_they_catch_enough(conn, alone):
    st = _status(conn)
    assert st["open"] and [ch["key"] for ch in st["checks"]] == ["recall", "presidio", "name_model", "no_own_model"]


def test_without_your_word_it_stays_shut_and_says_what_you_can_do(conn, none_here):
    _measured(conn)
    assert {"recall", "extra_check", "reader"} <= set(_shut(conn))
    assert gate.LEFT_OUT in gate.reasons(_status(conn))


@pytest.mark.parametrize("over,state", [
    ({"missed_with_model_caps": 21}, "low"), ({"mentions": 40, "missed_with_model_caps": 0}, "too_few"), ({"at": time.time() - 40 * 86400}, "old"),
    ({"model": {**GLINER, "threshold": 0.3}}, "other_model"), ({"made_with": {"reader": None, "parts": {"presidio": "0"}}}, "other_versions"),
    ({"made_with": None}, "unknown_models")])
def test_the_bar_is_the_same(conn, alone, over, state):
    _measured(conn, **over)
    assert _shut(conn) == {"recall": state}


def test_a_check_that_does_not_work_keeps_the_text_here(conn, alone, monkeypatch):
    alone.up = False
    assert _shut(conn) == {"name_model": "down"}
    alone.up = True
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "false")
    assert _shut(conn) == {"name_model": "off"}
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    gate.note_presidio(conn, cfg.Config.load(conn), "ImportError")
    assert _shut(conn) == {"presidio": "down"}


# ---------------------------------------------------------------- whether the gateway lists one

def _compose_lists() -> list[dict]:
    """What LiteLLM 1.115.1 lists with docker/docker-compose.yml and LLM_READER=none, as read_routes gives it: it leaves out a line
    whose model is none (looked at with the real one), and has the other three."""
    text = (Path(__file__).resolve().parents[2] / "docker" / "docker-compose.yml").read_text().replace("${LLM_READER:-ollama_chat/qwen2.5:14b}", "none")
    while "${LLM_" in text:   # every other line as it is when nobody set it
        text = re.sub(r"\$\{LLM_\w+(?::?[-+]([^${}]*))?\}", r"\1", text)
    routes = []
    for m in yaml.safe_load(yaml.safe_load(text)["configs"]["litellm"]["content"])["model_list"]:
        params = m["litellm_params"]
        if params["model"] != "none":
            routes.append({"alias": m["model_name"], **{k: params[k] for k in ("model", "api_base") if k in params}})
    return routes


def test_the_list_of_our_own_compose_file_has_none(conn, alone, monkeypatch):
    routes = _compose_lists()
    assert [r["alias"] for r in routes] == ["local-reader-alt", "local-embed", "outside-reader", "outside-anthropic/*", "outside-openai/*"]
    assert routes[0] == {"alias": "local-reader-alt", "model": "ollama_chat/qwen3:14b", "api_base": "http://ollama:11434"}
    _routes(monkeypatch, routes)
    gate._forget_place()
    assert _status(conn)["open"]
    for line, value in (("LLM_READER_ALT", "ollama_chat/qwen3:14b"), ("LLM_READER_ALT_API_BASE", "http://ollama:11434")):
        monkeypatch.setenv(line, value)   # once somebody chose the second one it counts
        gate._forget_place()
        assert _shut(conn) == {"no_own_model": "here"}
        monkeypatch.delenv(line)
    cfg.set_state(conn, models.KEY, {"at": time.time(), "server": "ollama", "routes": [{**routes[0], "place": "lan", "bundled": True, "has": True}]})
    gate._forget_place()
    assert _shut(conn) == {"no_own_model": "here"}   # and where its server has it


@pytest.mark.parametrize("route", [
    AT_HOME[0], {**AT_HOME[0], "credential": True}, {**AT_HOME[0], "also": True}, {"alias": "*", "model": "ollama_chat/*", "api_base": "http://10.0.0.5"},
    {"alias": "local-*", "model": "openai/*", "api_base": "http://10.0.0.5"}, {**AT_HOME[0], "api_base": "http://nobody-knows.invalid"},
    {**AT_HOME[0], "api_base": "https://8.8.8.8"}, {"alias": "local-reader-alt", "model": "openai/mine", "api_base": "http://10.0.0.5"},
    {"alias": "local-reader-alt", "model": "ollama_chat/qwen3:14b", "credential": True}])
def test_one_that_is_listed_keeps_the_text_here_wherever_it_is(conn, alone, monkeypatch, route):
    _routes(monkeypatch, [{"alias": "local-embed", "model": "ollama/bge-m3"}, route])
    gate._forget_place()
    assert _shut(conn) == {"no_own_model": "here"}


def _says(monkeypatch, case: str) -> None:
    import httpx

    from tealeaves import runs
    _routes(monkeypatch, [{**AT_HOME[0], "api_base": "http://nobody-knows.invalid"}])   # listed, where nobody can say where it is
    asked = httpx.Request("GET", "http://litellm:4000/model/info")
    wrong = {"down": httpx.ConnectError("refused"), "401": httpx.HTTPStatusError("no", request=asked, response=httpx.Response(401, request=asked)),
             "no list": ValueError("not a list of models")}.get(case)
    if wrong:
        def read_routes(c, **_kw):
            raise wrong
        monkeypatch.setattr(runs, "read_routes", read_routes)
    gate._forget_place()


@pytest.mark.parametrize("key", [True, False])
@pytest.mark.parametrize("case", ["down", "401", "no list", "listed"])
def test_a_record_that_says_none_counts_for_half_an_hour_and_only_while_the_gateway_does_not_answer(conn, archive, alone, monkeypatch, case, key):  # noqa: F811
    """key: whether this process holds the gateway's key, as the worker does and the web app doesn't."""
    c = cfg.Config.load(conn)
    gate.record_place(conn, c)   # as the worker leaves it, with the place that lasts
    gate.record_listed(conn, c)
    conn.commit()
    _says(monkeypatch, case)
    gate.record_listed(conn, c)   # the worker's next look
    conn.commit()
    if not key:
        monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: None)
        gate._forget_place()
    state = {"down": "ok", "listed": "here"}.get(case, "unknown")
    assert gate.own_model_listed(conn, c) == state
    if state == "ok":
        assert _status(conn)["open"]
    else:
        assert _shut(conn) == {"no_own_model": state}

    conn.execute("""UPDATE settings SET value = jsonb_set(value, '{at}', to_jsonb(%s::float8)) WHERE key = %s""",
                 (time.time() - gate.RECORD_MAX_SECONDS - 1, f"state.{gate.LISTED_KEY}"))
    conn.commit()
    gate._forget_place()
    assert _shut(conn) == {"no_own_model": "here" if case == "listed" and key else "unknown"}
    if key:
        with pytest.raises(outbound.GateShut, match="model gateway lists"):
            _ask_outside(conn)
        assert not SENT


def test_a_record_of_another_gateway_or_name_says_nothing(conn, alone, monkeypatch):
    gate.record_listed(conn, cfg.Config.load(conn))
    conn.commit()
    _says(monkeypatch, "down")
    assert _status(conn)["open"]
    for key, value in (("llm.base_url", "http://10.0.0.9:4000/v1"), ("analysis.models.local", "mine")):
        c = cfg.Config.load(conn)
        cfg.set_path(c.data, key, value)
        assert gate.own_model_listed(conn, c) == "unknown"


def test_the_worker_keeps_it_only_where_there_is_no_model(conn, alone, monkeypatch):
    from tealeaves import worker
    c = cfg.Config.load(conn)
    worker._look_at_reader(conn, c)
    assert cfg.get_state(conn, gate.LISTED_KEY)["listed"] == "ok"
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.LISTED_KEY}",))
    monkeypatch.delenv("LLM_READER")
    worker._look_at_reader(conn, c)
    assert cfg.get_state(conn, gate.LISTED_KEY) is None


def test_a_figure_made_one_way_never_opens_the_other(conn, alone, monkeypatch):
    with_it = {"sweep": True, "made_with": MADE_WITH}
    _measured(conn, **with_it)
    assert _shut(conn) == {"recall": "not_measured_without"}
    asked = {**gate.passes(cfg.Config(cfg.DEFAULTS))}   # one made with --no-sweep before you said so
    _measured(conn, passes=asked)
    assert _shut(conn) == {"recall": "other_settings"}

    _measured(conn)   # and the other way round: your own model is there again, with the setting still on
    monkeypatch.delenv("LLM_READER")
    _routes(monkeypatch, AT_HOME)
    gate._forget_place()
    monkeypatch.setattr(gate, "_extra_check", lambda conn, c, place: {"key": "extra_check", "ok": True, "state": "ok"})
    assert _shut(conn) == {"recall": "not_measured"}
    _measured(conn, sweep=True, passes={"presidio": True, "regions": [], "without_own_model": True})
    assert _shut(conn) == {"recall": "other_settings"}


# ---------------------------------------------------------------- what leaves

def test_a_job_leaves_on_careful_with_the_other_checks(conn, archive, alone):  # noqa: F811
    _ask_outside(conn)
    (route, messages), = SENT
    said = json.dumps(messages)
    assert route == "outside" and not SWEPT
    assert "toviq" not in said and "Zorbina" not in said and "had tea with" in said
    assert conn.execute("SELECT level FROM outbound_log").fetchone()[0] == level.CAREFUL


@pytest.mark.parametrize("change", ["your word", "the line", "the name model", "the figure"])
def test_nothing_leaves_once_one_of_them_is_gone(conn, archive, alone, monkeypatch, change):  # noqa: F811
    if change == "your word":
        _say(conn, False)
    elif change == "the line":
        monkeypatch.delenv("LLM_READER")
    elif change == "the name model":
        alone.up = False
    else:
        _measured(conn, missed_with_model_caps=40)
    with pytest.raises((outbound.GateShut, an.ExtraCheckNotRun)):
        _ask_outside(conn)
    assert not SENT and not conn.execute("SELECT 1 FROM outbound_log").fetchone()


@pytest.mark.parametrize("extra_check", [True, False])
def test_your_word_taken_back_holds_for_a_text_that_was_made_ready(conn, archive, alone, monkeypatch, extra_check):  # noqa: F811
    """A job can go on for hours with the settings it started with."""
    _to_the_outside_model(conn)
    c = cfg.Config.load(conn)
    clean = an.Anonymiser(conn, c, name_detector=alone).pseudonymise(TEXT, purpose="outside:session_summary", every_check=True)
    assert clean.every_check and "extra_check" not in clean.left_on and level.fits(conn, clean, "outside") == level.CAREFUL
    conn.commit()
    _say(conn, extra_check, "anonymiser.llm_sweep")
    _say(conn, False)
    with pytest.raises(level.Changed):
        level.fits(conn, clean, "outside")
    conn.rollback()
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, c)
    assert not SENT


def test_one_that_got_the_extra_check_may_still_go(conn, alone):
    clean = an.CleanPayload("hi", [], "outside:x", every_check=True, left_on=frozenset({"presidio", "name_model", "extra_check"}), _minted=True)
    assert level.fits(conn, clean, "outside") == level.CAREFUL


@pytest.mark.parametrize("figures_too", [False, True])
def test_connected_apps_get_answers_this_way_too(conn, archive, alone, figures_too):  # noqa: F811
    from tealeaves.mcp_server import server
    conn.execute("DELETE FROM findings")
    _finding(conn, "summary", {"summary": TEXT}, archive["ana"], archive["session"])
    _say(conn, figures_too, "anonymiser.llm_sweep_mcp")
    _prepared(conn)
    out = json.dumps(server.summaries())
    assert "had tea with" in out and "toviq" not in out and "Zorbina" not in out and not SWEPT
    assert server._respond("get_metrics", {"count": 3}, text=False) == {"count": 3} and not SWEPT   # figures alone
    _say(conn, False)
    with pytest.raises(Exception, match="extra check needs a model of your own"):
        server.summaries()


def test_a_summary_for_apps_says_which_checks_read_it(conn, alone):
    """So that one read without Presidio is read again once that is on."""
    from tealeaves import app_index

    def mark():
        return app_index.Names(conn, cfg.Config.load(conn)).checks
    careful = mark()
    assert careful and "presidio" in careful and "extra_check" not in careful
    _say(conn, False, "anonymiser.presidio")
    assert mark() != careful
    _say(conn, False)
    assert mark() == ""   # every check, with a model of your own


def test_my_own_decision_asks_for_the_checks_that_are_there(conn, archive, alone):  # noqa: F811
    _say(conn, "own_decision", level.WAYS["outside"])
    _measured(conn, missed_with_model_caps=200)
    c = cfg.Config.load(conn)
    assert gate.left_on(c, "outside") == {"presidio", "name_model"} and level.status(conn, c, "outside")["open"]
    _ask_outside(conn)
    assert len(SENT) == 1 and not SWEPT


def test_jobs_for_the_outside_model_no_longer_wait_for_one_of_yours(conn, none_here):
    _to_the_outside_model(conn)
    c = cfg.Config.load(conn)
    assert not models.writes(conn, c) and "session_summary" in models.held(conn, c)
    conn.commit()
    _say(conn)
    c = cfg.Config.load(conn)
    assert models.writes(conn, c) and "session_summary" not in models.held(conn, c)


# ---------------------------------------------------------------- the measurement

def test_the_command_measures_what_leaves_and_opens_the_gate(conn, secrets, none_here, monkeypatch, capsys):  # noqa: F811
    _archive_with_names(conn)
    _say(conn)
    _say(conn, 1, "anonymiser.gate.min_mentions")
    model = _NameModel(["espie"])
    model.kind, model.name = GLINER["kind"], GLINER["model"]
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    monkeypatch.setattr(names, "identity", lambda detector: dict(GLINER))
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--name-model", "gliner")
    said = capsys.readouterr().out
    assert "sweep" not in said and "extra check" not in said and "privacy gate" not in said and not SWEPT
    kept = cfg.get_state(conn, "anonymiser_archive_recall")
    assert kept["sweep"] is False and kept["passes"]["without_own_model"] and kept["made_with"]["reader"] is None
    st = _status(conn)
    assert next(ch for ch in st["checks"] if ch["key"] == "recall")["state"] in ("ok", "low")

    _say(conn, False)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--name-model", "gliner")
    assert gate.UNKNOWN_READER_LEFT_OUT in capsys.readouterr().out


def test_the_invented_chats_are_read_the_same_way(conn, secrets, none_here, monkeypatch, capsys):  # noqa: F811
    _say(conn)
    model = _NameModel(["espie"])
    model.kind, model.name = GLINER["kind"], GLINER["model"]
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    monkeypatch.setattr(names, "identity", lambda detector: dict(GLINER))
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--by-language", "--name-model", "gliner")
    said = capsys.readouterr().out
    assert "no model of your own" in said and "without your own model" not in said and not SWEPT


def test_a_name_model_trained_in_groups_is_measured_the_same_way(conn, tmp_path, monkeypatch):
    _group_archive(conn, tmp_path, monkeypatch)
    _group_run(monkeypatch, misses={"jorvik"}, sweep=lambda text: SWEPT.append(text) or {"items": []})
    SWEPT.clear()
    monkeypatch.setenv("LLM_READER", "none")
    c = _group_cfg()
    c.data["anonymiser"]["without_own_model"] = True
    _meta, printed = _run_groups(conn, c, tmp_path / "v1")
    kept = cfg.get_state(conn, gate.GROUPS_KEY)
    assert not SWEPT and kept["sweep"] is False and kept["passes"] == gate.passes(c) and kept["passes"]["without_own_model"]
    assert kept["held_out_mentions"] and "extra check" not in "\n".join(printed) and gate.UNKNOWN_READER not in printed


# ---------------------------------------------------------------- the pages

def test_settings_offers_it_only_without_a_model_of_your_own(conn, none_here, monkeypatch):
    client = _client()
    both = ('name="anonymiser.llm_sweep"', 'name="anonymiser.llm_sweep_mcp"')
    page = client.get("/settings/sharing").text
    assert f'name="{KEY}"' in page and all(b in page for b in both)   # those matter while it is off, and can be switched off
    on = {KEY: "on", "anonymiser.llm_sweep": "on", "anonymiser.presidio": "on", "anonymiser.dates": "on"}
    res = client.post("/settings/sharing", data=on, follow_redirects=False)   # on Careful too: a figure from before opens the gate at once
    assert res.status_code == 200 and "nothing looks for the names that the other checks miss" in _flat(res.text)
    assert not cfg.without_own_model(cfg.Config.load(conn))
    conn.commit()
    monkeypatch.setattr(privacy_level, "_is_them", lambda *a: "")
    assert "Saved" in client.post("/settings/sharing", data=on, follow_redirects=False).headers["location"]
    assert cfg.without_own_model(cfg.Config.load(conn))
    conn.commit()
    page = client.get("/settings/sharing").text
    assert f'name="{KEY}"' in page and not any(b in page for b in both)
    hidden = re.findall('name="not_offered" value="([^"]+)"', page)
    assert sorted(hidden) == ["anonymiser.llm_sweep", "anonymiser.llm_sweep_mcp"]

    monkeypatch.delenv("LLM_READER")   # that page is still open, and saved only now
    client.post("/settings/sharing", data={"not_offered": hidden, "anonymiser.presidio": "on", "anonymiser.dates": "on"}, follow_redirects=False)
    assert cfg.Config.load(conn).get("anonymiser.llm_sweep") is True
    conn.commit()


def test_switching_it_off_asks_nobody(conn, alone):
    res = _client().post("/settings/sharing", data={"anonymiser.presidio": "on", "anonymiser.dates": "on"}, follow_redirects=False)
    assert "Saved" in res.headers["location"] and not cfg.without_own_model(cfg.Config.load(conn))


def test_settings_does_not_offer_it_with_a_model_of_your_own(conn, none_here, monkeypatch):
    client = _client()
    monkeypatch.delenv("LLM_READER")

    page = client.get("/settings/sharing").text
    assert f'name="{KEY}"' not in page and 'name="anonymiser.llm_sweep"' in page
    with pytest.raises(ValueError, match="cannot be changed"):
        cfg.set_ui_setting(conn, KEY, True)


def test_on_my_own_decision_it_asks_who_you_are(conn, none_here):
    """There the extra check was asked for until now, so more can leave."""
    _say(conn, "own_decision", level.WAYS["outside"])
    res = _client().post("/settings/sharing", data={KEY: "on", "anonymiser.presidio": "on", "anonymiser.dates": "on"}, follow_redirects=False)
    assert res.status_code == 200 and "the extra check" in _flat(res.text)
    assert not cfg.without_own_model(cfg.Config.load(conn))


def test_the_pages_say_what_is_checked(conn, none_here):
    client = _client()
    page = _flat(client.get("/requests/checks").text)
    assert "Settings can go without it" in page and "No model of your own" not in page
    assert "Not measured yet. First say in Settings" in page
    _say(conn, False, "anonymiser.llm_sweep")
    assert "Settings can go without it" in _flat(client.get("/requests/checks").text)
    conn.commit()
    assert gate.reasons(_status(conn)).count(gate.LEFT_OUT) == 1
    _say(conn)
    page = _flat(client.get("/requests/checks").text)
    assert "Not measured yet without a model of your own" in page and "No model of your own" in page and "Extra check" not in page
    conn.commit()
    _measured(conn, passes={"presidio": True, "regions": []})
    assert "or what Settings says about a model of your own, has changed since" in _flat(client.get("/requests/checks").text)
    conn.commit()
    _measured(conn, missed_with_model_caps=16)
    page = _flat(client.get("/requests/checks").text)
    assert "They all pass" in page and "96.0% of 400 names" in page
    page = _flat(client.get("/requests").text)
    assert "caught 384 of 400 names. Your own model doesn't look for missed names here." in page and "extra check is" not in page
    page = _flat(client.get("/settings/privacy-level/outside").text)
    assert "384 of 400 names" in page and "That was with" not in page


def test_a_name_model_trained_in_groups_is_told_to_train_again(conn, none_here, monkeypatch):
    """For one, anonymiser-eval makes no figure that counts."""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    _say(conn)
    monkeypatch.setattr(Service, "health", lambda self: {"ok": True, **GROUPED})
    cfg.set_state(conn, "archive_id", GROUPED["archive_id"])
    conn.commit()
    st = _status(conn)
    assert next(ch for ch in st["checks"] if ch["key"] == "recall")["state"] == "not_measured_without"
    detail = _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]
    assert "names-train --replace --groups" in detail and "anonymiser-eval" not in detail


def test_training_in_groups_says_what_to_do_first(conn, tmp_path, monkeypatch):
    _group_archive(conn, tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_READER", "none")
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    with pytest.raises(SystemExit, match=gate.LEFT_OUT):
        _run_groups(conn, _group_cfg(), tmp_path / "v1")
