"""A key for another service that speaks the OpenAI API, at an address that an admin typed (#8): how it is kept, that the door asks the
service itself and never the gateway, and the page. test_outside_service.py has the connection. Invented services and keys only.
Needs DATABASE_URL (see conftest.py)."""
import json
import os
import threading
import time
from urllib.parse import quote

import httpx
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from conftest import goes_outside  # noqa: E402, F401
from cryptography.fernet import Fernet  # noqa: E402
from service_server import NAME, PUBLIC, Service, chat, says as says_it  # noqa: E402
from test_cov_outbound import MESSAGES, SCHEMA, _job  # noqa: E402
from test_outside_key import (KEY, KEY2, NOW, PAGE, Gateway, add, app_of, form, gateway, gateway_now, here, made, now, ready, says,  # noqa: E402, F401
                              send, text)
from test_sign_in import admin, app, client, secrets  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg, model_test, models, outside_key, outside_service  # noqa: E402
from tealeaves.analysis import llm_jobs  # noqa: E402
from tealeaves.llm import LLM, ModelServerDown, ModelTooSlow, OddAnswer, PromptTooLong, ServiceFailed  # noqa: E402
from tealeaves.privacy import outbound  # noqa: E402

AT, MODEL, MINE = f"https://{NAME}/v1", "some-maker/a.model-1:free", "an-invented%key-for-tests-EEE5"


@pytest.fixture()
def service(here, tmp_path, monkeypatch):  # noqa: F811
    it = Service(tmp_path, monkeypatch)
    it.gateway = Gateway(monkeypatch)
    yield it
    it.close()
    assert it.gateway.asked == []  # whatever a test does


def join(conn, key=MINE, address=AT, model=MODEL):
    outside_key.save(conn, cfg.Config.load(conn), "service", model, key, address)
    conn.commit()


def approved(conn):
    outbound.approve_type(conn, "session_summary")
    conn.commit()


def typed(**more):
    return form(**{"choice": "service:other", "key": MINE, "address": AT, "theirs": MODEL, **more})


# ---------------------------------------------------------------- what is kept

def test_the_address_and_the_key_are_sealed_together(here, service):
    join(here)
    to = now(here)
    assert (to.kind, to.name, to.model, to.why, to.service) == ("page", NAME, MODEL, "", True)
    row = str(here.execute("SELECT * FROM outside_key").fetchone())
    assert MINE not in row and NAME not in row and outside_key.opened(here) == (MINE, AT)
    sealed = here.execute("SELECT key_enc FROM outside_key").fetchone()[0]
    for change in ("provider = 'openai'", "provider = 'anthropic'", "grant_no = grant_no + 1"):
        here.execute(f"UPDATE outside_key SET {change}")  # nosec: fixed words
        assert outside_key.opened(here) is None and "can't be read" in now(here).why
        here.rollback()
    add(here, "openai")  # and what was sealed for a service is no key for a provider, nor the other way round
    theirs = here.execute("SELECT key_enc FROM outside_key").fetchone()[0]
    here.execute("UPDATE outside_key SET key_enc = %s", (sealed,))
    assert outside_key.read(here) is None
    here.execute("UPDATE outside_key SET key_enc = %s, provider = 'service'", (theirs,))
    assert outside_key.read(here) is None


def test_a_version_from_before_cant_read_it(here, service, secrets):  # noqa: F811
    """It knows two providers, and takes what is under "key" for whichever the row names."""
    join(here)
    held = json.loads(Fernet((secrets / "sealing.key").read_bytes()).decrypt(here.execute("SELECT key_enc FROM outside_key").fetchone()[0].encode()))
    assert "key" not in held and held["provider"] not in outside_key.PROVIDERS


def test_another_address_is_another_provider(here, service):
    join(here)
    for other in (AT + "/other", f"https://{NAME}:8443/v1", "https://other.example.com/v1"):
        with pytest.raises(outside_key.Invalid, match="Enter the key from "):
            join(here, key="", address=other)
        here.rollback()
        approved(here)
        was = now(here).mark
        join(here, address=other)
        assert now(here).mark != was and outbound.approved_types(here) == []
        join(here)
    approved(here)
    was = now(here).mark
    join(here, key="", model="another-model")
    join(here, key=MINE + "2", address=AT + "/")
    assert now(here).mark == was and outbound.approved_types(here) == ["session_summary"] and outside_key.opened(here) == (MINE + "2", AT)
    add(here, "openai")
    assert outbound.approved_types(here) == [] and not now(here).service


