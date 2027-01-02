"""A key for an outside model that an admin adds in Settings (#8): who may, how it is kept, where it goes, and that an OK and a
request for one provider never count for the other. Invented providers' answers and keys only. Needs DATABASE_URL (see conftest.py)."""
import ast
import json
import logging
import os
import threading
import time
from html import unescape
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from conftest import goes_outside  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from test_cov_outbound import MESSAGES, SCHEMA, _clean, _job  # noqa: E402
from test_sign_in import PASSWORD, admin, app, client, oidc_sign_in, provider, secrets, set_up_oidc  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg, db, model_test, models, outside_key, recovery, runs, worker  # noqa: E402
from tealeaves.llm import LLM, LLMError, ModelServerDown  # noqa: E402
from tealeaves.privacy import outbound  # noqa: E402

KEY, ANOTHER = "sk-ant-invented/key+one$for-tests-AAA1", "sk-ant-other%invented-key-tests-CCC3"  # as Anthropic's begin
KEY2, ANOTHER2 = "another%invented-key-tests-BBB2", "a-third%invented-key-tests-DDD4"
PAGE = "/settings/models/outside-key"
SONNET, GPT = "anthropic:claude-sonnet-5-6", "openai:gpt-6.2-sol"
SHIPPED = models.LINES["outside-reader"][1]


def gateway(conn, given="no", model=SHIPPED, routes=True, quiet="yes", **more):
    """What the worker recorded of the model gateway."""
    rows = [{"alias": "outside-reader", "model": model, "place": "outside", "at": "", **({"key_given": given} if given else {}), **more}]
    if routes:
        rows += [{"alias": f"outside-{p}/*", "model": f"{p}/*", "place": "outside", "at": "", **({"quiet_log": quiet} if quiet else {})}
                 for p in outside_key.PROVIDERS]
    cfg.set_state(conn, models.KEY, {"routes": rows, "server": "", "at": time.time()})
    conn.commit()
    says([{"model_name": r["alias"], "litellm_params": {"model": r["model"]},
           "model_info": {k: r[k] for k in ("key_given", "quiet_log") if k in r}} for r in rows])


NOW: dict = {}  # what the gateway says when it is asked


def says(data, status=200, error=None, then=None):
    """then: called each time it is asked."""
    NOW.update(data=data, status=status, error=error, then=then, asked=0)


def _get(real):
    def get(url, **kwargs):
        if not url.endswith("/model/info"):
            return real(url, **kwargs)
        NOW["asked"] += 1
        if NOW["then"]:
            NOW["then"]()
        if NOW["error"]:
            raise NOW["error"]
        return httpx.Response(NOW["status"], json={"data": NOW["data"]}, request=httpx.Request("GET", url))
    return get


@pytest.fixture(autouse=True)
def gateway_now(monkeypatch):
    says([])
    monkeypatch.setattr(httpx, "get", _get(httpx.get))


@pytest.fixture()
def here(conn, app, secrets, gate_open, monkeypatch):  # noqa: F811
    for name in ("pseudonym.key", "sealing.key"):
        (secrets / name).write_text(Fernet.generate_key().decode())
    monkeypatch.delenv("LLM_OUTSIDE", raising=False)
    gateway(conn)
    goes_outside(conn, "session_summary")
    conn.commit()
    return conn


def add(conn, provider="anthropic", key=None, model=""):
    key = {"anthropic": KEY, "openai": KEY2}.get(provider, KEY) if key is None else key
    outside_key.save(conn, cfg.Config.load(conn), provider, model or outside_key.PROVIDERS[provider].models[0], key)
    conn.commit()


def now(conn):
    return outside_key.target(conn, cfg.Config.load(conn))


def text(c, path):
    return unescape(" ".join(c.get(path).text.split()))


def form(choice=SONNET, key=KEY, password=PASSWORD, **more):
    return {"choice": choice, "key": key, "password": password, **more}


