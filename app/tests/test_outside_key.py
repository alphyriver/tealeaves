"""A key for an outside model that an admin adds in Settings (#8): who may, how it is kept, where it goes, and that an OK and a
request for one provider never count for the other. Invented providers' answers and keys only. Needs DATABASE_URL (see conftest.py)."""
import ast
import json
import logging
import os
import time
from html import unescape
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from conftest import goes_outside  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from test_cov_outbound import MESSAGES, SCHEMA, _clean, _job  # noqa: E402
from test_sign_in import PASSWORD, admin, app, client, oidc_sign_in, provider, secrets, set_up_oidc  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg, model_test, models, outside_key, recovery, runs, worker  # noqa: E402
from tealeaves.llm import LLM, LLMError  # noqa: E402
from tealeaves.privacy import outbound  # noqa: E402

KEY, KEY2 = "invented/key+one$for-tests-AAA1", "another%invented-key-tests-BBB2"
PAGE = "/settings/models/outside-key"
SONNET, GPT = "anthropic:claude-sonnet-5-6", "openai:gpt-6.2-sol"
SHIPPED = models.LINES["outside-reader"][1]


def gateway(conn, given="no", model=SHIPPED, routes=True, **more):
    """What the worker recorded of the model gateway."""
    rows = [{"alias": "outside-reader", "model": model, "place": "outside", "at": "", **({"key_given": given} if given else {}), **more}]
    if routes:
        rows += [{"alias": f"outside-{p}/*", "model": f"{p}/*", "place": "outside", "at": ""} for p in outside_key.PROVIDERS]
    cfg.set_state(conn, models.KEY, {"routes": rows, "server": "", "at": time.time()})
    conn.commit()


@pytest.fixture()
def here(conn, app, secrets, gate_open, monkeypatch):  # noqa: F811
    (secrets / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.delenv("LLM_OUTSIDE", raising=False)
    gateway(conn)
    goes_outside(conn, "session_summary")
    conn.commit()
    return conn


def add(conn, provider="anthropic", key=KEY, model=""):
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
    a.post(PAGE, data=form(key=KEY2, password="no"))
    here.rollback()
    assert outside_key.read(here) == KEY
    a.post(PAGE, data=form(key=KEY2))
    here.rollback()
    assert outside_key.read(here) == KEY2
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
    r = a.post(PAGE, data=form(GPT, "sk-ant-" + KEY))  # refused: it is under the other provider
    assert "looks+like+a+key+from+Anthropic" in r.headers["location"] and "sk-ant" not in r.headers["location"]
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


@pytest.mark.parametrize("session_key", [None, "not a key", Fernet.generate_key().decode()])
def test_a_key_that_cant_be_read_again_sends_nothing(here, secrets, monkeypatch, session_key):  # noqa: F811
    add(here)
    gw, clean = Gateway(monkeypatch), made(here)
    outbound.approve_type(here, "session_summary")
    (secrets / "session.key").unlink()
    assert now(here).why and outside_key.read(here) is None
    if session_key:
        (secrets / "session.key").write_text(session_key)
    with pytest.raises(outbound.GateShut, match="can't be read"):
        send(here, clean)
    here.rollback()
    outside_key.look(here, cfg.Config.load(here))
    here.commit()
    assert gw.asked == [] and cfg.get_state(here, outside_key.UNREAD) is True
    role = next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside")
    assert role.state == "failing" and "can't be read" in role.note
    if session_key != "not a key":
        return
    with pytest.raises(outside_key.Invalid, match="no session.key"):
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
    item = next(i for i in recovery.items(here, cfg.Config.load(here)) if "the key for an outside model" in i.text)
    assert item.key == "session.key"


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
    assert [b["model"] for b in gw.asked] == ["outside-reader"] and not [b for b in gw.asked if {"api_key", "num_retries"} & {*b}]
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
        assert asked["disable_fallbacks"] is True
        assert here.execute("SELECT provider FROM outbound_log ORDER BY id DESC LIMIT 1").fetchone()[0] == provider
        assert here.execute("SELECT route, model FROM llm_usage ORDER BY id DESC LIMIT 1").fetchone() == ("outside", asked["model"])


def test_without_a_key_the_gateway_isnt_asked(here, monkeypatch):
    gw, job = Gateway(monkeypatch), _job(here, status="waiting_gate")
    here.commit()
    assert now(here).kind == "none"
    outbound.approve_type(here, "session_summary")
    with pytest.raises(outbound.GateShut, match="no key for an outside model"):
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


def test_no_other_call_reaches_an_outside_route(here, monkeypatch):
    add(here)
    gw, c = Gateway(monkeypatch), cfg.Config.load(here)
    llm = LLM(c, here)
    for alias in ("outside-reader", "outside-anthropic/claude-sonnet-5-6", "outside-openai/x"):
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
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "read" \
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
        assert by["outside-reader"]["model_info"] == {"key_given": "os.environ/OUTSIDE_KEY_GIVEN"}
        assert it["litellm_settings"]["callbacks"] == ["quiet_errors.handler"]
    quiet = (root / "app/litellm/quiet_errors.py").read_text()
    assert docker["configs"]["quiet_errors"]["content"].replace("$$", "$") == quiet


def test_the_record_of_the_gateway_has_one_row_for_each_route(here, monkeypatch):
    def rows(*more):
        data = [{"model_name": f"outside-openai/{m}", "litellm_params": {"model": f"openai/{m}"}} for m in ("a", "b")] + list(more) + [
            {"model_name": "outside-anthropic/*", "litellm_params": {"model": "anthropic/*"}},
            {"model_name": "outside-reader", "litellm_params": {"model": SHIPPED}, "model_info": {"key_given": "no"}}]
        monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"data": data}, request=httpx.Request("GET", "http://x")))
        c = cfg.Config.load(here)
        got = models.described(c, runs.read_routes(c))
        cfg.set_state(here, models.KEY, {"routes": got, "server": "", "at": time.time()})
        return got
    assert [r["alias"] for r in rows()] == ["outside-anthropic/*", "outside-openai/*", "outside-reader"]
    assert rows()[2]["key_given"] == "no" and outside_key.routes_there(here)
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
    add(here, key=KEY2)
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
                      (lambda: outside_key.remove(here, cfg.Config.load(here)), "no key for")):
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
    gw = Gateway(monkeypatch, busy(lambda: add(here, "openai", KEY)))
    send(here, made(here))
    assert [b["api_key"] for b in gw.asked] == [KEY2, KEY]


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
    add(here, key=KEY2)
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
    (secrets / "session.key").unlink()
    assert "can't be read" in model_test.run(here, cfg.Config.load(here), "outside")["steps"][-1]["text"]
    assert gw.asked == []