@pytest.mark.parametrize("address, found, why", [
    ("https://192.168.1.5/v1", None, "LLM_READER"), (AT, ["192.168.1.5"], "LLM_READER"), (AT, [PUBLIC, "fd00::1"], "LLM_READER"), (AT, [], "can't be looked up"),
    ("http://api.example.com", None, "https://"), ("", None, "https://")])
def test_an_address_is_checked_when_it_is_saved(here, service, address, found, why):
    service.found = [PUBLIC] if found is None else found
    with pytest.raises(outside_key.Invalid, match=why):
        join(here, address=address)
    here.rollback()
    assert outside_key.kept(here) is None and service.connected == []


def test_what_else_isnt_kept(here, service, monkeypatch):
    for model in ("", "a model", "-x", "a" * 101):
        with pytest.raises(outside_key.Invalid, match="model's name"):
            join(here, model=model)
    gateway(here, given=None)
    with pytest.raises(outside_key.Invalid, match="hasn't said yet"):
        join(here)
    gateway(here, given="yes")
    with pytest.raises(outside_key.Invalid, match="server's environment"):
        join(here)
    gateway(here)
    join(here)
    monkeypatch.setattr(outside_service, "parse", lambda typed: (_ for _ in ()).throw(outside_service.BadAddress("x")))  # by later rules
    assert outside_key.service(here) is None and "can't be read" in now(here).why


# ---------------------------------------------------------------- the door

def test_the_door_asks_the_service_itself(here, service):
    join(here)
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here))
    here.commit()
    assert service.connected == []
    approved(here)
    NOW["asked"] = 0
    assert send(here, made(here)) == {"summary": "fine"}
    ((headers, body),) = service.asked
    assert headers["authorization"] == f"Bearer {MINE}" and headers["host"] == NAME
    assert body["model"] == MODEL and set(body) == {"model", "messages", "temperature", "response_format"}
    assert NOW["asked"] == 0 and len(service.looked_up) == 2  # when it was saved, and for this request
    assert here.execute("SELECT provider FROM outbound_log").fetchall() == [(NAME,)]
    assert here.execute("SELECT route, model, prompt_tokens FROM llm_usage").fetchall() == [("outside", "outside-service/" + MODEL, 10)]


def test_env_wins_over_a_service(here, service, monkeypatch):
    join(here)
    approved(here)
    clean = made(here)
    gateway(here, given=None)
    assert now(here).kind == "unknown" and now(here).name == NAME
    with pytest.raises(outbound.GateShut, match="hasn't said"):
        send(here, clean)
    here.rollback()
    gateway(here, given="yes")
    with pytest.raises(outbound.GateShut, match="was changed"):
        send(here, clean)
    assert service.connected == []


def test_a_name_that_leads_home_later_gets_nothing(here, service):
    join(here)
    approved(here)
    service.found = ["10.0.0.5"]
    with pytest.raises(ServiceFailed, match="nothing was sent, because .* isn't public"):
        send(here, made(here))
    assert service.connected == []


@pytest.mark.parametrize("change", ["remove", "another"])
def test_a_change_before_the_second_question_stops_it(here, service, change):
    from tealeaves import db
    join(here)
    approved(here)

    def answer(s):
        with db.connect() as other:
            c = cfg.Config.load(other)
            if change == "remove":
                outside_key.remove(other, c)
            else:
                outside_key.save(other, c, "service", MODEL, MINE, "https://other.example.com/v1")
            other.commit()
        s.sendall(chat("no json"))
    service.answers = [answer]
    with pytest.raises(outbound.GateShut):
        send(here, made(here))
    assert len(service.asked) == 1


@pytest.mark.parametrize("answer, error, said", [
    (says_it({"error": f"no: {MINE}"}, 401), ServiceFailed, "refused the key (service said 401)"), (says_it(b"SECRET", 503), ServiceFailed, "(service said 503)"),
    (says_it(b"SECRET context length 9999", 400), PromptTooLong, "longer than the model's window, so the service refused it"),
    (says_it({}, 307, [("Location", "https://SECRET.example.com")]), ServiceFailed, f"{NAME} sent the request on"),
    (says_it([]), OddAnswer, ""), (says_it(b"[" * 200_000), OddAnswer, ""), (says_it(b"SECRET"), OddAnswer, ""), (says_it({"choices": [{"message": {"content": 5}}]}), OddAnswer, "")])