class Gateway:
    """The model gateway: keeps what it is asked, and answers as it is told."""

    def __init__(self, monkeypatch, *answers):
        self.asked, self.answers = [], list(answers)
        monkeypatch.setattr(LLM, "_post", self.post)
        monkeypatch.setattr("tealeaves.llm.time.sleep", lambda s: None)

    def post(self, path, body, direct):
        self.asked.append(json.loads(json.dumps(body)))
        said = self.answers.pop(0) if self.answers else {"summary": "fine"}
        if callable(said):
            said = said()
        if isinstance(said, Exception):
            raise said
        if isinstance(said, tuple):
            return httpx.Response(said[0], text=said[1])
        return httpx.Response(200, json={"choices": [{"message": {"content": said if isinstance(said, str) else json.dumps(said)}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


def made(conn, body=None):
    """A payload for the outside model of now, as the anonymiser makes one."""
    clean = _clean(body)
    clean.target = now(conn).mark
    return clean


def send(conn, clean, job=None, job_type="session_summary"):
    c = cfg.Config.load(conn)
    return outbound.send_to_outside(conn, c, LLM(c, conn), job or _job(conn), job_type, clean, MESSAGES, SCHEMA, [])


# ---------------------------------------------------------------- 1. who

def test_adding_and_replacing_take_the_password_and_removing_one_press(here):
    a = admin(app_of())
    for wrong in ("", "not it"):
        r = a.post(PAGE, data=form(password=wrong))
        assert "That+password+isn" in r.headers["location"] and KEY not in r.headers["location"]
        here.rollback()
        assert outside_key.kept(here) is None
    assert a.post(PAGE, data=form()).headers["location"].startswith("/settings/models?msg=Saved")
    a.post(PAGE, data=form(key=ANOTHER, password="no"))
    here.rollback()
    assert outside_key.read(here) == KEY
    a.post(PAGE, data=form(key=ANOTHER))
    here.rollback()
    assert outside_key.read(here) == ANOTHER
    assert "removed" in a.post(PAGE + "/remove").headers["location"]
    here.rollback()
    assert outside_key.kept(here) is None and outside_key.read(here) is None
    assert "no+key" in a.post(PAGE + "/remove").headers["location"]


def app_of():
    from tealeaves.api.app import app as it
    return it


def test_single_sign_on_signs_in_again_first(here, provider):  # noqa: F811
    set_up_oidc(admin(app_of()))
    c, _ = oidc_sign_in(app_of(), provider)
    here.rollback()
    here.execute("UPDATE accounts SET access = 'admin'")
    here.execute("UPDATE auth_sessions SET confirmed_at = NULL")
    here.commit()
    page = text(c, PAGE)
    assert "You sign in again first." in page and f'href="{PAGE}/sign-in"' in page and "Your password" not in page
    assert "Sign+in+again+first" in c.post(PAGE, data=form()).headers["location"]
    here.rollback()
    assert outside_key.kept(here) is None
    assert c.get(PAGE + "/sign-in").headers["location"].startswith("http")
    here.execute("UPDATE auth_sessions SET confirmed_at = now()")
    here.commit()
    assert "You signed in again just now." in text(c, PAGE)
    assert "msg=Saved" in c.post(PAGE, data=form()).headers["location"]


def test_a_user_who_only_reads_sees_and_changes_nothing(here, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    add(here)
    outbound._log(here, "outside", made(here), None, "test", False, 5, provider="anthropic")
    here.commit()
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    u = client(app_of())
    for path in ("/settings/models", PAGE):
        assert u.get(path).status_code == 303, path
    assert u.post(PAGE, data=form(GPT, KEY2)).status_code == 403 and u.post(PAGE + "/remove").status_code == 403
    for path in ("/requests", "/requests/sent", "/status", "/"):
        said = u.get(path).text
        assert KEY not in said and KEY[-4:] not in said, path
    here.rollback()
    assert outside_key.read(here) == KEY
    server = Path(outside_key.__file__).parent / "mcp_server"
    assert not [f for f in server.rglob("*.py") if "outside_key" in f.read_text()]  # nor does a connected app


def test_the_demo_keeps_none(here, monkeypatch):
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    a = admin(app_of())
    assert a.post(PAGE, data=form()).status_code == 403 and a.post(PAGE + "/remove").status_code == 403
    assert "disabled" in a.get(PAGE).text
    here.rollback()
    assert outside_key.kept(here) is None


# ---------------------------------------------------------------- 2. how it is kept

def test_the_key_is_encrypted_and_in_nothing_else(here, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    a = admin(app_of())
    a.post(PAGE, data=form())
    for choice, key in ((GPT, KEY), (GPT, KEY.upper()), (SONNET, KEY2)):  # refused: it is under the other provider
        r = a.post(PAGE, data=form(choice, key))
        assert "A+key+from+Anthropic+begins+with+sk-ant-" in r.headers["location"] and key[:12] not in r.headers["location"]
    for name in (KEY, "sk-" + "x" * 30):  # the key in the wrong field
        assert name[:12] not in unescape(a.post(PAGE, data=form("anthropic:other", KEY, name=name)).headers["location"])
    for bad in ("short", KEY + " " + KEY, "é" * 30):
        assert "isn%27t+a+key" in a.post(PAGE, data=form(key=bad)).headers["location"]
    Gateway(monkeypatch, (401, f"refused {KEY}"))
    with pytest.raises(LLMError):
        outbound.approve_type(here, "session_summary")
        send(here, made(here))
    here.rollback()
    for (table,) in here.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall():
        rows = str(here.execute(f'SELECT t::text FROM "{table}" t').fetchall())
        assert KEY not in rows and KEY[-4:] not in rows, table
    assert KEY not in caplog.text
    for path in ("/settings/models", PAGE):
        page = a.get(path).text
        assert KEY not in page and f"Key ending in <code>{KEY[-4:]}</code>" in page, path
        assert "Anthropic, claude-sonnet-5-6." in page
    for path in ("/requests", "/requests/sent", "/status", "/settings/sharing", "/runs"):
        assert KEY[-4:] not in a.get(path).text, path


def test_grafana_and_the_statistics_have_nothing_of_it(here):
    assert not here.execute("SELECT has_table_privilege('grafana_ro', 'outside_key', 'SELECT')").fetchone()[0]
    assert here.execute("""SELECT attstattarget FROM pg_attribute WHERE attrelid = 'outside_key'::regclass AND attname = 'key_enc'""").fetchone()[0] == 0


@pytest.mark.parametrize("sealing_key", [None, "not a key", Fernet.generate_key().decode()])
def test_a_key_that_cant_be_read_again_sends_nothing(here, secrets, monkeypatch, sealing_key):  # noqa: F811
    add(here)
    gw, clean = Gateway(monkeypatch), made(here)
    outbound.approve_type(here, "session_summary")
    (secrets / "sealing.key").unlink()
    assert now(here).why and outside_key.read(here) is None
    if sealing_key:
        (secrets / "sealing.key").write_text(sealing_key)
    with pytest.raises(outbound.GateShut, match="can't be read"):
        send(here, clean)
    here.rollback()
    outside_key.look(here, cfg.Config.load(here))
    here.commit()
    assert gw.asked == [] and cfg.get_state(here, outside_key.UNREAD) is True
    role = next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside")
    assert role.state == "failing" and "can't be read" in role.note
    if sealing_key != "not a key":
        return
    with pytest.raises(outside_key.Invalid, match="no sealing.key"):
        add(here)


def test_the_page_says_that_the_worker_cant_read_it(here):
    add(here)
    cfg.set_state(here, outside_key.UNREAD, True)
    here.commit()
    assert "can't be read any more" in text(admin(app_of()), "/settings/models")


def test_a_row_changed_in_the_database_sends_the_key_nowhere(here):
    add(here)
    here.execute("UPDATE outside_key SET provider = 'openai'")
    assert outside_key.read(here) is None and now(here).why


def test_a_recovery_says_what_the_key_file_is_for(here):
    add(here)
    item = next(i for i in recovery.items(here, cfg.Config.load(here)) if i.key == "sealing.key")
    assert "the outside model's key that was added in Settings" in item.text
    outside_key.remove(here, cfg.Config.load(here))
    assert not [i for i in recovery.items(here, cfg.Config.load(here)) if i.key == "sealing.key"]


# ---------------------------------------------------------------- 3. the server's environment wins

@pytest.mark.parametrize("how", ["line", "key", "file"])
def test_the_servers_own_outside_model_wins(here, monkeypatch, how):
    add(here)
    if how == "line":
        monkeypatch.setenv("LLM_OUTSIDE", "mistral/some-model")
    else:
        gateway(here, *(("yes",) if how == "key" else ("no", "mistral/some-model")))
    gw = Gateway(monkeypatch)
    to = now(here)
    assert to.kind == "env" and to.alias is None
    clean = made(here)
    outside_key.settle(here, cfg.Config.load(here))
    outbound.approve_type(here, "session_summary")
    send(here, clean)
    assert [b["model"] for b in gw.asked] == ["outside-reader"] and "api_key" not in gw.asked[0] and gw.asked[0]["num_retries"] == 0
    a = admin(app_of())
    page = text(a, "/settings/models")
    assert "the server's environment sets the outside model" in page and "Replace the key" not in page and "Remove the key" in page
    assert 'name="key"' not in a.get(PAGE).text
    assert "environment+sets" in a.post(PAGE, data=form(key=KEY2)).headers["location"]
    with pytest.raises(outside_key.Invalid):
        add(here, key=KEY2)


def test_an_install_from_before_changes_nothing(here, monkeypatch):
    """Its gateway doesn't say whether it has a key. What was approved and waits stays as it was."""
    gateway(here, given=None, routes=False)
    outbound.approve_type(here, "session_summary")
    here.execute("INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements) VALUES (%s, 'topics', 'outside', '{}', '[]')",
                 (_job(here, "topics", "awaiting_approval"),))
    c = cfg.Config.load(here)
    for _ in range(2):
        assert outside_key.look(here, c).kind == "env"
    assert outbound.approved_types(here) == ["session_summary"]
    assert here.execute("SELECT target, status FROM outbound_pending").fetchall() == [("env:anthropic", "pending")]
    here.commit()
    gw = Gateway(monkeypatch)
    assert send(here, _clean()) == {"summary": "fine"} and gw.asked[0]["model"] == "outside-reader"
    page = text(admin(app_of()), PAGE)
    assert "is from before this release" in page and 'name="key"' not in page


def test_before_the_gateway_said_anything_no_ok_is_lost(here):
    cfg.set_state(here, models.KEY, {})
    c = cfg.Config.load(here)
    assert outside_key.settle(here, c).mark == "env:"
    outbound.approve_type(here, "session_summary")
    gateway(here, "yes")
    assert outside_key.settle(here, c).mark == "env:anthropic" and outbound.approved_types(here) == ["session_summary"]
    cfg.set_state(here, models.KEY, {})
    assert outside_key.settle(here, c).mark == "env:" and outbound.approved_types(here) == ["session_summary"]
    here.commit()
    assert "hasn't heard from the model gateway yet" in text(admin(app_of()), PAGE)
    gateway(here, "yes", "openai/some-model")  # another provider in .env starts anew too
    outside_key.settle(here, c)
    assert outbound.approved_types(here) == []


# ---------------------------------------------------------------- 4. the one door

def test_the_key_goes_with_the_request_on_the_providers_route(here, monkeypatch):
    for provider, key in (("anthropic", KEY), ("openai", KEY2)):  # noqa: F402
        add(here, provider, key)
        outbound.approve_type(here, "session_summary")
        gw = Gateway(monkeypatch)
        send(here, made(here))
        (asked,) = gw.asked
        assert (asked["model"], asked["api_key"]) == (f"outside-{provider}/{outside_key.PROVIDERS[provider].models[0]}", key)
        assert asked["disable_fallbacks"] is True and asked["num_retries"] == 0  # the gateway asks a provider once
        assert here.execute("SELECT provider FROM outbound_log ORDER BY id DESC LIMIT 1").fetchone()[0] == provider
        assert here.execute("SELECT route, model FROM llm_usage ORDER BY id DESC LIMIT 1").fetchone() == ("outside", asked["model"])


def test_after_the_key_is_removed_the_gateway_isnt_asked(here, monkeypatch):
    add(here)
    outside_key.remove(here, cfg.Config.load(here))
    gw, job = Gateway(monkeypatch), _job(here, status="waiting_gate")
    here.commit()
    assert now(here).kind == "none"
    outbound.approve_type(here, "session_summary")
    with pytest.raises(outbound.GateShut, match="the key for the outside model was removed"):
        send(here, made(here), job)
    here.rollback()
    c = cfg.Config.load(here)
    assert gw.asked == [] and outbound.release_gate_waits(here, c) == 0
    add(here)
    assert outbound.release_gate_waits(here, c) == 1


def test_a_gateway_without_the_routes_gets_nothing(here, monkeypatch):
    add(here)
    gw = Gateway(monkeypatch)
    gateway(here, routes=False)
    outbound.approve_type(here, "session_summary")
    with pytest.raises(outbound.GateShut, match="no route"):
        send(here, made(here))
    here.rollback()
    gateway(here, given=None)  # nor while it isn't known whether it has a key of its own
    assert now(here).kind == "unknown"
    with pytest.raises(outbound.GateShut, match="hasn't said"):
        send(here, made(here))
    assert gw.asked == []


@pytest.mark.parametrize("how", ["line", "shipped"])
def test_a_key_the_gateway_has_in_another_way_goes_on(here, monkeypatch, how):
    """The gateway says that OUTSIDE_MODEL_API_KEY is empty, as with OPENAI_API_KEY in a compose file of one's own. That stops nothing and
    clears nothing."""
    if how == "line":
        monkeypatch.setenv("LLM_OUTSIDE", "openai/some-model")
        gateway(here, model="openai/some-model")
    outbound.approve_type(here, "session_summary")
    cfg.set_state(here, outside_key.TARGET, None)
    here.commit()
    for _ in range(2):
        to = outside_key.look(here, cfg.Config.load(here))
        assert (to.kind, to.why) == ("env", "") and outbound.approved_types(here) == ["session_summary"]
    gw = Gateway(monkeypatch)
    assert send(here, made(here)) == {"summary": "fine"} and [b["model"] for b in gw.asked] == ["outside-reader"]
    note = next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside").note
    assert "OUTSIDE_MODEL_API_KEY" in note


@pytest.mark.parametrize("quiet", [None, "", "no", "os.environ/QUIET_LOG"])
def test_a_gateway_that_doesnt_say_its_log_is_quiet_gets_no_key(here, monkeypatch, quiet):
    add(here)
    outbound.approve_type(here, "session_summary")
    clean, gw = made(here), Gateway(monkeypatch)
    gateway(here, quiet=quiet)
    assert now(here).why == outside_key.LOUD
    with pytest.raises(outbound.GateShut, match="keeps a key out of its log"):
        send(here, clean)
    here.rollback()
    assert "Nothing was sent" in model_test.run(here, cfg.Config.load(here), "outside")["steps"][-1]["text"]
    with pytest.raises(outside_key.Invalid, match="can't take a key yet"):
        add(here, key=ANOTHER)
    here.rollback()
    a = admin(app_of())
    page = text(a, PAGE)
    assert "may write a key in its log, so it gets none" in page and "docker compose up -d" in page and 'name="key"' not in page
    assert "can%27t+take+a+key" in a.post(PAGE, data=form(key=ANOTHER)).headers["location"]
    here.rollback()
    assert outside_key.read(here) == KEY and gw.asked == []


def test_an_outside_model_in_env_needs_no_quiet_log(here, monkeypatch):
    gateway(here, "yes", routes=False)
    outbound.approve_type(here, "session_summary")
    gw = Gateway(monkeypatch)
    assert send(here, made(here)) == {"summary": "fine"} and "api_key" not in gw.asked[0]


@pytest.mark.parametrize("alias", ["outside-openai/x", "outside-anthropic/x", " Outside-OpenAI/x "])
def test_a_name_for_a_key_from_settings_cant_be_set_on_the_server(here, monkeypatch, alias):
    monkeypatch.setenv("TEALEAVES__ANALYSIS__MODELS__OUTSIDE", alias)
    outbound.approve_type(here, "session_summary")
    gw = Gateway(monkeypatch)
    with pytest.raises(outbound.GateShut, match="is a name for a key that is added in Settings"):
        send(here, made(here))
    assert gw.asked == []


def test_no_other_call_reaches_an_outside_route(here, monkeypatch):
    add(here)
    gw, c = Gateway(monkeypatch), cfg.Config.load(here)
    llm = LLM(c, here)
    for alias in ("outside-reader", "outside-anthropic/claude-sonnet-5-6", "outside-openai/x", " Outside-OpenAI/x", "OUTSIDE-anthropic/x"):
        for gate in (None, object()):
            with pytest.raises(outbound.NotAllowed):
                llm.chat(alias, MESSAGES, with_names=False, gate=gate)
    llm.local_alias = "outside-openai/x"
    with pytest.raises(outbound.NotAllowed):
        llm.complete_json("topics", MESSAGES, SCHEMA, with_names=False)
    llm.local_alias = "local-reader"
    llm.complete_json("topics", MESSAGES, SCHEMA, with_names=False)
    assert [b["model"] for b in gw.asked] == ["local-reader"] and "api_key" not in gw.asked[0]


def test_only_the_door_makes_a_gate_and_reads_the_key():
    """Every call in the app that could open an outside route, by file."""
    package = Path(outside_key.__file__).parent
    gates, reads = set(), set()
    for f in package.rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "Gate":
                gates.add(f.name)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("read", "opened") \
                    and getattr(n.func.value, "id", "") == "outside_key":
                reads.add(f.name)
    assert gates == {"outbound.py"} and reads == {"outbound.py"}


def test_both_gateway_files_have_the_routes_and_no_key_in_them():
    import yaml
    root = Path(__file__).resolve().parents[2]
    docker = yaml.safe_load((root / "docker/docker-compose.yml").read_text())
    files = [yaml.safe_load((root / "app/litellm" / f).read_text()) for f in ("config.yaml", "config.openai-compatible.yaml")]
    for it in [*files, yaml.safe_load(docker["configs"]["litellm"]["content"])]:
        by = {m["model_name"]: m for m in it["model_list"]}
        for p in outside_key.PROVIDERS:
            assert by[f"outside-{p}/*"]["litellm_params"] == {"model": f"{p}/*", "max_tokens": 4096, "max_retries": 0}
            assert by[f"outside-{p}/*"]["model_info"] == {"quiet_log": "os.environ/QUIET_LOG"}
        assert by["outside-reader"]["model_info"] == {"key_given": "os.environ/OUTSIDE_KEY_GIVEN"}
    quiet = (root / "app/litellm/quiet_errors.py").read_text()
    assert docker["configs"]["quiet_errors"]["content"].replace("$$", "$") == quiet
    app = yaml.safe_load((root / "app/docker-compose.yml").read_text())
    for it in (docker, app):  # the file with the filter is what starts it
        assert it["services"]["litellm"]["command"][0].rstrip().endswith("exec python -P /app/quiet_errors.py --config /app/proxy.yaml --port 4000")
    assert "./litellm/quiet_errors.py:/app/quiet_errors.py:ro" in app["services"]["litellm"]["volumes"]


def test_the_record_of_the_gateway_has_one_row_for_each_route(here, monkeypatch):
    def rows(*more):
        quiet = {"model_info": {"quiet_log": "yes"}}
        data = [{"model_name": f"outside-openai/{m}", "litellm_params": {"model": f"openai/{m}"}, **quiet} for m in ("a", "b")] + list(more) + [
            {"model_name": "outside-anthropic/*", "litellm_params": {"model": "anthropic/*"}, **quiet},
            {"model_name": "outside-reader", "litellm_params": {"model": SHIPPED}, "model_info": {"key_given": "no"}}]
        monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"data": data}, request=httpx.Request("GET", "http://x")))
        c = cfg.Config.load(here)
        got = models.described(c, runs.read_routes(c))
        cfg.set_state(here, models.KEY, {"routes": got, "server": "", "at": time.time()})
        return got
    assert [r["alias"] for r in rows()] == ["outside-anthropic/*", "outside-openai/*", "outside-reader"]
    assert rows()[2]["key_given"] == "no" and outside_key.routes_there(here) and outside_key.log_is_quiet(here)
    # One that doesn't say it makes the whole route one that doesn't
    for info in ({}, {"model_info": {"quiet_log": "no"}}):
        rows({"model_name": "outside-openai/c", "litellm_params": {"model": "openai/c"}, **info})
        assert outside_key.routes_there(here) and not outside_key.log_is_quiet(here)
    # One that leads to another address would take the key there
    rows({"model_name": "outside-openai/c", "litellm_params": {"model": "openai/c", "api_base": "http://elsewhere.example"}})
    assert not outside_key.routes_there(here)


# ---------------------------------------------------------------- 5. the OK starts anew

def test_another_provider_asks_again_and_another_key_doesnt(here, monkeypatch):
    add(here)
    gw, job = Gateway(monkeypatch), _job(here, status="awaiting_approval")
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here), job)
    here.commit()
    outbound.approve_type(here, "topics")
    outbound.approve_type(here, "check_labels")  # to a connected app, so no outside model matters to it
    add(here, key=ANOTHER)
    add(here, key="", model="claude-opus-5-6")
    assert outbound.approved_types(here) == ["check_labels", "topics"] and now(here).model == "claude-opus-5-6"
    assert here.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 1
    add(here, "openai")
    assert outbound.approved_types(here) == ["check_labels"]
    assert here.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    assert here.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "pending"
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here), job)
    here.commit()
    # Removed and added again is added anew, and so is going back to the first one
    for step in (lambda: outside_key.remove(here, cfg.Config.load(here)), lambda: add(here, "openai")):
        outbound.approve_type(here, "topics")
        step()
        assert outbound.approved_types(here) == ["check_labels"]
    assert gw.asked == []
    with pytest.raises(outside_key.Invalid, match="Enter the key from Anthropic"):
        add(here, "anthropic", "")