# ---------------------------------------------------------------- 8. and 9. the models and the page

def test_the_model_is_one_of_a_list_or_another_name(here):
    a = admin(app_of())
    page = text(a, PAGE)
    for p, it in outside_key.PROVIDERS.items():
        assert f"Another model from {it.name}" in page and all(f'value="{p}:{m}"' in page for m in it.models)
    assert f'value="{SONNET}" checked' in page
    for choice, name in (("anthropic:other", ""), ("anthropic:other", "a name"), ("anthropic:not-in-the-list", ""), ("else:x", ""), ("", "")):
        assert "error=" in a.post(PAGE, data=form(choice, name=name)).headers["location"], choice
    assert "msg=Saved" in a.post(PAGE, data=form("openai:other", name="some-model.1")).headers["location"]
    here.rollback()
    assert now(here).alias == "outside-openai/some-model.1"
    page = text(a, PAGE)
    assert 'value="openai:other" checked' in page and 'value="some-model.1"' in page
    with pytest.raises(outside_key.Invalid, match="Choose a model"):
        add(here, "elsewhere", model="x")


def test_adding_a_key_switches_nothing_on_and_says_what_is_missing(conn, app, monkeypatch):  # noqa: F811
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
    assert "To the outside model (OpenAI)." in requests and "Topics, to the outside model (OpenAI), until" in requests
    assert '<span class="note-line">OpenAI</span>' in requests
    pid = here.execute("SELECT id FROM outbound_pending").fetchone()[0]
    here.rollback()
    assert "sent to the outside model (OpenAI), once" in text(a, f"/requests/waiting/{pid}")
    assert "for the outside model (OpenAI) is waiting" in text(a, "/")
    assert "Outside model (OpenAI)" in text(a, "/settings/sharing")
    a.post(PAGE + "/remove")
    assert "no key for an outside model is set" in text(a, "/requests") and "no key for an outside model is set" in text(a, "/")


def test_the_worker_looks_once_a_minute(here, monkeypatch):
    seen = []
    monkeypatch.setattr(outside_key, "look", lambda conn, c: seen.append(1))
    worker._pass("cpu", here, True, False, {"budget_checked": 0, "embedding_checked": time.time()})
    assert seen == [1]