def test_an_error_is_asked_once_and_told_in_our_words(here, service, answer, error, said):
    join(here)
    approved(here)
    service.answers = [answer] * 3
    with pytest.raises(error) as e:
        send(here, made(here))
    assert said in str(e.value) and "SECRET" not in str(e.value) and "9999" not in str(e.value) and MINE[:8] not in str(e.value) and len(service.asked) == 1


def test_a_service_that_is_too_slow(here, service):
    join(here)
    approved(here)
    c, service.answers = cfg.Config.load(here), [lambda s: threading.Event().wait(1)]  # the gateway of the tests takes time.sleep away
    llm = LLM(c, here)
    llm.timeout = 0.3
    with pytest.raises(ModelTooSlow, match="in time"):
        outbound.send_to_outside(here, c, llm, _job(here), "session_summary", made(here), MESSAGES, SCHEMA, [])
    assert len(service.asked) == 1


def test_the_key_is_taken_out_and_odd_answers_end(here, service):
    join(here)
    approved(here)
    service.answers = [chat({"summary": f"it is {MINE} {quote(MINE, safe='')}"})]
    assert send(here, made(here)) == {"summary": "it is [key] [key]"}
    for odd in ('{"summary": ' + "[" * 100_000, '{"summary": ' + "9" * 5000 + "}"):
        service.answers = [chat(odd)] * 2
        with pytest.raises(Exception, match="output did not match schema"):
            send(here, made(here))


def test_a_service_that_doesnt_count_still_fills_the_budget(here, service):
    join(here)
    approved(here)
    service.answers = [chat({"summary": "fine"}, usage=False)]
    send(here, made(here))
    first = outbound.month_tokens(here)
    service.answers = [says_it({"choices": [], "usage": {"prompt_tokens": 0}})]
    with pytest.raises(OddAnswer):
        send(here, made(here))
    service.answers = [says_it(b"no json")]
    with pytest.raises(OddAnswer):
        send(here, made(here))
    assert first > 10 and outbound.month_tokens(here) > 2 * first - 50


def test_what_a_job_says_of_it():
    assert llm_jobs._kind(ServiceFailed("x", status=500)) == "the outside service answered 500"
    assert llm_jobs._kind(ServiceFailed("x")) == "the model gave no usable answer"


# ---------------------------------------------------------------- the test, and the pages

def test_the_test_sends_one_invented_sentence(here, service):
    join(here)
    service.answers = [chat({"ok": True})]
    got = model_test.run(here, cfg.Config.load(here), "outside")
    assert got["ok"] and f"{NAME} accepted the key" in got["steps"][-1]["text"]
    ((_, body),) = service.asked
    assert model_test.SAID in body["messages"][0]["content"] and len(body["messages"]) == 1
    role = next(r for r in models.roles(here, cfg.Config.load(here)) if r.id == "outside")
    assert role.where == f"{NAME}, with the key added in Settings" and role.last
    for answer, said in ((says_it({}, 302), f"{NAME} sent the request on to another address, which isn't followed."), (says_it({}, 401), f"{NAME} refused the key (401)"),
                         (lambda s: None, f"{NAME} ended the connection"), (says_it({}, 500), "had an error (500)")):
        service.asked.clear()
        service.answers = [answer] * 3
        got = model_test.run(here, cfg.Config.load(here), "outside")
        assert not got["ok"] and said in got["steps"][-1]["text"] and len(service.asked) == 1
    service.found = ["127.0.0.1"]
    assert "Nothing was sent, because" in model_test.run(here, cfg.Config.load(here), "outside")["steps"][-1]["text"]