def test_an_approved_request_never_goes_to_the_other_provider(here, monkeypatch):
    add(here)
    gw, job = Gateway(monkeypatch), _job(here)
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here), job)
    here.execute("UPDATE outbound_pending SET status = 'approved'")
    here.commit()
    add(here, "openai", KEY2)
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here), job)
    assert gw.asked == []


def test_an_ok_given_on_a_page_from_before_the_change_doesnt_count(here):
    add(here)
    job = _job(here, status="awaiting_approval")
    here.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, target)
                    VALUES (%s, 'session_summary', 'outside', '{"hash": "x", "body": {}}', '[]', 'openai:7')""", (job,))
    here.commit()
    a = admin(app_of())
    pid = here.execute("SELECT id FROM outbound_pending").fetchone()[0]
    here.rollback()
    r = a.post(f"/requests/waiting/{pid}", data={"action": "approve_type"})
    assert "Not+approved" in r.headers["location"]
    here.rollback()
    assert outbound.approved_types(here) == [] and here.execute("SELECT status FROM outbound_pending").fetchone()[0] == "pending"


def test_a_change_while_it_is_made_or_tried_again_stops_it(here, monkeypatch):
    add(here)
    outbound.approve_type(here, "session_summary")
    clean = made(here)
    add(here, "openai", KEY2)
    outbound.approve_type(here, "session_summary")
    gw = Gateway(monkeypatch)
    with pytest.raises(outbound.GateShut, match="was changed while"):
        send(here, clean)
    here.rollback()
    assert gw.asked == []

    def busy(then):
        def answer():
            then()
            return 503, "busy"
        return answer
    for then, why in ((lambda: add(here, "anthropic", KEY), "was changed"),
                      (lambda: outside_key.remove(here, cfg.Config.load(here)), "was removed")):
        if outside_key.kept(here) is None or now(here).provider != "openai":
            add(here, "openai", KEY2)
        outbound.approve_type(here, "session_summary")
        gw = Gateway(monkeypatch, busy(then))
        with pytest.raises(outbound.GateShut, match=why):
            send(here, made(here))
        assert [b["api_key"] for b in gw.asked] == [KEY2], why
    # A new key of the same provider is the one that the next try takes
    add(here, "openai", KEY2)
    outbound.approve_type(here, "session_summary")
    gw = Gateway(monkeypatch, busy(lambda: add(here, "openai", ANOTHER2)))
    send(here, made(here))
    assert [b["api_key"] for b in gw.asked] == [KEY2, ANOTHER2]


def test_a_change_before_the_first_try_stops_it(here, monkeypatch):
    """The log is written and the locks are let go before the request goes."""
    add(here)
    outbound.approve_type(here, "session_summary")
    gw, clean, write = Gateway(monkeypatch), made(here), outbound._log

    def log_and_change(*args, **kwargs):
        write(*args, **kwargs)
        add(here, "openai")
    monkeypatch.setattr(outbound, "_log", log_and_change)
    with pytest.raises(outbound.GateShut, match="was changed while"):
        send(here, clean)
    assert gw.asked == []


@pytest.mark.parametrize("change", ["provider", "remove", "off"])
def test_a_change_after_an_answer_in_the_wrong_form_stops_the_second_question(here, monkeypatch, change):
    add(here)
    outbound.approve_type(here, "session_summary")

    def answer():
        if change == "provider":
            add(here, "openai")
        elif change == "remove":
            outside_key.remove(here, cfg.Config.load(here))
        else:
            goes_outside(here)
            cfg.set_ui_setting(here, "analysis.outside.enabled", False)
        here.commit()
        return "no json"
    gw = Gateway(monkeypatch, answer)
    with pytest.raises(outbound.GateShut):
        send(here, made(here))
    assert [b["api_key"] for b in gw.asked] == [KEY]
    here.rollback()
    if change != "provider":
        return
    outbound.approve_type(here, "session_summary")  # and another key of the same provider goes with the second question
    gw = Gateway(monkeypatch, lambda: (add(here, "openai", ANOTHER2), "no json")[1])
    send(here, made(here))
    assert [b["api_key"] for b in gw.asked] == [KEY2, ANOTHER2]


def test_the_key_cant_change_while_the_door_decides(here, monkeypatch):
    """From the question which outside model it is until what it decided is written down."""
    add(here)
    outbound.approve_type(here, "session_summary")
    here.commit()
    Gateway(monkeypatch)
    tried, write = [], outbound._log

    def try_it(*args, **kwargs):
        with db.connect() as other:
            other.execute("SET lock_timeout = '200ms'")
            other.commit()
            for change in (lambda: add(other, "openai"), lambda: outside_key.remove(other, cfg.Config.load(other))):
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    change()
                other.rollback()
                tried.append(1)
        return write(*args, **kwargs)
    monkeypatch.setattr(outbound, "_log", try_it)
    assert send(here, made(here)) == {"summary": "fine"} and tried == [1, 1]


@pytest.mark.parametrize("how", ["model", "key", "remove"])
def test_two_changes_at_once_go_one_after_the_other(here, how):
    """The second sees what the first one did: a model of Anthropic's isn't put beside OpenAI's key, and Anthropic is a new provider again."""
    if how == "remove":
        here.execute("INSERT INTO outside_key DEFAULT VALUES")  # as the migration leaves it
    else:
        add(here)
    here.commit()
    said = []

    def second():
        with db.connect() as other:
            try:
                if how == "remove":
                    said.append(outside_key.remove(other, cfg.Config.load(other)))
                    other.commit()
                else:
                    add(other, key="" if how == "model" else ANOTHER)
            except outside_key.Invalid as e:
                said.append(str(e))
    outside_key.save(here, cfg.Config.load(here), "openai", "gpt-6.2-sol", KEY2)  # not committed yet
    it = threading.Thread(target=second)
    it.start()
    with db.connect() as look:
        for _ in range(100):
            if look.execute("SELECT 1 FROM pg_locks WHERE NOT granted").fetchone():
                break
            look.rollback()
            time.sleep(0.05)
    here.commit()
    it.join(20)
    if how == "remove":
        assert said == [True] and outside_key.kept(here) is None
    elif how == "model":
        assert said == ["Enter the key from Anthropic."] and now(here).alias == "outside-openai/gpt-6.2-sol"
    else:
        assert now(here).mark == "anthropic:3" and outside_key.read(here) == ANOTHER


def test_the_anonymiser_says_which_one_a_payload_is_for(here):
    from tealeaves.privacy.anonymiser import Anonymiser
    add(here, "openai")
    anon = Anonymiser(here, cfg.Config.load(here), name_detector=None)
    assert anon.pseudonymise({"a": "x"}, purpose="outside:topics", sweep=False).target == now(here).mark == "openai:1"
    assert anon.pseudonymise({"a": "x"}, purpose="mcp:x", sweep=False).target is None
    cfg.set_ui_setting(here, "analysis.outside.privacy_level", "as_written")
    assert anon.as_written({"a": "x"}, purpose="outside:topics", way="outside").target == "openai:1"


def test_a_kept_answer_is_of_one_provider(here, monkeypatch):
    add(here)
    keys = []
    for provider in ("anthropic", "openai"):  # noqa: F402
        add(here, provider)
        keys.append(outbound._answer_key(here, cfg.Config.load(here), _clean(), SCHEMA, now(here)))
    assert keys[0] != keys[1]


# ---------------------------------------------------------------- 6. the key in an error

def test_the_key_is_taken_out_of_every_answer(here, monkeypatch, caplog):
    for said in (KEY, quote(KEY, safe=""), KEY[:9] + "****", json.dumps({"k": KEY}), f"x{KEY[4:20]}y"):
        got = outside_key.without(f"before {said} after", KEY)
        assert got.startswith("before ") and got.endswith(" after") and KEY[:8] not in got and KEY[6:14] not in got and "[key]" in got, said
    assert outside_key.without("nothing of it", KEY) == "nothing of it" and outside_key.without("x", None) == "x"
    add(here)
    outbound.approve_type(here, "session_summary")
    Gateway(monkeypatch, {"summary": f"your key is {KEY}"})
    got = send(here, made(here))
    assert got == {"summary": "your key is [key]"}
    for status in (400, 401, 429, 500):
        gw = Gateway(monkeypatch, *[(status, f"no: {KEY} {quote(KEY, safe='')}")] * 3)
        with pytest.raises(LLMError) as e:
            send(here, made(here))
        assert KEY[:8] not in str(e.value) and str(status) in str(e.value)
        assert len(gw.asked) == (3 if status == 500 else 1)
    assert KEY not in caplog.text