def test_the_page(here, service, secrets):  # noqa: F811
    a = admin(app_of())
    assert "Another service" in text(a, PAGE)
    for wrong, said in (({"password": "no"}, "password"), ({"address": "https://192.168.1.5/v1"}, "LLM_READER"), ({"key": ""}, "Enter+the+key+from+api.example.com"),
                        ({"theirs": ""}, "model%27s+name"), ({"theirs": MINE}, "Choose+a+model"), ({"theirs": "sk-x"}, "sk-"), ({"address": AT + "/" + "k" * 20, "key": "k" * 20}, "Choose+a+model"),
                        ({"choice": "openai:gpt-6.2-sol"}, "choose+Another+service")):
        to = a.post(PAGE, data=typed(**wrong)).headers["location"]
        assert said in to and "error=" in to and MINE not in to and "k" * 20 not in to, wrong
    here.rollback()
    assert outside_key.kept(here) is None
    to = a.post(PAGE, data=typed(password="no")).headers["location"]  # what was typed stays in the form
    page = text(a, to)
    assert f'value="{AT}"' in page and f'value="{MODEL}"' in page and 'value="service:other" checked' in page
    assert "address=&" in a.post(PAGE, data=typed(password="no", address=AT + "/" + "k" * 20)).headers["location"]
    assert "address=http%3A" not in a.get(PAGE + "?choice=service:other&address=javascript:x").text
    to = a.post(PAGE, data=typed()).headers["location"]
    assert f"Saved.+{NAME}+is+the+outside+model" in to
    assert f"Saved+for+{NAME}" in a.post(PAGE, data=typed(key="")).headers["location"]
    page = text(a, PAGE)
    assert f"{NAME}, {MODEL}. Key ending in <code>EEE5</code>" in page and f'value="{AT}"' in page and 'value="service:other" checked' in page
    assert f"{NAME}, {MODEL}" in text(a, "/settings/models") and MINE not in page
    assert "asks+for+your+OK+again" in a.post(PAGE, data=typed(address=AT + "/b")).headers["location"]
    assert "msg=Saved" in a.post(PAGE, data=form("openai:gpt-6.2-sol", KEY2, address=AT + "/b")).headers["location"]  # as the form still has it
    a.post(PAGE, data=typed())
    (secrets / "sealing.key").unlink()
    page = text(a, PAGE)
    assert "Another service, " + MODEL in page and "can't be read any more" in page
    assert "removed" in a.post(PAGE + "/remove").headers["location"]


def test_the_pages_name_its_host(here, service):
    join(here)
    with pytest.raises(outbound.HeldForApproval):
        send(here, made(here))
    here.commit()
    a = admin(app_of())
    page = text(a, "/requests")
    assert NAME in page and "OpenAI" not in page and "Anthropic" not in page
    approved(here)
    send(here, made(here), _job(here))
    here.commit()
    assert NAME in text(a, "/requests/sent") or NAME in text(a, "/requests")


# ---------------------------------------------------------------- the gateway's own answer, for the two providers

@pytest.mark.parametrize("data", [
    [{"model_name": ["x"], "litellm_params": {"model": "x"}}], [{"model_name": "outside-reader", "litellm_params": {"model": ["x"]}}],
    [{"model_name": "outside-reader", "litellm_params": {"model": "x", "api_base": 5}}], [{"model_name": {}, "litellm_params": {"model": 5, "api_base": ["x"]}}],
    [{"model_name": "x", "litellm_params": {"model": "x", "api_base": "http://[x"}}]])
def test_a_malformed_answer_of_the_gateway_makes_the_request_wait(here, monkeypatch, data):
    clean, gw = ready(here), Gateway(monkeypatch)
    for listed in (data, NOW["data"] + data):
        says(listed)
        try:
            send(here, clean)
        except outbound.GateShut:
            here.rollback()
        else:  # one that says all that is asked, with another entry that is odd
            assert listed is not data and [b["api_key"] for b in gw.asked] == [KEY]


def test_the_gateway_has_its_time_for_the_whole_answer(here, monkeypatch):
    clean, gw = ready(here), Gateway(monkeypatch)
    monkeypatch.setattr("tealeaves.llm.ROUTES_TIMEOUT", 0.2)
    over = threading.Event()
    NOW["then"] = lambda: over.wait(3)  # as one whose every pause is short enough
    t0 = time.monotonic()
    with pytest.raises(ModelServerDown, match="isn't answering") as e:
        send(here, clean)
    over.set()
    assert e.value.gateway and time.monotonic() - t0 < 2 and gw.asked == []
    assert isinstance(e.value.__cause__, (TimeoutError, httpx.TransportError))