# ---------------------------------------------------------------- 7. the test

def test_the_test_sends_one_invented_sentence_once(here, monkeypatch):
    c = cfg.Config.load(here)
    add(here)
    gw = Gateway(monkeypatch, {"ok": True})
    got = model_test.run(here, c, "outside")
    (asked,) = gw.asked
    assert got["ok"] and "Anthropic accepted the key" in got["steps"][-1]["text"]
    assert model_test.SAID in asked["messages"][0]["content"] and len(asked["messages"]) == 1 and asked["api_key"] == KEY
    assert here.execute("SELECT purpose, provider, approved_by FROM outbound_log").fetchall() == [("outside:model_test", "anthropic", "test")]
    assert outbound.month_tokens(here) == 15
    cfg.set_state(here, model_test.KEY, {"outside": got})
    role = lambda: next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside")  # noqa: E731
    assert role().test["ok"] and role().where == "Anthropic, with the key added in Settings"
    add(here, key=ANOTHER)
    assert role().test is None  # that was another key


@pytest.mark.parametrize("answer, said", [
    ((401, "bad " + KEY), "refused the key (401)"), ((429, "slow down"), "because of a limit (429)"), ((404, "x"), "Check the name of the model"),
    ((503, "x"), "had an error (503)"), ((200, "[]"), "not as Anthropic does"), ("no json", "wasn't in the form"),
    (httpx.ReadTimeout("x"), "didn't answer in time"), (httpx.ConnectError("x"), "gateway isn't answering")])
def test_a_test_that_fails_asks_once_and_says_why(here, monkeypatch, answer, said):
    add(here)
    gw = Gateway(monkeypatch, answer, answer, answer)
    got = model_test.run(here, cfg.Config.load(here), "outside")
    assert not got["ok"] and said in got["steps"][-1]["text"] and len(gw.asked) == 1 and KEY not in json.dumps(got)
    assert here.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 1


def test_no_test_without_a_key_that_works_or_over_the_budget(here, monkeypatch, secrets):  # noqa: F811
    add(here)
    gw = Gateway(monkeypatch)
    c = cfg.Config.load(here)
    small = cfg.Config(cfg._deep_merge(c.data, {"analysis": {"outside": {"monthly_token_budget": 10}}}))
    assert "Nothing was sent: it needs about" in model_test.run(here, small, "outside")["steps"][-1]["text"]
    cfg.set_ui_setting(here, "analysis.outside.enabled", False)
    here.commit()
    assert "while that is off" in model_test.run(here, cfg.Config.load(here), "outside")["steps"][-1]["text"]
    with pytest.raises(outbound.NotAllowed):  # switched off since the job began
        outbound.send_test(here, c, LLM(c, here), 0, MESSAGES, SCHEMA)
    cfg.set_ui_setting(here, "analysis.outside.enabled", True)
    (secrets / "sealing.key").unlink()
    assert "can't be read" in model_test.run(here, cfg.Config.load(here), "outside")["steps"][-1]["text"]
    assert gw.asked == []


@pytest.mark.parametrize("key_given", ["no", "yes", None])
def test_the_test_of_the_servers_own_outside_model_always_ends(here, monkeypatch, key_given):
    """Also where the door refuses it, and with the line of .env for a model and no key."""
    monkeypatch.setenv("LLM_OUTSIDE", "openai/some-model")
    gateway(here, key_given, "openai/some-model", routes=False)
    info = {"model_info": {"key_given": key_given}} if key_given else {}
    data = [{"model_name": "outside-reader", "litellm_params": {"model": "openai/some-model"}, **info}]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"data": data}, request=httpx.Request("GET", "http://x")))
    gw = Gateway(monkeypatch, (401, "no key"))
    got = model_test.run(here, cfg.Config.load(here), "outside")
    assert not got["ok"] and "The key was refused." in got["steps"][-1]["text"] and [b["num_retries"] for b in gw.asked] == [0]

    def refuse(error):
        def door(*args, **kwargs):
            raise error
        return door
    for error, said in ((outbound.GateShut("waits for a moment"), "Nothing was sent: it waits for a moment."),
                        (outbound.NotAllowed("nothing is sent now"), "Nothing is sent now.")):
        monkeypatch.setattr(outbound, "send_test", refuse(error))
        got = model_test.run(here, cfg.Config.load(here), "outside")
        assert not got["ok"] and got["steps"][-1]["text"] == said


# ---------------------------------------------------------------- 8. and 9. the models and the page

def test_the_model_is_one_of_a_list_or_another_name(here):
    a = admin(app_of())
    page = text(a, PAGE)
    for p, it in outside_key.PROVIDERS.items():
        assert f"Another model from {it.name}" in page and all(f'value="{p}:{m}"' in page for m in it.models)
    assert f'value="{SONNET}" checked' in page
    for choice, name in (("anthropic:other", ""), ("anthropic:other", "a name"), ("anthropic:not-in-the-list", ""), ("else:x", ""), ("", "")):
        assert "error=" in a.post(PAGE, data=form(choice, name=name)).headers["location"], choice
    assert "msg=Saved" in a.post(PAGE, data=form("openai:other", KEY2, name="some-model.1")).headers["location"]
    here.rollback()
    assert now(here).alias == "outside-openai/some-model.1"
    page = text(a, PAGE)
    assert 'value="openai:other" checked' in page and 'value="some-model.1"' in page
    with pytest.raises(outside_key.Invalid, match="Choose a model"):
        add(here, "elsewhere", model="x")


def test_adding_a_key_switches_nothing_on_and_says_what_is_missing(conn, app, secrets, monkeypatch):  # noqa: F811
    (secrets / "sealing.key").write_text(Fernet.generate_key().decode())
    monkeypatch.delenv("LLM_OUTSIDE", raising=False)
    gateway(conn)
    a = admin(app)
    assert "Add a key" in text(a, "/settings/models")
    before = conn.execute("SELECT key, value FROM settings WHERE source <> 'state' ORDER BY key").fetchall()
    conn.rollback()
    a.post(PAGE, data=form())
    assert conn.execute("SELECT key, value FROM settings WHERE source <> 'state' ORDER BY key").fetchall() == before
    page = text(a, "/settings/models")
    for said, link in (("Sending to an outside model is off.", "/settings/sharing#outside"), ("No job is set to use it.", "/settings/sharing#routes"),
                       ("The privacy checks don't all pass", "/requests/checks")):
        assert said in page and f'href="{link}"' in page


def test_every_page_names_the_provider_in_use(here):
    add(here, "openai")
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here), _job(here))
    outbound.approve_type(here, "topics")
    outbound._log(here, "outside", made(here), None, "preview", True, 5, provider="openai")
    _job(here, "topics", "waiting_gate")
    here.commit()
    a = admin(app_of())
    requests = text(a, "/requests")
    assert "To OpenAI." in requests and "Topics, to OpenAI, until" in requests
    assert '<span class="note-line">OpenAI</span>' in requests
    pid = here.execute("SELECT id FROM outbound_pending").fetchone()[0]
    here.rollback()
    assert "sent to OpenAI, once" in text(a, f"/requests/waiting/{pid}")
    assert "for OpenAI is waiting" in text(a, "/")
    assert "OpenAI" in text(a, "/settings/sharing")
    a.post(PAGE + "/remove")
    assert "the key for the outside model was removed" in text(a, "/requests") and "the key for the outside model was removed" in text(a, "/")


def test_requests_never_names_the_new_provider_beside_an_ok_for_the_old_one(here):
    add(here)
    outbound.approve_type(here, "topics")
    here.commit()
    a = admin(app_of())
    assert "Topics, to Anthropic, until" in text(a, "/requests")
    here.rollback()
    # a change counts at once, also while the gateway hasn't said whether it has a key
    row = "SELECT provider FROM outside_key"
    gateway(here)
    c = cfg.Config.load(here)
    unknown = cfg.get_state(here, models.KEY)
    del next(r for r in unknown["routes"] if r["alias"] == "outside-reader")["key_given"]
    cfg.set_state(here, models.KEY, unknown)
    assert now(here).kind == "unknown"
    outside_key.save(here, c, "openai", "gpt-6.2-sol", KEY2)
    here.commit()
    assert outbound.approved_types(here) == [] and here.execute(row).fetchone()[0] == "openai"
    # and where another model was set on the server, before the worker has seen it
    outbound.approve_type(here, "topics")
    gateway(here, "yes", "mistral/some-model")
    page = text(a, "/requests")
    assert "Topics, to the outside model, until" in page and "to Mistral, until" not in page
    here.rollback()
    outside_key.look(here, cfg.Config.load(here))
    assert outbound.approved_types(here) == []


def test_the_key_page_isnt_kept_by_the_browser(here):
    add(here)
    assert admin(app_of()).get(PAGE).headers["cache-control"] == "no-store"


def test_the_worker_looks_once_a_minute_also_during_a_long_job(here, monkeypatch):
    """In a thread of its own. A look that fails doesn't end it."""
    seen, stop = [], threading.Event()
    monkeypatch.setattr(outside_key, "look", lambda conn, c: seen.append("look"))
    worker._pass("cpu", here, True, False, {"budget_checked": 0, "embedding_checked": time.time()})
    assert seen == ["look"]
    monkeypatch.setattr(models, "record", lambda conn, c: seen.append("record") or (_ for _ in ()).throw(OSError) if len(seen) == 1 else None)
    monkeypatch.setattr(stop, "wait", lambda s: seen.append(s) or (stop.set() if len(seen) > 4 else None))
    worker.watch_gateway(stop)
    assert seen == ["look", "record", 60, "look", 60]
    monkeypatch.setattr(worker.jobs, "claim", lambda *a: None)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    worker._pass("cpu", here, False, False, {"budget_checked": 0, "embedding_checked": time.time()})
    assert len(seen) == 5  # not between two jobs as well


# ---------------------------------------------------------------- 10. the gateway is asked before each try

def ready(conn):
    add(conn)
    outbound.approve_type(conn, "session_summary")
    conn.commit()
    return made(conn)


def test_the_gateway_says_before_each_try_that_its_log_is_quiet(here, monkeypatch):
    """The worker's record says so all the while: what the gateway says now counts."""
    clean, info = ready(here), NOW["data"]
    loud = [{**r, "model_info": {**r["model_info"], "quiet_log": "no"}} for r in info]
    own = [{**r, "model_info": {**r["model_info"], "key_given": "yes"}} if r["model_name"] == "outside-reader" else r for r in info]
    for data, status, why in ((loud, 200, "keeps a key out of its log"), (info[:1], 200, "its log"), (info, 401, "its log"), (info, 500, "its log"),
                              ("odd", 200, "its log"), (own, 200, "the model gateway was changed")):
        says(data, status)
        gw = Gateway(monkeypatch)
        with pytest.raises(outbound.GateShut, match=why):
            send(here, clean)
        here.rollback()
        assert gw.asked == [] and now(here).why == "" and here.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0
    # and one that changes between two tries gets the key once
    for first in ((503, "busy"), "no json"):
        says(info)
        gw = Gateway(monkeypatch, lambda: (says(loud), first)[1])
        with pytest.raises(outbound.GateShut, match="its log"):
            send(here, clean)
        here.rollback()
        assert [b["api_key"] for b in gw.asked] == [KEY]


@pytest.mark.parametrize("error", [httpx.ConnectError("x"), httpx.ReadTimeout("x")])
def test_a_gateway_that_doesnt_answer_gets_no_key_and_the_job_waits(here, monkeypatch, error):
    clean, gw = ready(here), Gateway(monkeypatch)
    says([], error=error)
    with pytest.raises(ModelServerDown) as e:
        send(here, clean)
    assert e.value.gateway and gw.asked == []
    here.rollback()
    got = model_test.run(here, cfg.Config.load(here), "outside")
    assert not got["ok"] and "The model gateway isn't answering." in got["steps"][-1]["text"] and gw.asked == []


def test_the_gateway_is_asked_without_a_lock(here, monkeypatch):
    """Another admin can remove the key while it takes its time, and then nothing is sent."""
    clean, gw = ready(here), Gateway(monkeypatch)

    def meanwhile():
        if NOW["asked"] == 2:  # before the first try
            with db.connect() as other:
                other.execute("SET lock_timeout = '2s'")
                outside_key.remove(other, cfg.Config.load(other))
                other.commit()
    NOW.update(then=meanwhile, asked=0)
    with pytest.raises(outbound.GateShut, match="was removed"):
        send(here, clean)
    assert gw.asked == [] and NOW["asked"] == 2


def test_a_key_that_is_used_since_waits_for_the_gateway_to_be_asked(here):
    add(here)
    with pytest.raises(outbound.GateShut, match="was changed while"):
        outbound._way(here, now(here), False)


def test_the_servers_own_outside_model_needs_no_question(here, monkeypatch):
    gateway(here, "yes")
    outbound.approve_type(here, "session_summary")
    clean = made(here)
    says([], error=httpx.ConnectError("x"))
    Gateway(monkeypatch)
    assert send(here, clean) == {"summary": "fine"} and NOW["asked"] == 0


# ---------------------------------------------------------------- 11. two admins at once

@pytest.mark.parametrize("change", ["provider", "remove"])
@pytest.mark.parametrize("first", ["ok", "change"])
def test_an_ok_and_a_change_at_once_both_end(here, monkeypatch, first, change):
    """The OK on the newest of several requests, which then takes the others of its kind. Whoever comes second waits for the other."""
    from tealeaves.api.pages import requests as page
    add(here)
    for _ in range(5):
        with pytest.raises(outbound.HeldForApproval):
            send(here, made(here))
        here.commit()
    last = here.execute("SELECT max(id) FROM outbound_pending").fetchone()[0]
    here.commit()
    inside, out = threading.Event(), {}

    def slowly(real, mine):
        def it(*args, **kwargs):
            got = real(*args, **kwargs)
            if first == mine and not inside.is_set():  # it holds its locks while the other one begins
                inside.set()
                time.sleep(0.5)
            return got
        return it
    monkeypatch.setattr(page.outside_key, "made_for", slowly(outside_key.made_for, "ok"))
    monkeypatch.setattr(outside_key, "kept", slowly(outside_key.kept, "change"))

    def ok():
        out["ok"] = page._decide(last, "approve_type")

    def other():
        with db.tx() as conn:
            if change == "provider":
                outside_key.save(conn, cfg.Config.load(conn), "openai", "gpt-6.2-sol", KEY2)
            else:
                outside_key.remove(conn, cfg.Config.load(conn))
        out["change"] = "done"

    def run(it, name):
        if name != first:
            inside.wait(5)
        try:
            it()
        except Exception as e:
            out[name] = repr(e)
    both = [threading.Thread(target=run, args=a) for a in ((ok, "ok"), (other, "change"))]
    for t in both:
        t.start()
    for t in both:
        t.join(20)
    assert out["change"] == "done" and out["ok"].startswith("Approved." if first == "ok" else "That request is no longer waiting.")
    assert outbound.approved_types(here) == [] and not here.execute("SELECT 1 FROM outbound_pending WHERE status = 'pending'").fetchone()


def test_requests_that_wait_are_locked_by_id_after_the_key(here, monkeypatch):
    """The OK, a change and the worker's look: each has the key's row before a request, and the requests in one order."""
    import inspect

    from tealeaves.api.pages import requests as page
    for function in (page._decide, outside_key.settle):
        source = inspect.getsource(function)
        assert source.index("FROM outside_key WHERE id = 1 FOR SHARE") < source.index("outbound_pending")
        assert "ORDER BY id FOR UPDATE" in source


def test_two_senders_that_find_another_outside_model_both_end(here, monkeypatch):
    add(here)
    for _ in range(4):
        with pytest.raises(outbound.HeldForApproval):
            send(here, made(here))
        here.commit()
    gateway(here, "yes", "mistral/some-model")
    both, out = threading.Barrier(2), []

    def look():
        try:
            with db.tx() as conn:
                conn.execute("SELECT 1 FROM outside_key WHERE id = 1 FOR SHARE")
                both.wait(5)
                outside_key.settle(conn, cfg.Config.load(conn))
            out.append("ok")
        except Exception as e:
            out.append(repr(e))
    threads = [threading.Thread(target=look) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert out == ["ok", "ok"] and here.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


# ---------------------------------------------------------------- 12. what is said of a request that went

def test_remove_says_where_requests_go_then(here):
    """Only where the gateway has an outside model of its own."""
    add(here)
    a, said = admin(app_of()), "After Remove, requests go to"
    pages = (PAGE, "/settings/models")
    assert not [p for p in pages if said in text(a, p)]
    for given, model, name in (("yes", "mistral/some-model", "Mistral"), (None, SHIPPED, "Anthropic")):
        here.rollback()
        gateway(here, given, model)
        assert [f"{said} {name}, as set on the server." in text(a, p) for p in pages] == [True, True]
    here.rollback()
    cfg.set_state(here, models.KEY, {})
    here.commit()
    assert not [p for p in pages if said in text(a, p)]


def test_models_shows_only_what_the_provider_it_names_did(here, monkeypatch):
    """When it was last used, and why a job failed."""
    ready(here)
    Gateway(monkeypatch)
    role = lambda: next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside")  # noqa: E731
    send(here, made(here))
    assert role().last
    job = _job(here, status="failed")
    here.execute("UPDATE jobs SET last_error = 'invented failure', finished_at = now() + interval '1 minute' WHERE id = %s", (job,))
    outbound._log(here, "outside", made(here), job, "test", False, 5, provider="anthropic")
    assert "invented failure" in role().note
    add(here, "openai")
    assert role().last is None and "invented failure" not in role().note
    add(here, "anthropic")
    here.execute("UPDATE outside_key SET added_at = now() + interval '2 minutes'")
    assert "invented failure" not in role().note  # of the key before this one


def test_a_test_says_nothing_of_a_key_that_came_meanwhile(here, monkeypatch):
    add(here)
    Gateway(monkeypatch, lambda: (add(here, "openai"), {"ok": True})[1])
    got = model_test.run(here, cfg.Config.load(here), "outside")
    assert "Anthropic accepted the key" in got["steps"][-1]["text"] and got["of"].startswith("anthropic:1 ")
    with pytest.raises(outbound.GateShut, match="was changed while"):
        c = cfg.Config.load(here)
        outbound.send_test(here, c, LLM(c, here), 0, MESSAGES, SCHEMA, made="anthropic:1")


