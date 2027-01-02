"""Models that read names must be on your network (#408): the embedding model, model-bakeoff's and slots-check's
models, and the model server's token counter. Every request the app makes is recorded here in place of being sent, so
each test can say what left: with a model at an outside address, or one the gateway doesn't place, nothing that holds
a word of the chats. Invented names only. The database tests need DATABASE_URL (see conftest.py).
"""
import html
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from test_cov_llm_jobs import _cfg, _ctx, _seed, _summarise, needs_db

from tealeaves import config as cfg
from tealeaves import llm as llm_mod
from tealeaves import runs
from tealeaves.privacy import gate, outbound

pytestmark = pytest.mark.real_reader_place
HOME, AWAY = "http://192.168.1.20:8080/v1", "https://8.8.8.8/v1"
SECRET = "Wilhelmina Quaresma"  # an invented name in every text that must stay here


class Wire:
    """What the app puts on the network, answered as the model gateway and a model server would. happens(path) is called
    before each answer: it can change what is so, or give or raise an answer of its own."""

    def __init__(self, embed=HOME, reader=HOME, alt=HOME):
        self.sent, self.at = [], {"local-embed": embed, "local-reader": reader, "local-reader-alt": alt}
        self.happens = lambda path: None
        self.info = None  # an answer of its own to /model/info: a response, or an exception to raise

    def __call__(self, request):
        body = request.content.decode()
        self.sent.append((request.method, str(request.url), body))
        path = request.url.path
        if (own := self.happens(path)) is not None:
            return own
        if path == "/model/info":
            if isinstance(self.info, Exception):
                raise self.info
            if self.info is not None:
                return self.info
            return httpx.Response(200, json={"data": [
                {"model_name": alias, "litellm_params": {"model": f"openai/{alias}", "api_base": base}}
                for alias, base in self.at.items() if base]})
        if path == "/v1/embeddings":
            n = len(json.loads(body)["input"])
            return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0] + [0.0] * 1023}
                                                      for i in range(n)]})
        if path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
                {"summary": "they talked", "mood": "warm", "topics": [], "disagreement": False,
                 "counts": {f"{k}_{who}": 0 for k in ("self_disclosure", "follow_up_questions") for who in ("me", "them")}})}}]})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        return httpx.Response(404)

    def bodies(self):
        return "\n".join(body for _method, _url, body in self.sent)

    def prompts(self):
        return [body for _method, url, body in self.sent if url.endswith("/chat/completions")]

    def paths(self):
        return {httpx.URL(url).path for _method, url, _body in self.sent}


@pytest.fixture()
def wire(monkeypatch, tmp_path):
    w = Wire()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: (request.read(), w(request))[1])
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:4000/v1")
    (tmp_path / "litellm_master_key").write_text("k")
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    return w


@pytest.fixture()
def no_waits(monkeypatch):
    """The model client's waits between tries, noted in place of waited for. Only its own: a run also waits for commands."""
    waits = []
    monkeypatch.setattr(llm_mod, "time", SimpleNamespace(sleep=waits.append, monotonic=time.monotonic))
    return waits


REFUSED = [("outside", {"local-embed": AWAY}, "runs at an address outside your network"),
           ("no address given", {"local-embed": ""}, "doesn't say where the model local-embed runs"),
           ("no such name here", {"local-embed": "http://embedder.internal:8080/v1"}, "can't be looked up from here")]


# ---------------------------------------------------------------- the client

def test_text_is_embedded_on_your_network_and_the_place_is_asked_each_time(wire):
    client = llm_mod.LLM(_cfg())
    assert len(client.embed([SECRET, "b"])) == 2
    wire.at["local-embed"] = AWAY  # moved meanwhile: the next call already keeps the text here
    wire.sent.clear()
    with pytest.raises(llm_mod.NotOnYourNetwork, match="nothing was sent, because the model local-embed runs at an "
                                                       "address outside your network"):
        client.embed([SECRET])
    assert wire.paths() == {"/model/info"} and SECRET not in wire.bodies()


@pytest.mark.parametrize("answer, error, says", [
    (httpx.Response(200, json={"data": []}), llm_mod.NotOnYourNetwork, "doesn't say where"),
    (httpx.Response(200, json=["odd"]), llm_mod.NotOnYourNetwork, "doesn't say where"),
    (httpx.Response(200, text="not json"), llm_mod.NotOnYourNetwork, "doesn't say where"),
    (httpx.Response(401), llm_mod.NotOnYourNetwork, "doesn't say where"),
    (httpx.Response(404), llm_mod.NotOnYourNetwork, "doesn't say where"),
    (httpx.Response(503), llm_mod.ModelServerDown, "isn't answering \\(503\\)"),
    (httpx.Response(408), llm_mod.ModelServerDown, "isn't answering \\(408\\)"),
    (httpx.Response(429), llm_mod.ModelServerDown, "isn't answering \\(429\\)"),
    (httpx.ConnectError("no"), llm_mod.ModelServerDown, "isn't answering: ConnectError"),
])
def test_nothing_is_embedded_while_the_place_isnt_known(wire, answer, error, says):
    wire.info = answer
    with pytest.raises(error, match=says) as e:
        llm_mod.LLM(_cfg()).embed([SECRET])
    assert type(e.value) is error and wire.paths() == {"/model/info"} and SECRET not in wire.bodies()


def test_an_address_that_cant_be_looked_up_now_waits_and_one_that_is_none_doesnt(wire):
    """The first may be a container that is being replaced; the second is a typing mistake."""
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    with pytest.raises(llm_mod.PlaceUnknown, match="nothing was sent, because the address of the model local-embed can't be "
                                                   "looked up from here"):
        llm_mod.LLM(_cfg()).embed([SECRET])
    wire.at |= {"local-embed": "http://[fd00::5:8080/v1", "local-reader": "http://[fd00::5:8080/v1"}
    with pytest.raises(llm_mod.NotOnYourNetwork, match="doesn't say where"):
        llm_mod.LLM(_cfg()).embed([SECRET])
    assert SECRET not in wire.bodies() and gate.reader_place(_cfg()) == "outside"


def test_the_gateway_is_told_never_to_fall_back_to_another_model(wire):
    """LiteLLM's fallbacks would pass the text on to a model that nobody checked, when the one on the network is down."""
    client = llm_mod.LLM(_cfg())
    client.embed([SECRET])
    client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}], with_names=False, gate=outbound.GATE)
    asked = [json.loads(body) for method, _url, body in wire.sent if method == "POST"]
    assert [a.get("disable_fallbacks") for a in asked] == [True, True, True]


@pytest.mark.parametrize("answers, refused", [
    (["198.18.0.42"], True), (["fc00::2a"], True), (["198.18.0.42", "192.168.1.20"], True), (["192.168.1.20"], False)])
def test_a_proxy_tools_fake_address_isnt_your_network(wire, monkeypatch, answers, refused):
    """In "fake IP" mode every public name resolves to an address from a range that Python calls private (#467)."""
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda host, *a, **kw: [(2, 1, 6, "", (ip, 0)) for ip in answers])
    wire.at |= {"local-embed": "https://api.example.com/v1", "local-reader": "https://api.example.com/v1"}
    gate._forget_place()
    client = llm_mod.LLM(_cfg())
    if refused:
        with pytest.raises(llm_mod.NotOnYourNetwork, match="outside your network"):
            client.embed([SECRET])
        assert SECRET not in wire.bodies() and gate.reader_place(_cfg()) == "outside"
    else:
        assert len(client.embed([SECRET])) == 1
    gate._forget_place()


def test_an_ollama_model_whose_address_a_credential_may_hold_gets_nothing(wire):
    def answer(**params):
        wire.info = httpx.Response(200, json={"data": [
            {"model_name": "local-embed", "litellm_params": {"model": "ollama/bge-m3", **params}}]})
    for own in ({}, {"api_base": HOME}):  # a base_url in the credential goes before the model's own api_base
        answer(litellm_credential_name="my-server", **own)
        with pytest.raises(llm_mod.NotOnYourNetwork, match="doesn't say where the model local-embed runs"):
            llm_mod.LLM(_cfg()).embed([SECRET])
    for away in ({"api_base": HOME, "base_url": AWAY}, {"custom_llm_provider": "openai"}, {"use_litellm_proxy": True}):
        answer(**away)
        with pytest.raises(llm_mod.NotOnYourNetwork, match="outside your network"):
            llm_mod.LLM(_cfg()).embed([SECRET])
    assert SECRET not in wire.bodies()
    for known in ({}, {"api_base": HOME}):
        answer(**known)
        assert len(llm_mod.LLM(_cfg()).embed([SECRET])) == 1


def test_an_alias_with_two_places_counts_as_outside(wire):
    wire.info = httpx.Response(200, json={"data": [
        {"model_name": "local-embed", "litellm_params": {"model": "openai/e", "api_base": base}}
        for base in (HOME, AWAY)]})
    with pytest.raises(llm_mod.NotOnYourNetwork, match="outside your network"):
        llm_mod.LLM(_cfg()).embed([SECRET])
    assert SECRET not in wire.bodies()


def test_a_gateway_outside_your_network_makes_every_model_outside(wire, monkeypatch):
    """What a model reads goes through the gateway first, wherever it sends it on to."""
    monkeypatch.setenv("LLM_BASE_URL", AWAY)
    with pytest.raises(llm_mod.NotOnYourNetwork, match="the model gateway, which passes text on to the model local-embed, "
                                                       "is at an address outside your network"):
        llm_mod.LLM(_cfg()).embed([SECRET])
    assert gate.reader_outside(_cfg()) and wire.sent == []  # not even asked
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:4000/v1")
    gate._forget_place()
    assert gate.reader_place(_cfg()) == "lan"


def test_a_gateway_whose_own_address_cant_be_looked_up_gets_no_names(wire, monkeypatch):
    """Behind a proxy the name may never resolve here, and a request still goes through: the gateway then says that the
    model is on the network, and nobody knows whose network the text crosses to get there."""
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.internal:4000/v1")
    with pytest.raises(llm_mod.PlaceUnknown, match="the address of the model gateway, which passes text on to the "
                                                       "model local-embed, can't be looked up from here"):
        llm_mod.LLM(_cfg()).embed([SECRET])
    assert wire.paths() == {"/model/info"} and SECRET not in wire.bodies()
    gate._forget_place()
    assert gate.reader_place(_cfg()) == "unknown"
    gate._forget_place()


@needs_db
def test_the_record_for_the_pages_says_so_too(conn, wire, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.internal:4000/v1")
    assert gate.record_place(conn, _cfg()) == "unknown" and gate.record_embedding(conn, _cfg()) == "gateway_unknown"
    assert gate.embedding_refused(conn, _cfg()) == "gateway_unknown"
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:4000/v1")
    assert gate.record_place(conn, _cfg()) == "lan" and gate.record_embedding(conn, _cfg()) == "lan"


@needs_db
def test_your_own_model_reads_stand_ins_behind_a_gateway_outside_your_network(conn, wire, monkeypatch):
    from tealeaves import worker
    from tealeaves.analysis import llm_jobs
    monkeypatch.setenv("LLM_BASE_URL", AWAY)
    chat_id, pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    llm_jobs.job_session_summary(_llm_ctx(conn), {"chat_id": chat_id})
    assert "/v1/chat/completions" in wire.paths() and "Person_" in wire.bodies() and SECRET not in wire.bodies()
    worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
    assert gate.embedding_refused(conn, _cfg()) == "gateway"
    assert cfg.get_state(conn, gate.PLACE_KEY)["place"] == "outside"
    from tealeaves import models
    roles = {r.id: r for r in models.roles(conn, _cfg())}
    assert "The model gateway is at an address outside your network. It reads stand-ins only" in roles["reader"].note
    assert "The model gateway is at an address outside your network, so nothing is sent" in roles["embeddings"].note
    assert roles["embeddings"].state == "failing" and roles["embeddings"].where == roles["reader"].where == \
        "Outside your network, through the model gateway"


@needs_db
@pytest.mark.parametrize("params", [
    {"model": "ollama_chat/x", "litellm_credential_name": "my-server"},
    {"model": "openai/x", "api_base": HOME, "fallbacks": [{"model": "openai/y", "api_base": AWAY}]}])
def test_your_own_model_reads_stand_ins_when_its_text_may_go_elsewhere(conn, wire, params):
    from tealeaves.analysis import llm_jobs
    wire.info = httpx.Response(200, json={"data": [{"model_name": "local-reader", "litellm_params": params}]})
    chat_id, pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    llm_jobs.job_session_summary(_llm_ctx(conn), {"chat_id": chat_id})
    assert "/v1/chat/completions" in wire.paths() and "Person_" in wire.bodies() and SECRET not in wire.bodies()


def _served_at(url):
    return _cfg(llm__model_server={"kind": "openai", "url": url, "ids": {}})


def test_each_model_goes_by_its_own_address(wire, monkeypatch):
    """With an address for each model (#397), one that is at home says nothing about the others."""
    monkeypatch.setenv("READER_API_BASE", HOME)
    monkeypatch.setenv("READER_MODEL", "openai/reader")
    wire.at["local-embed"] = AWAY
    client = llm_mod.LLM(_cfg())
    assert gate.reader_place(_cfg()) == "lan" and client.count_tokens(SECRET) == 3
    wire.sent.clear()
    with pytest.raises(llm_mod.NotOnYourNetwork, match="local-embed runs at an address outside"):
        client.embed([SECRET])
    assert SECRET not in wire.bodies()
    monkeypatch.setenv("READER_API_BASE", AWAY)
    wire.at |= {"local-embed": HOME, "local-reader": AWAY}
    gate._PLACE.clear()   # the reader's place is kept for a moment
    client = llm_mod.LLM(_cfg())
    assert gate.reader_place(_cfg()) == "outside"   # so it reads stand-ins only
    assert client.count_tokens(SECRET) == llm_mod.estimate_tokens(SECRET) and SECRET not in wire.bodies()
    assert client.embed([SECRET]) and SECRET in wire.bodies()


def test_text_is_counted_by_the_model_server_only_on_your_network(wire, monkeypatch):
    here = llm_mod.LLM(_served_at("http://192.168.1.20:8080"))
    assert here.count_tokens(SECRET) == 3 and SECRET in wire.bodies()
    wire.sent.clear()
    away = llm_mod.LLM(_served_at("https://8.8.8.8/v1"))
    assert away.count_tokens(SECRET) == llm_mod.estimate_tokens(SECRET) == away.count_tokens(SECRET)
    assert wire.sent == []
    now = [1000.0]
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: now[0])
    looked, place = [], gate.address_place
    monkeypatch.setattr(gate, "address_place", lambda url: place(url) if "models" not in url else looked.append(url) or "unknown")
    unknown = llm_mod.LLM(_served_at("http://models.internal:8080"))
    assert unknown.count_tokens(SECRET) == llm_mod.estimate_tokens(SECRET) == unknown.count_tokens(SECRET)
    assert len(looked) == 1 and wire.sent == []  # estimated for a minute, then looked up again
    now[0] += llm_mod.TOKENIZE_RETRY_SECONDS
    unknown.count_tokens(SECRET)
    assert len(looked) == 2 and SECRET not in wire.bodies()


@pytest.fixture()
def proxied(wire, monkeypatch):
    """The addresses that were asked past the proxy, and by way of it, with one named in the environment."""
    from tealeaves.privacy import names
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    way = {"straight": [], "by proxy": []}

    def handle(transport, request):
        request.read()
        by = type(transport._pool).__name__ == "HTTPProxy"
        way["by proxy" if by else "straight"].append(request.url.path)
        if request.url.path == "/find":
            return httpx.Response(200, json={"spans": [[]]})
        return wire(request)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return way, lambda url: names.RemoteDetector(url).find([SECRET])


def test_text_for_a_model_on_your_network_goes_past_a_proxy(proxied):
    """A proxy that the environment names may be anywhere, and would read the names in the text (#467)."""
    from tealeaves.privacy import names
    way, find = proxied
    client = llm_mod.LLM(_served_at("http://192.168.1.20:8080"))
    client.embed([SECRET])
    client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    client.count_tokens(SECRET)
    find("http://192.168.1.21:8082")
    with pytest.raises(names.NameModelUnavailable, match="its address can't be looked up"):
        find("http://names.internal:8082")  # one that can't be looked up isn't sent text at all
    assert way["by proxy"] == []
    assert {"/model/info", "/v1/embeddings", "/v1/chat/completions", "/tokenize", "/find"} <= set(way["straight"])


def test_a_gateway_outside_your_network_may_need_the_proxy(proxied, monkeypatch):
    way, _find = proxied
    monkeypatch.setenv("LLM_BASE_URL", "http://8.8.8.8:4000/v1")
    client = llm_mod.LLM(_cfg())
    client.chat(client.local_alias, [{"role": "user", "content": "Person_001"}], with_names=False)
    assert way == {"straight": [], "by proxy": ["/v1/chat/completions"]}


def test_text_with_names_waits_when_only_the_proxy_could_find_the_gateway(proxied, monkeypatch):
    """Also for a moment, as while its container is replaced: the text would hold names by then."""
    way, _find = proxied
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.internal:4000/v1")
    client = llm_mod.LLM(_cfg())
    with pytest.raises(llm_mod.PlaceUnknown, match="nothing was sent, because the address of the model gateway"):
        client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    assert way == {"straight": ["/model/info"], "by proxy": []}  # nor is the gateway's key sent by the proxy
    client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}], with_names=False, gate=outbound.GATE)
    assert way == {"straight": ["/model/info", "/v1/chat/completions"], "by proxy": []}  # a real one isn't found that way


def test_the_gateways_way_can_change_while_it_is_used(proxied, monkeypatch):
    way, _find = proxied
    place = ["lan"]
    monkeypatch.setattr(gate, "gateway_place", lambda c: place[0])
    client = llm_mod.LLM(_cfg())
    for place[0] in ("lan", "outside", "unknown"):
        client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}], with_names=False, gate=outbound.GATE)
    assert way == {"straight": ["/v1/chat/completions"] * 2, "by proxy": ["/v1/chat/completions"]}


@needs_db
def test_a_names_service_outside_your_network_is_sent_nothing(conn, proxied, monkeypatch):
    """The text it would look for names in holds them all (#467)."""
    from tealeaves.privacy import names
    way, find = proxied
    with pytest.raises(names.NameModelUnavailable, match="is outside your network, so nothing is sent to it"):
        find("https://8.8.8.8:8082")
    c = _cfg(anonymiser={"name_model": {"enabled": True, "url": "https://8.8.8.8:8082"}})
    check = next(ch for ch in gate.status(conn, c)["checks"] if ch["key"] == "name_model")
    assert (check["ok"], check["state"]) == (False, "outside")
    assert "the names service is at an address outside your network, so it is sent nothing" in gate.reasons(gate.status(conn, c))
    from tealeaves import __main__ as cli
    with pytest.raises(SystemExit, match="is outside your network, so nothing is sent to it"):
        cli._name_detector(conn, c, "service")
    assert "/find" not in way["straight"] + way["by proxy"]


# What LiteLLM 1.115.1 answers on /model/info when its only route is named "*" and takes any OpenAI model, or any Ollama
# model: a row for each one it knows of that provider, and none for the route. Of a provider without such a list, such as
# hosted_vllm, it gives the route itself.
EXPANDED = {"data": [{"model_name": m, "litellm_params": {"use_in_pass_through": False, "model": f"openai/{m}"}}
                     for m in ("gpt-4o", "gpt-4o-mini-tts", "o3-deep-research-2025-06-26")]}
EXPANDED_OLLAMA = {"data": [{"model_name": "llama2", "litellm_params": {"model": "ollama/llama2"}}]}


def _route(name, model, **params):
    return {"data": [{"model_name": name, "litellm_params": {"model": model, **params}}]}


def _gateway(monkeypatch, *answers):
    """A gateway whose first answer to /model/info is answers[0]; the list that it goes by is returned, to change."""
    says = list(answers)

    def get(url, **kw):
        if says[0] is None:
            raise httpx.ConnectError("refused")
        if isinstance(says[0], int):
            return httpx.Response(says[0], request=httpx.Request("GET", url))
        kind = {"text": says[0]} if isinstance(says[0], str) else {"json": says[0]}
        return httpx.Response(200, request=httpx.Request("GET", url), **kind)
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "sk-test")
    monkeypatch.setenv("LLM_BASE_URL", "http://192.168.1.10:4000/v1")
    return says


def _reader_now(c) -> str:
    gate._forget_place()
    return gate.reader_place(c)


@needs_db
@pytest.mark.parametrize("said, place, been", [
    ({}, "unknown", None), ({"data": None}, "unknown", None), ({"data": {"local-reader": {}}}, "unknown", None),
    (["local-reader"], "unknown", None), ({"data": ["local-reader"]}, "unknown", None),
    ({"data": [{"litellm_params": "ollama/x"}]}, "unknown", None), ("<html>", "unknown", None), (404, "unknown", None),
    ({"data": []}, "outside", "may"), (_route("another", "ollama/x"), "outside", "may"),
    (EXPANDED, "outside", "may"), (EXPANDED_OLLAMA, "outside", "may"),
    (_route("local-reader", "openai/x", litellm_credential_name="mine"), "outside", "may"),
    (_route("*", "hosted_vllm/*", api_base=HOME), "outside", "may"),
    (_route("*", "hosted_vllm/*", api_base=AWAY), "outside", "did"),
    (_route("local-*", "ollama/gpt-oss:120b-cloud", api_base=HOME), "outside", "did"), (_route("local-reader", "openai/x"), "outside", "did")])
def test_an_older_record_doesnt_outlive_an_answer(conn, monkeypatch, said, place, been):
    """The gateway answered without a list, or doesn't say where your own model runs: "on your network" ends at once
    (#467). That it may have read something outside is said while it lasts, and that it did is kept."""
    says = _gateway(monkeypatch, _route("local-reader", "openai/x", api_base=HOME))
    c = _cfg()
    assert gate.record_place(conn, c) == "lan" and gate.were_outside(conn, c) is None
    says[0] = said
    assert gate.record_place(conn, c) == gate.record_place(conn, c) == place
    conn.commit()
    assert _reader_now(c) == place and gate.were_outside(conn, c) == been
    says[0] = 403  # it doesn't say any more
    assert gate.record_place(conn, c) == place
    conn.commit()
    assert _reader_now(c) == place and gate.were_outside(conn, c) == been
    says[0] = _route("local-reader", "openai/x", api_base=HOME)
    assert gate.record_place(conn, c) == "lan"
    conn.commit()
    assert _reader_now(c) == "lan" and gate.were_outside(conn, c) == ("did" if been == "did" else None)


@needs_db
def test_the_delete_pages_say_may_have_only_while_it_isnt_known(conn, monkeypatch):
    from tealeaves import leftovers
    says = _gateway(monkeypatch, _route("local-reader", "openai/x", litellm_credential_name="mine"))
    c = _cfg()

    def line():
        gate.record_place(conn, c)
        conn.commit()
        gate._forget_place()
        return [x.text for x in leftovers.can_stay(conn, c) if x.key == "own_outside"]
    assert "may have read at an outside address" in line()[0]
    says[0] = _route("local-reader", "openai/x", api_base=HOME)
    assert line() == []
    says[0] = _route("local-reader", "openai/x", api_base=AWAY)
    [did] = line()
    assert "may have" not in did
    says[0] = _route("local-reader", "openai/x", api_base=HOME)
    assert line() == [did]


def _wrote(conn, model):
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, payload)
                    VALUES ('self_profile', 'k', 'local', %s, 'v1', '{}')""", (model,))


@needs_db
@pytest.mark.parametrize("before", [None, "unknown", "lan"])  # what the version before recorded
@pytest.mark.parametrize("model, been", [("local-reader", "may"), ("local-reader+stand-ins", None), (None, None)])
def test_a_place_that_isnt_known_counts_once_something_was_written_from_names(conn, monkeypatch, before, model, been):
    """Until #464 your own model read names then too, so the delete pages say so (#552). It is kept when what was written
    is gone and nobody can ask any more, until the model is found on your network, or surely outside it."""
    from tealeaves import leftovers
    c = _cfg()
    if before:
        cfg.set_state(conn, gate.PLACE_KEY, {"place": before, "base_url": c.get("llm.base_url"), "alias": "local-reader",
                                             "at": time.time()})
    if model:
        _wrote(conn, model)
    says = _gateway(monkeypatch, 403)

    def now(said):
        says[0] = said
        gate.record_place(conn, c)
        conn.commit()
        gate._forget_place()
        assert [x.key for x in leftovers.can_stay(conn, c)] == (["own_outside"] if gate.were_outside(conn, c) else [])
        return gate.were_outside(conn, c)
    home, away = (_route("local-reader", "openai/x", api_base=at) for at in (HOME, AWAY))
    assert now(403) == been
    conn.execute("DELETE FROM findings")
    assert now(403) == now(None) == been
    assert now({"data": []}) == "may" and now(403) == "may"  # it stays outside until the gateway says otherwise
    assert now(home) is None
    _wrote(conn, "local-reader")  # read at home
    assert now(403) is None and now(home) is None
    assert now(away) == "did" and now(home) == "did"


@needs_db
def test_another_model_at_home_doesnt_clear_the_line_of_the_first(conn, monkeypatch):
    """It is kept for each name the app asks the gateway for, and so is that a model was seen on your network (#552)."""
    one, two = _cfg(), _cfg(analysis__models__local="another")
    _wrote(conn, "local-reader")
    home = _route("another", "openai/y", api_base=HOME)
    says = _gateway(monkeypatch, 403)

    def now(c, said):
        says[0] = said
        gate.record_place(conn, c)
        conn.commit()
        gate._forget_place()
        return gate.were_outside(conn, c)
    assert now(one, 403) == "may"
    assert now(two, home) == "may" and now(one, 403) == "may"  # and not known to be at home either
    conn.execute("DELETE FROM findings")
    _wrote(conn, "another")  # read at home
    assert now(two, 403) == "may"
    assert list(cfg.get_state(conn, gate.MAYBE_OUTSIDE_KEY)) == ["local-reader"]
    elsewhere = _cfg(llm__base_url="http://192.168.1.9:4000")  # the same model, once the gateway's address was corrected
    assert now(elsewhere, _route("local-reader", "openai/x", api_base=HOME)) is None
    _wrote(conn, "local-reader")
    assert now(two, home) is None and now(one, 403) is None  # both were seen at home


@needs_db
@pytest.mark.parametrize("wrote, been", [("local-reader", "may"), ("local-reader+stand-ins", None)])
@pytest.mark.parametrize("record", ["none", "old"])
def test_the_line_is_kept_also_while_the_gateway_never_answers(conn, monkeypatch, record, wrote, been):
    c = _cfg()
    if record == "old":
        cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader", "at": time.time()})
    _wrote(conn, wrote)
    _gateway(monkeypatch, None)
    assert gate.record_place(conn, c) is None
    conn.execute("DELETE FROM findings")
    conn.commit()
    gate._forget_place()
    assert gate.were_outside(conn, c) == been


@needs_db
def test_a_current_record_still_counts_when_the_gateway_doesnt_answer(conn, monkeypatch):
    c = _cfg()
    says = _gateway(monkeypatch, _route("local-reader", "openai/x", api_base=HOME))
    _wrote(conn, "local-reader")
    assert gate.record_place(conn, c) == "lan"
    says[0] = None
    assert gate.record_place(conn, c) is None and cfg.get_state(conn, gate.MAYBE_OUTSIDE_KEY) is None


@needs_db
def test_a_place_that_nobody_can_tell_any_more_counts_too(conn, monkeypatch):
    """The gateway doesn't answer the worker after the update, so there is only the earlier version's record (#552)."""
    from tealeaves import leftovers
    c = _cfg()
    _gateway(monkeypatch, None)
    _wrote(conn, "local-reader")
    conn.commit()
    assert gate.were_outside(conn, c) is None  # nobody has looked yet, as in the demo
    old = {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader", "at": time.time() - 86400}
    cfg.set_state(conn, gate.PLACE_KEY, old)
    conn.commit()
    gate._forget_place()
    [line] = [x.text for x in leftovers.can_stay(conn, c) if x.key == "own_outside"]
    assert "may have read at an outside address" in line and "The app can't tell where that model runs." in line
    cfg.set_state(conn, gate.PLACE_KEY, {**old, "rules": gate.PLACE_RULES})  # found on your network since the update
    conn.commit()
    gate._forget_place()
    assert gate.reader_place(c) == "unknown" and gate.were_outside(conn, c) is None


def _indexed(conn):
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', 1, 'm', %s)", (str([0.0] * 1024),))


@needs_db
@pytest.mark.parametrize("before", [None, "unknown", "lan"])  # what the version before recorded
@pytest.mark.parametrize("said", [
    403, None, {"data": []}, _route("local-embed", "openai/y", litellm_credential_name="mine"),
    _route("local-embed", "openai/y", api_base="http://no-such-name.invalid/v1")])
def test_a_search_model_whose_place_isnt_known_may_have_read_names_too(conn, monkeypatch, before, said):
    """Versions before #408 sent it names wherever it ran (#572). It is kept when the embeddings are gone, until the model is
    found on your network."""
    from tealeaves import leftovers
    c = _cfg()
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")  # your own model is at home
    if before:
        cfg.set_state(conn, gate.EMBED_KEY, {"place": before, "base_url": c.get("llm.base_url"), "alias": "local-embed", "at": time.time()})
    says = _gateway(monkeypatch, said)

    def now(said):
        says[0] = said
        gate.record_embedding(conn, c)
        conn.commit()
        gate._forget_place()
        text = [x.text for x in leftovers.can_stay(conn, c) if x.key == "own_outside"]
        assert bool(text) == bool(gate.were_outside(conn, c))
        return "".join(text)
    home, away = (_route("local-embed", "openai/y", api_base=at) for at in (HOME, AWAY))
    assert now(said) == ""  # nothing was indexed
    _indexed(conn)
    cfg.set_state(conn, gate.EMBED_KEY, {**(cfg.get_state(conn, gate.EMBED_KEY) or {}), "at": 0})
    assert gate.were_outside(conn, c) is None  # not before the worker looks: it may well be at home
    assert now(said).startswith("What the search model may have read at an outside address, which can include names.")
    conn.execute("DELETE FROM embeddings")
    assert "may have read" in now(said) and "may have read" in now(None)
    assert now(home) == ""
    _indexed(conn)  # read at home
    assert now(said) == now(home) == now(away) == now(home) == ""  # since #408 it gets nothing anywhere else


@needs_db
@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("before", ["unknown", "lan"])
def test_a_search_model_found_outside_did_read_them(conn, monkeypatch, before, gone):
    c = _cfg()
    cfg.set_state(conn, gate.EMBED_KEY, {"place": before, "base_url": c.get("llm.base_url"), "alias": "local-embed", "at": 0})
    _indexed(conn)
    says = _gateway(monkeypatch, 403)
    gate.record_embedding(conn, c)
    assert gate.were_outside(conn, c) == "may"
    if gone:
        conn.execute("DELETE FROM embeddings")
    says[0] = _route("local-embed", "openai/y", api_base=AWAY)
    gate.record_embedding(conn, c)
    assert gate.were_outside(conn, c) == "did"


@needs_db
def test_the_line_of_the_search_model_ends_under_another_name_and_with_a_slow_gateway(conn, monkeypatch):
    c = _cfg()
    says = _gateway(monkeypatch, 403)
    _indexed(conn)
    gate.record_embedding(conn, c)
    assert cfg.get_state(conn, gate.SEARCH_MAYBE_KEY)
    waits, real = [], gate.network_place
    monkeypatch.setattr(gate, "network_place", lambda c, alias, timeout=3: (waits.append(timeout), real(c, alias, timeout))[1])
    says[0] = _route("my-embed", "openai/y", api_base=HOME)
    renamed = _cfg(analysis__models__embed="my-embed")
    assert [gate.record_embedding(conn, renamed) for _ in range(2)] == ["lan", "lan"]
    assert waits == [llm_mod.ROUTES_TIMEOUT, 3] and not cfg.get_state(conn, gate.SEARCH_MAYBE_KEY)


@needs_db
def test_the_line_names_both_models_when_neither_can_be_placed(conn, monkeypatch):
    from tealeaves import leftovers
    c = _cfg()
    _gateway(monkeypatch, None)
    _wrote(conn, "local-reader")
    _indexed(conn)
    assert gate.were_outside(conn, c) is None  # nobody has looked yet, as in the demo
    gate.record_place(conn, c)
    gate.record_embedding(conn, c)
    conn.commit()
    gate._forget_place()
    [line] = [x.text for x in leftovers.can_stay(conn, c) if x.key == "own_outside"]
    assert line == ("What your own model and the search model may have read at an outside address, which can include names. The app can't "
                    "tell where those models run. If one is outside your network, what it read can't be called back from here.")


@needs_db
@pytest.mark.parametrize("answer", [403, {}, None])
@pytest.mark.parametrize("age", [0, gate.RECORD_MAX_SECONDS + 60, 30 * 86400])
def test_a_model_outside_stays_outside_until_the_gateway_says_otherwise(conn, monkeypatch, answer, age):
    """Not knowing where it runs mustn't let it read names again, however long nobody could ask."""
    c = _cfg()
    says = _gateway(monkeypatch, _route("local-reader", "openai/x", api_base=AWAY))
    assert gate.record_place(conn, c) == "outside"
    cfg.set_state(conn, gate.PLACE_KEY, {**cfg.get_state(conn, gate.PLACE_KEY), "at": time.time() - age})
    conn.commit()
    says[0] = answer
    assert _reader_now(c) == "outside"
    assert gate.record_place(conn, c) == (None if answer is None else "outside")
    conn.commit()
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: None)  # the web app and the MCP server
    assert _reader_now(c) == "outside" and _reader_now(_cfg(analysis__models__local="another")) == "unknown"
    says[0] = _route("local-reader", "openai/x", api_base=HOME)
    assert gate.record_place(conn, c) == "lan"
    conn.commit()
    assert _reader_now(c) == "lan"


@needs_db
def test_on_your_network_by_the_earlier_rules_isnt_trusted(conn, monkeypatch):
    """Before #467 a proxy tool's stand-in address counted as on your network, for the search model too."""
    c = _cfg()
    old = {"place": "lan", "base_url": c.get("llm.base_url"), "at": time.time(), "was_lan": True}
    cfg.set_state(conn, gate.PLACE_KEY, {**old, "alias": "local-reader"})
    cfg.set_state(conn, gate.EMBED_KEY, {**old, "alias": "local-embed"})
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', 1, 'm', %s)", (str([0.0] * 1024),))
    conn.commit()
    says = _gateway(monkeypatch, None)
    assert _reader_now(c) == "unknown"
    says[0] = {"data": _route("local-reader", "openai/x", api_base=HOME)["data"]
               + _route("local-embed", "openai/y", api_base="http://198.18.0.7:8080/v1")["data"]}
    assert (gate.record_place(conn, c), gate.were_outside(conn, c)) == ("lan", None)
    assert (gate.record_embedding(conn, c), gate.were_outside(conn, c)) == ("outside", "did")


@needs_db
@pytest.mark.parametrize("said, been", [
    (_route("local-reader", "openai/x", litellm_credential_name="mine"), "may"), ({"data": []}, "may"),
    (_route("local-reader", "openai/x", api_base=HOME), "did")])
def test_outside_by_the_earlier_rules_is_kept_unless_the_address_was_only_not_shown(conn, monkeypatch, said, been):
    """They also said it of a model at home with its address and key in a stored credential."""
    c = _cfg()
    cfg.set_state(conn, gate.PLACE_KEY, {"place": "outside", "base_url": c.get("llm.base_url"), "alias": "local-reader",
                                         "at": time.time()})
    says = _gateway(monkeypatch, said)
    first = says[:]
    says[0] = 403  # nothing is settled until it says something
    assert gate.record_place(conn, c) == "outside" and gate.were_outside(conn, c) == "may"
    says[:] = first
    gate.record_place(conn, c)
    conn.commit()
    gate._forget_place()
    assert gate.were_outside(conn, c) == been


def test_a_cloud_model_taken_by_a_wide_route_is_outside():
    routes = [{"alias": "ollama/*", "model": "ollama/*", "api_base": HOME}]
    assert gate._reader_from_routes(routes, "ollama/gpt-oss:120b-cloud") == "outside"
    assert gate._reader_from_routes(routes, "ollama/qwen3:14b") == "unlisted"
    assert gate._reader_from_routes([], "ollama/gpt-oss:120b-cloud") == "unlisted"


@needs_db
def test_your_own_model_outside_waits_for_a_names_service_that_cant_read_first(conn, wire, proxied, monkeypatch):
    """A names service outside your network is sent nothing, so what your own model reads would keep the names that only
    it finds. At home your own model goes on without it, as before (#467)."""
    from tealeaves import ask, jobs, worker
    from tealeaves.privacy import names
    way, _find = proxied
    real = cfg.read_secret
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "sk-test" if name == "litellm_master_key" else real(name, required))
    chat_id, _pid = _seed(conn)
    for key, value in (("anonymiser.name_model.enabled", "true"), ("anonymiser.name_model.url", '"http://100.100.1.1:8082"'),
                       ("analysis.own_model_reads", '"stand_ins"')):
        conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (key, value))
    conn.execute("DELETE FROM jobs")
    jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    jobs.enqueue(conn, "session_summary", {"chat_id": chat_id, "again": True})
    conn.commit()
    asked = lambda: way["straight"].count("/v1/chat/completions") + way["by proxy"].count("/v1/chat/completions")  # noqa: E731

    def run():
        gate._forget_place()
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.commit()
        worker.loop("gpu", threading.Event(), once=True)
        return conn.execute("SELECT status, last_error FROM jobs WHERE type = 'session_summary' ORDER BY id").fetchone()
    wire.at["local-reader"] = AWAY
    for _ in range(4):  # no try counts, so it is there once the service is
        status, why = run()
        assert status == "pending" and "nothing was sent to your own model" in why and "is outside your network" in why
    assert asked() == 0 and "/find" not in way["straight"] + way["by proxy"]
    assert conn.execute("SELECT count(*) FROM analysis_runs WHERE status = 'held'").fetchone() == (1,)  # not again and again
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    with TestClient(app) as client:
        assert "Questions and summaries wait for the name check." in client.get("/status").text
        qid = ask.ask(conn, "when did they last talk about lunch?")
        conn.commit()
        assert "Waiting for the name check:" in client.get(f"/ask/{qid}").text
        assert "Waiting for the name check" in client.get("/ask").text
    wire.at["local-reader"] = HOME
    assert run()[0] == "done" and asked() > 0
    assert not gate.unchecked(conn)
    wire.at["local-reader"] = AWAY  # and the service is back, but fails on one text: only that job fails, after its tries
    conn.execute("UPDATE settings SET value = %s WHERE key = 'anonymiser.name_model.url'", ('"http://192.168.1.21:8082"',))
    conn.execute("DELETE FROM findings WHERE kind = 'summary'")
    conn.execute("UPDATE jobs SET status = 'pending', attempts = 2 WHERE type = 'session_summary' AND NOT scope ? 'again'")
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": True})
    status, why = run()
    assert status == "failed" and "the name model at" in why and not gate.unchecked(conn)
    conn.execute("UPDATE jobs SET status = 'pending', attempts = 2 WHERE type = 'session_summary' AND NOT scope ? 'again'")

    def broken(self, texts):
        raise names.NameModelUnavailable("the name model at home didn't answer (HTTPStatusError)")
    monkeypatch.setattr(names.RemoteDetector, "find", broken)   # up, but it can't read any text: that is waited for too
    for _ in range(2):
        status, why = run()
        assert status == "pending" and "didn't answer" in why and gate.unchecked(conn)
        gate.clear_unchecked(conn, cfg.Config.load(conn))
        assert gate.unchecked(conn)


@needs_db
def test_a_text_that_stops_the_names_service_again_and_again_fails_its_job_only(conn, wire, monkeypatch):
    """The service is busy with it for a while, so nothing can be read then, and it recovers in between. A service that is
    down is waited for however long it takes (#467)."""
    from tealeaves import jobs, worker
    from tealeaves.privacy import names
    real = cfg.read_secret
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "sk-test" if name == "litellm_master_key" else real(name, required))
    chat_id, _pid = _seed(conn)
    for key, value in (("anonymiser.name_model.enabled", "true"), ("anonymiser.name_model.url", '"http://192.168.1.21:8082"')):
        conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (key, value))
    conn.execute("DELETE FROM jobs")
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    wire.at["local-reader"] = AWAY
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": True})
    service = {"busy": False, "error": "ReadTimeout"}

    def find(self, texts):
        if texts != ["Hello there."]:
            service["busy"] = True
        if service["busy"]:
            raise names.NameModelUnavailable(f"the name model at home didn't answer ({service['error']})")
        return [[] for _ in texts]
    monkeypatch.setattr(names.RemoteDetector, "find", find)

    def run():
        service["busy"] = False  # it has recovered
        gate._forget_place()
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.commit()
        worker.loop("gpu", threading.Event(), once=True)
        return conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (job,)).fetchone()
    service["error"] = "ConnectError"
    assert [run() for _ in range(6)] == [("pending", 0)] * 6
    service["error"] = "ReadTimeout"
    assert [run() for _ in range(6)] == [("pending", 0)] * 3 + [("pending", 1), ("pending", 2), ("failed", 3)]
    conn.execute("UPDATE jobs SET status = 'pending', attempts = 0 WHERE id = %s", (job,))  # Try again on Status
    assert run() == ("pending", 0)


@needs_db
def test_your_own_model_outside_gets_nothing_while_a_saved_find_cant_be_read(conn, wire, monkeypatch):
    from tealeaves.privacy.anonymiser import UnreadableFinds
    _seed(conn)
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', 'made with another key', 'x', 'Person_900', 'presidio')")
    conn.commit()
    ctx, asked = _llm_ctx(conn, analysis__own_model_reads="stand_ins"), lambda: wire.paths() & {"/v1/chat/completions"}
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    with pytest.raises(UnreadableFinds, match="1 saved finds can't be decrypted"):
        ctx.run("session_summary", "", f"{SECRET} said hello", [])
    assert not asked()
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    assert ctx.run("session_summary", "", f"{SECRET} said hello", [])[1] == "local" and asked()


@pytest.fixture()
def moving(conn, wire, monkeypatch):
    """A summary job whose own model moves from one place to the other at a set moment of the call. Gives what the model
    was sent, whether that was cleaned as text that leaves is, and the model and the summary that were stored."""
    from test_cov_llm_jobs import FakeLLM

    from tealeaves.privacy.anonymiser import Anonymiser

    def run(before, after, moment, own_reads):
        now, sent, strict = [before], [], []
        monkeypatch.setattr(gate, "reader_place", lambda c: now[0])

        def moves(at):
            if at == moment:
                now[0] = after

        class Reader(FakeLLM):
            def complete_json(self, job_type, messages, schema, route="local", with_names=True):
                sent.append(messages[1]["content"])
                moves("while it reads")
                return {"summary": messages[1]["content"], "mood": "warm", "topics": []}
        clean, back = Anonymiser.pseudonymise, Anonymiser.detokenise

        def pseudonymise(self, *a, **kw):
            moves("before the text is cleaned")
            out = clean(self, *a, **kw)
            strict.append(self._leaves)
            moves("once the text is cleaned")
            return out

        def detokenise(self, text):
            moves("while names are put back")
            return back(self, text)
        monkeypatch.setattr(Anonymiser, "pseudonymise", pseudonymise)
        monkeypatch.setattr(Anonymiser, "detokenise", detokenise)
        chat_id, _pid = _seed(conn, sessions=1, name=SECRET, body_me=f"hi {SECRET}")
        _summarise(conn, chat_id, llm=Reader(), c=_cfg(analysis__own_model_reads=own_reads))
        model, summary = conn.execute("SELECT model, payload->>'summary' FROM findings WHERE kind = 'summary'").fetchone()
        assert len(sent) == 1 and now == [after]
        return sent[0], strict, model, summary
    return run


CLEANED = ["before the text is cleaned", "once the text is cleaned", "while it reads", "while names are put back"]


@needs_db
@pytest.mark.parametrize("before, after, own_reads, moment", [
    *(("outside", "lan", reads, m) for reads in ("names", "stand_ins") for m in CLEANED),
    *(("unknown", "lan", reads, m) for reads in ("names", "stand_ins") for m in CLEANED),
    *(("lan", away, "stand_ins", m) for away in ("outside", "unknown") for m in CLEANED),
    *(("lan", away, "names", "while it reads") for away in ("outside", "unknown"))])  # nothing is cleaned then, nor put back
def test_a_place_that_changes_during_the_call_changes_nothing_in_it(moving, before, after, own_reads, moment):
    """#488: what was replaced is put back, and the model recorded is the one that read what was sent."""
    sent, strict, model, summary = moving(before, after, moment, own_reads)
    stand_ins = before != "lan" or own_reads == "stand_ins"
    assert (SECRET in sent, "Person_" in sent) == (not stand_ins, stand_ins)
    assert SECRET in summary and "Person_" not in summary
    assert model == "local-reader" + ("+stand-ins" if stand_ins else "")
    # Strictly when it wasn't known to be home at the start, or isn't by the time the text is cleaned
    assert strict == ([before != "lan" or moment == "before the text is cleaned"] if stand_ins else [])


@needs_db
@pytest.mark.parametrize("places, own_reads", [
    (["outside", "lan"], "names"), (["unknown", "lan"], "names"), (["lan", "outside"], "stand_ins"), (["lan", "unknown"], "stand_ins")])
def test_a_text_is_cleaned_strictly_unless_both_answers_say_home(conn, wire, monkeypatch, places, own_reads):
    """How strictly a text is cleaned only ever goes up (#488): a check that can't be done stops a text for a model that
    was outside at the start of the call, or is by the time the text is cleaned."""
    from tealeaves.privacy.anonymiser import Anonymiser, UnreadableFinds
    _seed(conn)
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', 'made with another key', 'x', 'Person_900', 'presidio')")
    conn.commit()
    ctx, now = _llm_ctx(conn, analysis__own_model_reads=own_reads), list(places)
    monkeypatch.setattr(gate, "reader_place", lambda c: now.pop(0) if len(now) > 1 else now[0])
    with pytest.raises(UnreadableFinds, match="1 saved finds can't be decrypted"):
        ctx.run("session_summary", "", f"{SECRET} said hello", [])
    assert "/v1/chat/completions" not in wire.paths()
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    for purpose in ("outside:session_summary", "local:session_summary"):  # a caller can't turn it off
        with pytest.raises(UnreadableFinds):
            Anonymiser(conn, _cfg()).pseudonymise("hello", purpose=purpose, leaves=False)


# ---------------------------------------------------------------- a place that isn't known (#464)

NO_LIST = httpx.Response(404)


def _now(conn, wire, says=None, at=HOME, age=None):
    """What the gateway answers now about where the models are, recorded by the worker. age: of the last record, which
    says that your own model is on your network, when the gateway gives no answer at all."""
    wire.info, wire.at["local-reader"] = says, at
    if age is not None:
        cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": _cfg().get("llm.base_url"), "alias": "local-reader",
                                             "rules": gate.PLACE_RULES, "at": time.time() - age})
    gate.record_place(conn, _cfg())
    conn.commit()
    gate._forget_place()


def _read(conn, wire, chat_id):
    """What a summary job of the chat sent to the model."""
    from tealeaves.analysis import llm_jobs
    wire.sent.clear()
    llm_jobs.job_session_summary(_llm_ctx(conn), {"chat_id": chat_id})
    conn.commit()
    return [body for _method, url, body in wire.sent if url.endswith("/chat/completions")]


def _written_by(conn):
    return sorted(m for (m,) in conn.execute("SELECT model FROM findings WHERE kind = 'summary' AND superseded_by IS NULL"))


@needs_db
@pytest.mark.parametrize("case, now", [
    ("no list", {"says": NO_LIST}), ("not a list", {"says": httpx.Response(200, text="<html>")}),
    ("an address that can't be looked up", {"at": "http://reader.internal:8080/v1"}),
    ("no answer, and an old record", {"says": httpx.ConnectError("no"), "age": gate.RECORD_MAX_SECONDS + 60})])
def test_your_own_model_reads_stand_ins_while_its_place_isnt_known(conn, wire, case, now):
    chat_id, _pid = _seed(conn, sessions=1, name=SECRET, body_me=f"hi {SECRET}")
    _now(conn, wire, **now)
    assert gate.reader_place(_cfg()) == "unknown"
    [sent] = _read(conn, wire, chat_id)
    assert "Person_" in sent and SECRET not in wire.bodies() and _written_by(conn) == ["local-reader+stand-ins"]
    conn.execute("DELETE FROM findings")
    _now(conn, wire)
    [sent] = _read(conn, wire, chat_id)
    assert SECRET in sent and _written_by(conn) == ["local-reader"]


@needs_db
def test_a_gateway_that_misses_an_answer_changes_nothing(conn, wire, no_waits):
    """The record of the last half hour still counts then, so the text keeps its names and waits for the answer (#480)."""
    chat_id, _pid = _seed(conn, sessions=1, name=SECRET, body_me=f"hi {SECRET}")
    _now(conn, wire, says=httpx.ConnectError("no"), age=60)
    with pytest.raises(llm_mod.ModelServerDown):
        _read(conn, wire, chat_id)
    assert SECRET not in wire.bodies() and _written_by(conn) == []
    wire.info = None
    [sent] = _read(conn, wire, chat_id)
    assert SECRET in sent and _written_by(conn) == ["local-reader"]


@needs_db
def test_a_place_unknown_for_a_moment_makes_no_summary_again(conn, wire):
    chat_id, _pid = _seed(conn)
    _now(conn, wire)
    assert len(_read(conn, wire, chat_id)) == 4
    for says in (NO_LIST, None):
        _now(conn, wire, says=says)
        assert _read(conn, wire, chat_id) == [] and _written_by(conn) == ["local-reader"] * 4


@needs_db
def test_only_summaries_from_stand_ins_are_made_again_back_home(conn, wire):
    """And which summaries count as current never decides what is sent: both kinds do here, and names stay home."""
    chat_id, _pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    _now(conn, wire)
    _read(conn, wire, chat_id)
    conn.execute("DELETE FROM findings WHERE id = (SELECT max(id) FROM findings WHERE kind = 'summary')")
    _now(conn, wire, says=NO_LIST)
    [sent] = _read(conn, wire, chat_id)
    assert "Person_" in sent and SECRET not in wire.bodies()
    assert _written_by(conn) == ["local-reader"] * 3 + ["local-reader+stand-ins"]
    assert _read(conn, wire, chat_id) == []
    _now(conn, wire)
    [sent] = _read(conn, wire, chat_id)
    assert SECRET in sent and _written_by(conn) == ["local-reader"] * 4


@needs_db
@pytest.mark.parametrize("case, now, again", [
    ("no list", {"says": NO_LIST}, 0), ("a list without it", {"says": httpx.Response(200, json={"data": []})}, 0),
    ("its address isn't shown", {"at": "", "says": httpx.Response(200, json={"data": [
        {"model_name": "local-reader", "litellm_params": {"model": "openai/x", "litellm_credential_name": "mine"}}]})}, 0),
    ("outside", {"at": AWAY}, 4)])
def test_a_gateway_without_a_list_keeps_the_summaries_there_are(conn, wire, monkeypatch, case, now, again):
    """Only one that says your own model is outside has the summaries made again, from stand-ins."""
    from tealeaves.analysis import llm_jobs
    chat_id, _pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    _now(conn, wire)
    _read(conn, wire, chat_id)
    _now(conn, wire, **now)
    assert not gate.reader_on_network(_cfg()) and gate.reader_surely_outside(_cfg()) == bool(again)
    marked = "local-reader+stand-ins"
    assert llm_jobs.current_models(_cfg(), "session_summary") == ([marked] if again else ["local-reader", marked])
    assert len(_read(conn, wire, chat_id)) == again and SECRET not in wire.bodies()
    with monkeypatch.context() as m:  # and the web app goes by the worker's record of it
        m.setattr(cfg, "read_secret", lambda name, required=True: None)
        gate._forget_place()
        assert gate.reader_surely_outside(_cfg()) == bool(again)
    assert llm_jobs.current_models(_cfg(analysis__own_model_reads="stand_ins"), "session_summary") == [marked]
    assert llm_jobs.current_models(_cfg(analysis__routes={"session_summary": "outside"}, analysis__outside={"enabled": True}),
                                   "session_summary") == ["outside-reader"]


@needs_db
@pytest.mark.parametrize("now", [{"says": NO_LIST}, {"at": AWAY}])
def test_a_switch_to_real_names_waits_until_your_own_model_is_on_your_network(conn, wire, now):
    """The summaries from stand-ins still count until then, so nothing would be written again at the switch."""
    from test_settings_behaviours import _client, _text
    from tealeaves import rebuild, worker
    chat_id, pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    _now(conn, wire, **now)
    _read(conn, wire, chat_id)
    assert set(_written_by(conn)) == {"local-reader+stand-ins"}
    client, form = _client(), {"analysis.own_model_reads": "stand_ins"}

    def switch(to, **more):
        form["analysis.own_model_reads"] = to
        res = client.post("/settings/sharing", data={**form, **more}, follow_redirects=False)
        return res.headers.get("location", "") or _text(res.text)

    def queued():
        return conn.execute("SELECT count(*) FROM jobs WHERE type = 'session_summary'").fetchone()[0]

    def a_minute():
        conn.commit()
        worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})

    waiting = "once+the+app+knows+that+your+own+model+is+on+your+network"
    assert "being+written+again" in switch("stand_ins", confirmed="1")
    conn.execute("DELETE FROM jobs")
    conn.commit()
    page = switch("names")
    assert "This waits until the app knows that your own model is on your network" in page
    assert gate.why_stand_ins(_cfg()) in html.unescape(page)
    assert waiting in switch("names", confirmed="1") and queued() == 0
    a_minute()
    assert queued() == 0
    switch("stand_ins", confirmed="1")   # back again: nothing is left to do later
    assert cfg.get_state(conn, rebuild.NAMES_WAIT_KEY) is None
    conn.execute("DELETE FROM jobs")
    conn.commit()
    assert waiting in switch("names", confirmed="1")
    _now(conn, wire)
    a_minute()
    a_minute()
    assert queued() == 1   # once
    assert _read(conn, wire, chat_id) and set(_written_by(conn)) == {"local-reader"}
    conn.execute("DELETE FROM jobs")
    a_minute()
    assert queued() == 0 and cfg.get_state(conn, rebuild.NAMES_WAIT_KEY) is None
    switch("stand_ins", confirmed="1")
    assert "This waits" not in switch("names") and "being+written+again" in switch("names", confirmed="1")


class Switched:
    """A chat with four summaries from stand-ins, and the switch to real names while your own model is at home."""

    def __init__(self, conn, wire):
        from tealeaves import rebuild
        self.conn, self.wire, self.key = conn, wire, rebuild.NAMES_WAIT_KEY
        self.chat_id, self.pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
        _now(conn, wire, says=NO_LIST)
        _read(conn, wire, self.chat_id)
        assert _written_by(conn) == ["local-reader+stand-ins"] * 4
        conn.execute("DELETE FROM jobs")
        _now(conn, wire)
        assert rebuild.after_reads(conn, _cfg()) == 1
        conn.commit()

    def minute(self):
        """The worker's minute; the summary jobs that wait now."""
        from tealeaves import worker
        self.conn.commit()
        worker._pass("cpu", self.conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
        return self.conn.execute("SELECT count(*) FROM jobs WHERE type = 'session_summary' AND status = 'pending'"
                                 ).fetchone()[0]

    def work(self):
        """The summary job that is next, run as the worker does; how it ended."""
        from tealeaves import jobs, worker
        self.conn.execute("UPDATE jobs SET run_after = now()")
        row = jobs.claim(self.conn, "gpu", tuple(jobs.GPU_TYPES - {"session_summary"}))
        worker._run("gpu", self.conn, _cfg(), *row)
        return self.conn.execute("SELECT status FROM jobs WHERE id = %s", (row[0],)).fetchone()[0]

    def finished(self):
        return cfg.get_state(self.conn, self.key) is None


@pytest.fixture()
def switched(conn, wire):
    return Switched(conn, wire)


@needs_db
@pytest.mark.parametrize("now", [
    {"says": NO_LIST}, {"at": AWAY}, {"says": httpx.ConnectError("no"), "age": gate.RECORD_MAX_SECONDS + 60}])
def test_a_switch_to_real_names_isnt_lost_while_the_place_isnt_known(conn, wire, switched, now):
    """The jobs that the switch queued find nothing to do then, and end."""
    s = switched
    assert s.minute() == 1   # its job waits: no second one
    _now(conn, wire, **now)
    assert s.work() == "done" and _written_by(conn) == ["local-reader+stand-ins"] * 4
    assert s.minute() == 0 and not s.finished()
    _now(conn, wire)
    assert s.minute() == 1 and s.minute() == 1
    assert s.work() == "done" and _written_by(conn) == ["local-reader"] * 4
    assert s.minute() == 0 and s.finished()
    # Without a switch, a summary from stand-ins waits for the chat's next import
    conn.execute("DELETE FROM findings WHERE id = (SELECT max(id) FROM findings WHERE kind = 'summary')")
    _now(conn, wire, says=NO_LIST)
    _read(conn, wire, s.chat_id)
    _now(conn, wire)
    assert "local-reader+stand-ins" in _written_by(conn) and s.minute() == 0


@needs_db
def test_a_switch_to_real_names_goes_on_when_the_place_changes_during_its_job(conn, wire, switched, monkeypatch):
    s, asked, real = switched, [], gate.reader_place
    monkeypatch.setattr(gate, "reader_place", lambda c: real(c) if len(asked) < 2 else "unknown")
    answer = Wire.__call__
    monkeypatch.setattr(Wire, "__call__", lambda self, r: (
        asked.append(1) if r.url.path == "/v1/chat/completions" else None, answer(self, r))[1])
    s.work()
    assert set(_written_by(conn)) == {"local-reader", "local-reader+stand-ins"}
    monkeypatch.setattr(gate, "reader_place", real)
    _now(conn, wire)
    assert s.minute() == 1
    s.work()
    assert _written_by(conn) == ["local-reader"] * 4 and s.minute() == 0 and s.finished()


@needs_db
@pytest.mark.parametrize("fail", ["every one", "one", "before it asks"])
def test_a_chat_whose_summaries_cant_be_made_ends_the_switch(conn, wire, switched, monkeypatch, fail):
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    s, real, failed = switched, llm_jobs.Ctx.run, []

    def run(self, job_type, *a, **k):
        if fail == "every one" or not failed or failed == k["session_ids"]:
            failed[:] = k["session_ids"]
            raise llm_mod.LLMError("the model gave no JSON")
        return real(self, job_type, *a, **k)

    if fail == "before it asks":
        monkeypatch.setattr(llm_jobs, "load_prompt", lambda name: 1 / 0)
    else:
        monkeypatch.setattr(llm_jobs.Ctx, "run", run)
    ended = [s.work() for _ in range(1 if fail == "one" else jobs.MAX_TRIES)]
    assert ended[-1] == ("done" if fail == "one" else "failed")
    assert "local-reader+stand-ins" in _written_by(conn)
    assert s.minute() == 0 and s.finished()


@needs_db
@pytest.mark.parametrize("how", ["untracked", "kept out", "too short", "nothing to read"])
def test_a_chat_that_gets_no_summary_doesnt_hold_the_switch(conn, wire, switched, how):
    s = switched
    _now(conn, wire, says=NO_LIST)
    s.work()
    conn.execute({"untracked": "UPDATE persons SET tracked = false", "kept out": "UPDATE chats SET excluded = true",
                  "too short": "UPDATE sessions SET message_count = 1",
                  "nothing to read": "UPDATE messages SET body = NULL"}[how])
    if how == "too short":
        conn.execute("UPDATE messages SET body = 'ok'")
        conn.execute("INSERT INTO settings (key, value, source) VALUES ('analysis.summary_min_messages', '4', 'ui')")
    _now(conn, wire)
    for _ in range(s.minute()):
        assert how == "nothing to read" and s.work() == "done"
    assert s.minute() == 0 and s.finished()


@needs_db
def test_jobs_wait_for_the_name_check_while_the_place_isnt_known(conn, wire, monkeypatch):
    from fastapi.testclient import TestClient

    from tealeaves import ask, jobs, readiness
    from tealeaves.api.app import app
    from tealeaves.privacy import names
    _seed(conn)
    _now(conn, wire, says=NO_LIST)
    for key, value in (("anonymiser.name_model.enabled", "true"), ("anonymiser.name_model.url", '"http://192.168.1.21:8082"')):
        conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (key, value))
    c = cfg.Config.load(conn)
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": False})
    monkeypatch.setattr(names.RemoteDetector, "find", lambda self, texts: (_ for _ in ()).throw(names.NameModelUnavailable("down")))
    with pytest.raises(llm_mod.NamesUnchecked, match="nothing was sent to your own model, as the app can't tell where it runs: down"):
        _ctx(conn, llm=llm_mod.LLM(c, conn), c=c).run("session_summary", "", f"{SECRET} said hello", [])
    assert "/v1/chat/completions" not in wire.paths()
    gate.note_unchecked(conn)
    gate.clear_unchecked(conn, c)
    assert gate.unchecked(conn)  # still not known: the jobs would only be refused again
    qid = ask.ask(conn, "When did we plan lunch?")
    conn.commit()
    client = TestClient(app)
    assert "The app can&#39;t tell where your own model runs, so each text is read for names" in client.get("/status").text
    assert "Waiting for the name check: the app can&#39;t tell where your own model runs" in client.get(f"/ask/{qid}").text
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    assert readiness._whys(conn, c, ("session_summary",))["session_summary"].endswith("as the app can't tell where your own model runs.")
    _now(conn, wire)
    gate.clear_unchecked(conn, c)
    assert not gate.unchecked(conn)


# ---------------------------------------------------------------- where it runs is asked before each prompt (#480)

ASK = "/v1/chat/completions"


def test_a_caller_that_says_nothing_of_names_is_checked_before_each_request(wire, no_waits):
    client, said = llm_mod.LLM(_cfg()), [{"role": "user", "content": SECRET}]
    client.chat(client.local_alias, said)
    assert [httpx.URL(url).path for _m, url, _b in wire.sent] == ["/model/info", ASK]
    wire.at["local-reader"] = AWAY
    wire.sent.clear()
    for call in (lambda: client.chat(client.local_alias, said), lambda: client.chat(client.outside_alias, said, gate=outbound.GATE),
                 lambda: client.complete_json("session_summary", said, {"type": "object"})):
        with pytest.raises(llm_mod.NotOnYourNetwork, match="nothing was sent"):
            call()
    assert wire.paths() == {"/model/info"} and no_waits == []  # refused at once
    client.complete_json("session_summary", [{"role": "user", "content": "Person_001"}], {"type": "object"}, with_names=False)
    assert len(wire.prompts()) == 1


def test_only_the_model_test_says_that_its_text_has_no_names():
    """Another caller that says so sends names wherever the gateway leads: Ctx.run says it only of strictly cleaned text."""
    from pathlib import Path
    app = Path(llm_mod.__file__).parent
    says = {str(p.relative_to(app)): t.count("with_names=") for p in app.rglob("*.py") if "with_names=" in (t := p.read_text())}
    assert says == {"llm.py": 1, "model_test.py": 2, "analysis/llm_jobs.py": 1}


MOVES = [("outside", {"at": AWAY}), ("its address isn't shown", {"at": ""}), ("no list", {"says": NO_LIST}),
         ("an address that can't be looked up", {"at": "http://reader.internal:8080/v1"})]


@needs_db
@pytest.mark.parametrize("own_reads", ["names", "stand_ins"])
@pytest.mark.parametrize("case, now", MOVES)
def test_a_prompt_with_names_isnt_sent_once_the_model_is_outside(conn, wire, no_waits, case, now, own_reads):
    _seed(conn, name=SECRET)
    ctx = _llm_ctx(conn, analysis__own_model_reads=own_reads)
    assert gate.reader_place(ctx.c) == "lan"  # and that is remembered for a minute
    wire.at["local-reader"], wire.info = now.get("at", HOME), now.get("says")
    res, _route, model = ctx.run("session_summary", "", f"{SECRET} said hello", [])
    [sent] = wire.prompts()
    assert "Person_" in sent and SECRET not in wire.bodies() and model == "local-reader+stand-ins"
    assert res["summary"] == "they talked" and no_waits == []
    assert gate.reader_place(ctx.c) != "lan"  # what was remembered is forgotten


@needs_db
@pytest.mark.parametrize("first", [httpx.ConnectError("no"), httpx.Response(500, text="odd"),
                                   httpx.Response(200, json={"choices": [{"message": {"content": "no JSON"}}]})])
def test_a_prompt_with_names_isnt_sent_on_the_second_try(conn, wire, no_waits, first):
    """The first try goes to a model at home, which then moves."""
    _seed(conn, name=SECRET)
    ctx, tries = _llm_ctx(conn), []

    def happens(path):
        if path != ASK:
            return None
        tries.append(1)
        if len(tries) > 1:
            return None
        wire.at["local-reader"] = AWAY
        if isinstance(first, Exception):
            raise first
        return first
    wire.happens = happens
    assert ctx.run("session_summary", "", f"{SECRET} said hello", [])[2] == "local-reader+stand-ins"
    one, two = wire.prompts()
    assert SECRET in one and SECRET not in two and "Person_" in two


@needs_db
def test_a_prompt_with_names_isnt_sent_once_the_gateway_is_outside(conn, wire, monkeypatch):
    """Its name leads to another address by now."""
    _seed(conn, name=SECRET)
    at = ["192.168.1.9"]
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.example:4000/v1")
    real = gate.socket.getaddrinfo
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda host, *a, **kw: (
        [(2, 1, 6, "", (at[0], 0))] if host == "gateway.example" else real(host, *a, **kw)))
    ctx = _llm_ctx(conn)
    assert gate.reader_place(ctx.c) == "lan"
    ctx.run("session_summary", "", f"{SECRET} said hello", [])
    at[0] = "8.8.8.8"
    ctx.run("session_summary", "", f"{SECRET} said hello", [])
    home, away = wire.prompts()
    assert SECRET in home and SECRET not in away and "Person_" in away


@needs_db
def test_the_prompt_is_built_again_without_using_a_try(conn, wire, monkeypatch):
    """The model moves in the middle of a job of four calls: the first two answers are kept."""
    from tealeaves import jobs, worker
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg()))
    chat_id, _pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()

    def happens(path):
        if path == ASK and len(wire.prompts()) == 2:
            wire.at["local-reader"] = AWAY
    wire.happens = happens
    llm = llm_mod.LLM(_cfg(), conn)
    monkeypatch.setattr(worker, "LLM", lambda c, conn: llm)
    worker._run("gpu", conn, _cfg(), job, "session_summary", {"chat_id": chat_id}, 1)
    assert conn.execute("SELECT status, last_error FROM jobs WHERE id = %s", (job,)).fetchone() == ("done", None)
    assert [SECRET in p for p in wire.prompts()] == [True, True, False, False]
    assert _written_by(conn) == ["local-reader"] * 2 + ["local-reader+stand-ins"] * 2


@needs_db
def test_lax_stand_ins_count_as_names(conn, wire, monkeypatch):
    """The setting's stand-ins for a model at home are made without a check that can't be done, so names may be left in
    them. Once the model is outside the text is cleaned strictly, or not sent."""
    from tealeaves.privacy.anonymiser import Anonymiser, UnreadableFinds
    _seed(conn, name=SECRET)
    strict, clean = [], Anonymiser.pseudonymise

    def pseudonymise(self, *a, **kw):
        out = clean(self, *a, **kw)
        strict.append(self._leaves)
        return out
    monkeypatch.setattr(Anonymiser, "pseudonymise", pseudonymise)
    ctx = _llm_ctx(conn, analysis__own_model_reads="stand_ins")
    ctx.run("session_summary", "", f"{SECRET} said hello", [])
    assert strict == [False] and len(wire.prompts()) == 1

    def moves(path):  # once the text is cleaned, as this is asked right before it is sent
        if path == "/model/info":
            wire.at["local-reader"] = AWAY
    wire.happens = moves
    ctx.run("session_summary", "", f"{SECRET} said hello", [])
    assert strict == [False, False, True] and len(wire.prompts()) == 2
    wire.happens = lambda path: None
    wire.at["local-reader"] = HOME
    gate._forget_place()
    assert gate.reader_place(ctx.c) == "lan"
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', 'made with another key', 'x', 'Person_900', 'presidio')")
    conn.commit()
    wire.happens = moves
    ctx = _llm_ctx(conn, analysis__own_model_reads="stand_ins")
    with pytest.raises(UnreadableFinds):
        ctx.run("session_summary", "", f"{SECRET} said hello", [])
    assert strict == [False, False, True, False] and len(wire.prompts()) == 2


def test_the_extra_check_never_reads_what_was_missed_outside(wire):
    from tealeaves.privacy import anonymiser
    client = llm_mod.LLM(_cfg())
    assert gate.reader_place(client.c) == "lan"
    wire.at["local-reader"] = AWAY
    with pytest.raises(anonymiser.SweepFailed):
        anonymiser._sweep_piece(client, f"{SECRET} said hello")
    assert wire.prompts() == [] and gate.reader_place(client.c) == "outside"


SLOW_LIST = [httpx.ReadTimeout("slow"), httpx.Response(500), httpx.Response(429)]


@needs_db
@pytest.mark.parametrize("says, down", [*((s, False) for s in SLOW_LIST),
                                        *((s, True) for s in (httpx.ConnectError("no"), httpx.Response(503)))])
def test_a_gateway_that_misses_an_answer_makes_the_job_wait(conn, wire, no_waits, monkeypatch, says, down):
    """One that is there but slow to list its models, as while it is busy, holds that job alone, and nothing is shown as
    down. One that can't be reached pauses them all, as before."""
    from tealeaves import health, jobs, worker
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg()))
    chat_id, _pid = _seed(conn, sessions=1, name=SECRET, body_me=f"hi {SECRET}")
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    _now(conn, wire)
    assert gate.reader_place(_cfg()) == "lan"

    def run():
        conn.execute("UPDATE jobs SET run_after = now(), status = 'running', attempts = 1 WHERE id = %s", (job,))
        conn.commit()
        worker._run("gpu", conn, _cfg(), job, "session_summary", {"chat_id": chat_id}, 1)
        return conn.execute("SELECT status, attempts, last_error FROM jobs WHERE id = %s", (job,)).fetchone()
    wire.sent.clear()
    wire.info = says
    status, tries, why = run()
    assert (status, tries) == ("pending", 0) and wire.prompts() == [] and SECRET not in wire.bodies()
    assert [httpx.URL(url).path for _m, url, _b in wire.sent].count("/model/info") >= 3 and no_waits == [5, 10]
    assert health.waiting(conn) is down and bool(health.state(conn)["down_since"]) is down
    assert ("the model gateway isn't answering" if down else "the model gateway is too slow, or fails, to say where") in why
    assert conn.execute("SELECT status FROM analysis_runs").fetchall() == [("held",)]
    wire.info = None
    assert run()[0] == "done" and SECRET in wire.prompts()[0] and _written_by(conn) == ["local-reader"]


@needs_db
@pytest.mark.parametrize("says", SLOW_LIST)
def test_a_job_for_the_outside_model_waits_too_when_its_extra_check_cant_ask(conn, wire, no_waits, monkeypatch, says):
    """It used up its tries and failed for good, while only the gateway was slow."""
    from conftest import FindsNothing

    from tealeaves import health, jobs, worker
    from tealeaves.privacy import names
    c = _cfg(analysis__routes={"session_summary": "outside"}, analysis__outside={"enabled": True, "require_preview": "never"})
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: c))
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    monkeypatch.setattr(names, "for_anonymiser", lambda c: FindsNothing())
    chat_id, _pid = _seed(conn, sessions=1, name=SECRET, body_me=f"hi {SECRET}")
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    _now(conn, wire)
    assert gate.reader_place(c) == "lan"

    def happens(path):  # each prompt of your own model is the extra check's here
        if path == ASK and "local-reader" in wire.prompts()[-1]:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"items": []}'}}]})
    wire.happens = happens

    def run():
        gate._forget_place()
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.commit()
        worker.loop("gpu", threading.Event(), once=True)
        return conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (job,)).fetchone()
    wire.info = says
    for _ in range(4):  # more often than a job that fails is tried
        cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader",
                                             "rules": gate.PLACE_RULES, "at": time.time()})
        assert run() == ("pending", 0)
    assert wire.prompts() == [] and not health.waiting(conn) and health.state(conn)["down_since"] is None
    wire.info = None
    assert run() == ("done", 1) and _written_by(conn) == ["outside-reader"]


def test_a_slow_gateway_is_an_extra_check_that_didnt_run_for_a_call_that_cant_wait(wire, no_waits):
    """A connected app's answer is refused, and a measurement counts the message without the check, as before."""
    from tealeaves.privacy import anonymiser
    client = llm_mod.LLM(_cfg())
    wire.info = httpx.ReadTimeout("slow")
    with pytest.raises(anonymiser.SweepFailed):
        anonymiser._sweep_piece(client, "hello")
    client.run_id = 1  # a job's
    with pytest.raises(llm_mod.PlaceUnsaid):
        anonymiser._sweep_piece(client, "hello")


@needs_db
def test_a_gateway_that_is_back_but_slow_isnt_shown_as_down(conn, wire, no_waits, monkeypatch):
    from tealeaves import health, jobs, worker
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg()))
    chat_id, _pid = _seed(conn, sessions=1)
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    _now(conn, wire)
    assert gate.reader_place(_cfg()) == "lan"
    for wire.info, down in ((httpx.ConnectError("no"), True), (httpx.ReadTimeout("slow"), False)):
        worker._run("gpu", conn, _cfg(), job, "session_summary", {"chat_id": chat_id}, 1)
        assert bool(health.state(conn)["down_since"]) is down


@needs_db
def test_once_a_prompt_was_refused_the_whole_job_reads_stand_ins(conn, wire):
    """The model is outside for one of three calls. What the job stores names the model of its last call, so that one may
    not have read names while another read stand-ins."""
    _seed(conn, name=SECRET)
    ctx, models = _llm_ctx(conn), []
    for wire.at["local-reader"] in (HOME, AWAY, HOME):
        models.append(ctx.run("session_summary", "", f"{SECRET} said hello", [])[2])
    assert models == ["local-reader", "local-reader+stand-ins", "local-reader+stand-ins"]
    assert [SECRET in p for p in wire.prompts()] == [True, False, False]
    assert _llm_ctx(conn).run("session_summary", "", f"{SECRET} said hello", [])[2] == "local-reader"  # another job


@needs_db
def test_a_refusal_holds_for_one_summary_and_not_for_the_next(conn, wire):
    """Each conversation is a finding of its own, and the model may be home again by the next one."""
    chat_id, _pid = _seed(conn, name=SECRET, body_me=f"hi {SECRET}")
    _now(conn, wire)
    assert gate.reader_place(_cfg()) == "lan"

    def happens(path):
        if path == ASK:
            wire.at["local-reader"] = AWAY if len(wire.prompts()) == 1 else HOME
    wire.happens = happens
    assert [SECRET in p for p in _read(conn, wire, chat_id)] == [True, False, True, True]
    assert _written_by(conn) == ["local-reader"] * 3 + ["local-reader+stand-ins"]


@needs_db
@pytest.mark.parametrize("says", [*SLOW_LIST, httpx.ConnectError("no")])
def test_a_summary_job_goes_on_when_a_slow_gateway_cant_say_if_a_question_may_go_first(conn, wire, says):
    from tealeaves import ask, jobs, worker
    chat_id, _pid = _seed(conn)
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    jobs.claim(conn, "gpu", ())
    ask.ask(conn, "When was lunch?")
    conn.commit()
    assert worker._goes_first(conn, job, models_only=False) == "ask"
    wire.info = says
    assert worker._goes_first(conn, job, models_only=False) is None


def test_the_place_is_asked_without_using_up_the_tries_of_the_request(wire, no_waits):
    misses = {"/model/info": [1, 1], ASK: [1, 1]}

    def happens(path):
        if misses[path]:
            misses[path].pop()
            raise httpx.ConnectError("no")
    wire.happens = happens
    client = llm_mod.LLM(_cfg())
    client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    assert len(wire.prompts()) == 3 and no_waits == [5, 10, 5, 10]


@pytest.fixture()
def clock(wire, monkeypatch):
    """The gateway takes 10 seconds to say where a model runs, and the model 2 for an answer."""
    now = [0.0]
    monkeypatch.setattr(llm_mod, "time", SimpleNamespace(sleep=lambda s: None, monotonic=lambda: now[0]))
    wire.happens = lambda path: now.__setitem__(0, now[0] + {"/model/info": 10, ASK: 2}.get(path, 0))
    return now


def test_a_models_time_is_that_of_its_requests(clock):
    assert llm_mod.busy([]) == 0 and llm_mod.busy([(5, 6), (0, 2), (1, 3), (1, 2)]) == 4  # at once, and with a wait between
    used = []
    client = llm_mod.LLM(_cfg())
    client._usage = lambda *a: used.append(a[-1])
    client.complete_json("session_summary", [{"role": "user", "content": "hi"}], {"type": "object"})
    assert used == [2] and clock == [12]


@needs_db
def test_the_commands_time_only_the_models(conn, wire, clock, monkeypatch, capsys):
    from tealeaves.__main__ import main
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _served_at("http://192.168.1.20:8080")))
    _seed(conn)
    conn.execute("UPDATE sessions SET message_count = 6")
    conn.commit()
    main(["model-bakeoff", "-n", "3"])
    assert capsys.readouterr().out.count("2 s a summary after a first call of 2 s") == 2
    main(["slots-check", "-n", "3", "--slots", "1"])
    assert "Time: 6.0 s one at a time, 6.0 s 1 at once" in capsys.readouterr().out


def test_a_model_server_that_moved_outside_counts_no_more_text(wire, monkeypatch):
    at = ["192.168.1.20"]
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda host, *a, **kw: [(2, 1, 6, "", (at[0], 0))])
    wire.at["local-reader"] = "http://models.example:8080/v1"
    client = llm_mod.LLM(_served_at("http://models.example:8080"))
    counted = lambda: [url for _m, url, _b in wire.sent if url.endswith("/tokenize")]  # noqa: E731
    assert client.count_tokens(SECRET) == 3 and len(counted()) == 1
    at[0] = "8.8.8.8"
    assert client.count_tokens(SECRET) == llm_mod.estimate_tokens(SECRET) and len(counted()) == 1
    at[0] = "192.168.1.20"
    assert client.count_tokens(SECRET) == 3 and len(counted()) == 2

    def loading(path):  # and while it is waited for
        if path == "/tokenize":
            at[0] = "8.8.8.8"
            return httpx.Response(503)
    wire.happens = loading
    monkeypatch.setattr(llm_mod, "time", SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic))
    assert client.count_tokens(SECRET) == llm_mod.estimate_tokens(SECRET) and len(counted()) == 3


def test_a_gateway_that_misses_one_answer_is_asked_again_and_given_time(wire, no_waits, monkeypatch):
    """Its list can take a while when it is busy (#390)."""
    client, waited, real = llm_mod.LLM(_cfg()), [], runs.read_routes
    monkeypatch.setattr(runs, "read_routes", lambda c, timeout=3: waited.append(timeout) or real(c, timeout=timeout))
    says = [httpx.ReadTimeout("slow")]

    def happens(path):
        if path == "/model/info" and says:
            raise says.pop()
    wire.happens = happens
    client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    assert waited == [llm_mod.ROUTES_TIMEOUT] * 2 and no_waits == [5] and len(wire.prompts()) == 1


# ---------------------------------------------------------------- a gateway slow to say where the search model runs (#565)

EMBED = "/v1/embeddings"
PLACES = "the model gateway is too slow, or fails, to say where the model local-embed runs"


def test_text_to_embed_gets_the_time_and_the_tries_of_a_prompt(wire, no_waits, monkeypatch):
    waited, real, says = [], runs.read_routes, [httpx.ReadTimeout("slow"), httpx.Response(429)]
    monkeypatch.setattr(runs, "read_routes", lambda c, timeout=3: waited.append(timeout) or real(c, timeout=timeout))
    wire.happens = lambda path: _give(says.pop()) if path == "/model/info" and says else None
    client = _a_jobs(llm_mod.LLM(_cfg()))
    assert len(client.embed([SECRET])) == 1 and waited == [llm_mod.ROUTES_TIMEOUT] * 3 and no_waits == [5, 10]
    # what isn't a job's is waited for by someone, so it is asked once
    client.run_id, waited[:], no_waits[:], says[:] = None, [], [], [httpx.Response(200), httpx.ReadTimeout("slow")]
    wire.sent.clear()
    with pytest.raises(llm_mod.ModelServerDown, match="isn't answering: ReadTimeout") as e:
        client.embed([SECRET])
    assert type(e.value) is llm_mod.ModelServerDown and waited == [llm_mod.ROUTES_TIMEOUT] and no_waits == []
    assert SECRET not in wire.bodies()


def _a_jobs(client, *answered):
    client.run_id = 1
    client.answered.update(answered)
    return client


def _give(answer):
    if isinstance(answer, Exception):
        raise answer
    return answer


@pytest.mark.parametrize("then, error", [({"at": AWAY}, llm_mod.NotOnYourNetwork), ({"at": ""}, llm_mod.NotOnYourNetwork),
                                         ({"says": httpx.Response(200, json=["odd"])}, llm_mod.NotOnYourNetwork),
                                         ({"at": "http://embedder.internal:8080/v1"}, llm_mod.PlaceUnknown),
                                         *(({"says": s}, llm_mod.PlaceUnsaid) for s in SLOW_LIST),
                                         ({"says": httpx.ConnectError("no")}, llm_mod.ModelServerDown)])
def test_a_slow_answer_is_never_taken_for_a_model_at_home(wire, no_waits, then, error):
    """It ran at home a moment ago, and the gateway misses an answer. What it says after that decides, and until it says
    something, nothing is sent."""
    client = _a_jobs(llm_mod.LLM(_cfg()))
    client.embed(["hello"])
    says = [httpx.ReadTimeout("slow")]
    wire.happens = lambda path: _give(says.pop()) if path == "/model/info" and says else None
    wire.at["local-embed"], wire.info = then.get("at", HOME), then.get("says")
    wire.sent.clear()
    with pytest.raises(error) as e:
        client.embed([SECRET])
    assert type(e.value) is error and wire.paths() == {"/model/info"} and SECRET not in wire.bodies()


@needs_db
@pytest.mark.parametrize("says, down", [*((s, False) for s in SLOW_LIST),
                                        *((s, True) for s in (httpx.ConnectError("no"), httpx.Response(503)))])
def test_a_gateway_slow_to_list_its_models_holds_only_the_job_that_embeds(conn, wire, no_waits, monkeypatch, says, down):
    from tealeaves import health, jobs, worker
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg()))
    _chat(conn)
    conn.execute("UPDATE findings SET payload = payload || jsonb_build_object('summary', %s::text)", (SECRET,))
    held = jobs.enqueue(conn, "embed_sessions", {}, priority=1)
    other = jobs.enqueue(conn, "topics", {"person_id": 0}, priority=2)
    conn.commit()
    wire.info = says
    row = lambda job: conn.execute(  # noqa: E731
        "SELECT status, attempts, run_after > now(), last_error FROM jobs WHERE id = %s", (job,)).fetchone()

    def turn():
        return worker._pass("gpu", conn, True, False, {})
    assert turn() == "ran"
    assert row(held)[:3] == ("pending", 0, True)
    assert ("the model gateway isn't answering" if down else PLACES) in row(held)[3]
    assert EMBED not in wire.paths() and SECRET not in wire.bodies()
    assert no_waits == ([] if isinstance(says, httpx.ConnectError) else [5, 10])  # which model it is is asked first
    assert bool(health.state(conn)["down_since"]) is down and health.waiting(conn) is down
    assert health.waiting(conn, "local-embed") is down
    assert (turn(), row(other)[0]) == (("empty", "pending") if down else ("ran", "done"))  # the next job isn't held
    wire.info = None
    health.check_now(conn)
    conn.execute("UPDATE jobs SET run_after = now()")
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    assert row(held)[0] == "done" and SECRET in wire.bodies()
    assert conn.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 4


@needs_db
@pytest.mark.parametrize("says", SLOW_LIST)
@pytest.mark.parametrize("route", ["local", "outside"])
def test_topics_are_kept_while_the_gateway_is_slow_to_say_where_the_search_model_runs(conn, wire, no_waits, monkeypatch,
                                                                                      route, says):
    """Nothing is down, so a job that waited would have every summary read again each minute. A gateway that takes longer
    than the worker's usual look still gets them grouped."""
    from tealeaves import health, worker
    monkeypatch.setattr(worker.model_test, "after_change", lambda conn, c: None)
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg(analysis__routes={"topics": route})))
    _chat_id, pid = _chat(conn)
    monkeypatch.setattr(llm_mod, "LLM", lambda *a, _new=llm_mod.LLM: _a_jobs(_new(*a), "local-reader"))
    health.mark_missing(conn, "local-reader", "a-model")  # before, and both are there again
    health.mark_down(conn, "the model gateway isn't answering", gateway=True)
    wire.info = says
    out, asked = _topics_run(conn, pid, route=route)
    assert "left ungrouped" in out["grouped"] and PLACES in out["grouped"] and asked == ["topics"] and out["topics"] == 4
    assert health.state(conn)["down_since"] is None and SECRET not in wire.bodies() and cfg.get_state(conn, gate.SKIPPED_KEY)
    assert health.missing(conn, "local-reader") is None  # it answered in this job
    with pytest.raises(llm_mod.PlaceUnsaid):  # the grouping job read nothing yet, so it waits
        _topics_run(conn, pid, route=route, group=True)
    conn.commit()
    wire.info, real = None, runs.read_routes

    def takes_five_seconds(c, timeout=3):
        if timeout < 5:
            raise httpx.ReadTimeout("slow")
        return real(c, timeout=timeout)
    monkeypatch.setattr(runs, "read_routes", takes_five_seconds)
    worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
    assert ("topics", {"person_id": pid, "group": True}) in conn.execute("SELECT type, scope FROM jobs").fetchall()
    assert not cfg.get_state(conn, gate.SKIPPED_KEY)
    assert _topics_run(conn, pid, route=route, group=True)[0]["grouped"] == "4 topics grouped into 1"


@needs_db
@pytest.mark.parametrize("says", SLOW_LIST)
def test_a_reading_that_ranks_by_meaning_waits_alone_too(conn, wire, no_waits, says):
    from tealeaves.analysis import llm_jobs, retrieval
    retrieval._query_cache.clear()
    _seed(conn)
    ctx = _llm_ctx(conn, analysis__retrieval=True, analysis__retrieval_sessions=10)
    _a_jobs(ctx.llm)
    many = [(i, None, {}) for i in range(1, 13)]
    wire.info = says
    with pytest.raises(llm_mod.PlaceUnsaid, match=PLACES):
        llm_jobs._pick(ctx, "open_loops", many, None)
    assert EMBED not in wire.paths()


# ---------------------------------------------------------------- the environment

def test_certificates_from_the_environment_still_count(monkeypatch, tmp_path):
    import certifi
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    assert gate.straight() == {"trust_env": False}
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    assert gate.straight()["verify"].cert_store_stats()["x509_ca"] > 1
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    assert gate.way_to("http://192.168.1.20")["verify"].cert_store_stats()["x509_ca"] == 0
    assert gate.way_to("http://8.8.8.8") == {}


# ---------------------------------------------------------------- the jobs

def _llm_ctx(conn, **kw):
    return _ctx(conn, llm=llm_mod.LLM(_cfg(**kw), conn), c=_cfg(**kw))


def _chat(conn, **kw):
    """A summarised chat whose summaries hold the name, with nothing indexed."""
    chat_id, pid = _seed(conn, **kw)
    _summarise(conn, chat_id)
    conn.execute("""UPDATE findings SET payload = payload || jsonb_build_object('summary', %s::text)
                    WHERE kind = 'summary'""", (f"{SECRET} planned lunch.",))
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id, pid


@needs_db
@pytest.mark.parametrize("case, at, says", REFUSED)
def test_summaries_arent_indexed_and_the_job_ends_there(conn, wire, case, at, says):
    from tealeaves.analysis import llm_jobs
    _chat(conn)
    wire.at |= at
    out = llm_jobs.job_embed_sessions(_llm_ctx(conn), {})
    assert out["embedded"] == 0 and says in out["skipped"] and SECRET not in wire.bodies()
    assert conn.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 0
    wire.at |= {"local-embed": HOME}
    assert llm_jobs.job_embed_sessions(_llm_ctx(conn), {}) == {"embedded": 4} and SECRET in wire.bodies()


def _place(conn, **rec):
    cfg.set_state(conn, gate.EMBED_KEY, {"place": "lan", "base_url": _cfg().get("llm.base_url"), "alias": "local-embed",
                                         "at": time.time(), **rec})
    conn.commit()


@needs_db
@pytest.mark.parametrize("case, at, says", REFUSED[:2])
def test_a_question_fails_at_once_and_says_why(conn, wire, monkeypatch, case, at, says):
    import threading

    from tealeaves import ask, worker
    _chat(conn)
    qid = ask.ask(conn, f"When did I last see {SECRET}?")
    conn.commit()
    wire.at |= at
    assert worker.loop("gpu", threading.Event(), once=True) == 1  # one try, not three
    conn.commit()
    q = ask.get(conn, qid)
    assert q["state"] == "failed" and q["attempts"] == 1 and says in q["error"]
    assert conn.execute("SELECT status FROM analysis_runs WHERE kind = 'ask'").fetchone()[0] == "failed"
    assert SECRET not in wire.bodies()


@needs_db
def test_a_question_waits_while_the_address_cant_be_looked_up(conn, wire):
    import threading

    from tealeaves import ask, health, worker
    _chat(conn)
    qid = ask.ask(conn, f"When did I last see {SECRET}?")
    conn.commit()
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    for _ in range(4):  # more often than a job that fails is tried
        assert worker.loop("gpu", threading.Event(), once=True) == 1
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.commit()
    assert ask.get(conn, qid)["state"] == "waiting" and SECRET not in wire.bodies()
    assert health.state(conn)["down_since"] is None  # the gateway answers, and so may every other model
    wire.at["local-embed"] = HOME
    worker.loop("gpu", threading.Event(), once=True)
    assert "/v1/embeddings" in wire.paths()


@needs_db
def test_a_question_doesnt_wait_for_ever(conn, wire):
    import threading

    from tealeaves import ask, worker
    _chat(conn)
    qid = ask.ask(conn, "When was lunch?")
    conn.execute("UPDATE jobs SET created_at = now() - interval '2 days'")  # held for something else until now
    conn.commit()
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    for _ in range(6):
        worker.loop("gpu", threading.Event(), once=True)
        assert ask.get(conn, qid)["state"] == "waiting"
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.execute("UPDATE analysis_runs SET started_at = started_at - interval '10 minutes'")
        conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    q = ask.get(conn, qid)
    assert q["state"] == "failed" and "can't be looked up from here" in q["error"]
    from tealeaves.api.pages import status
    job = conn.execute("SELECT job_id FROM questions WHERE id = %s", (qid,)).fetchone()[0]
    status.retry_job(job)  # Try again: a wait of its own, however long ago the first one began
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    assert ask.get(conn, qid)["state"] == "waiting"


@needs_db
@pytest.mark.parametrize("runs, over", [
    ([("place", 600)], False),                                    # one try before a night with the server off
    ([("place", m) for m in range(5, 65, 5)], True),
    ([("place", m) for m in range(5, 60, 5)], False),
    ([("approval", 1), *(("place", m) for m in range(5, 65, 5))], False),  # 56 minutes
    ([("approval", 1), *(("place", m) for m in range(5, 75, 5))], True),   # it went on after its hour, and still may
    ([("place", 5), ("failed", 6), *(("place", m) for m in range(10, 100, 10))], False),  # Try again on Status
    ([*(("place", m) for m in range(5, 35, 5)), *(("place", m) for m in range(1445, 1475, 5))], True),  # two nights
    ([], False),
])
def test_only_the_present_wait_counts(conn, runs, over):
    from tealeaves import jobs
    job = jobs.enqueue(conn, "ask", {})
    for why, minutes in reversed(runs):
        reason = {"place": "the address of the model x can't be looked up from here"}.get(why, why)
        conn.execute("""INSERT INTO analysis_runs (kind, job_id, status, code_version, config_hash, config, started_at, result)
                        VALUES ('ask', %s, %s, '', '', '{}', now() - make_interval(mins => %s), %s)""",
                     (job, "failed" if why == "failed" else "held", minutes, json.dumps({"reason": reason})))
    conn.execute("""INSERT INTO analysis_runs (kind, job_id, status, code_version, config_hash, config)
                    VALUES ('ask', %s, 'running', '', '', '{}')""", (job,))
    assert jobs.waited_for_address(conn, job) is over


@needs_db
def test_a_gateway_that_is_back_opens_the_gate_again(conn, wire, no_waits):
    """It was down when a job asked where the model runs, and that job then ended without asking any model."""
    import threading

    from tealeaves import health, jobs, worker

    def minute():
        worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
        return health.state(conn)["down_since"]

    _chat(conn)
    wire.info = httpx.Response(503)
    jobs.enqueue(conn, "embed_sessions", {})
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    assert health.state(conn)["gateway"] and minute()  # no answer yet
    assert gate._extra_check(conn, _cfg(anonymiser__llm_sweep=True), "lan")["state"] == "down"
    wire.info, wire.at["local-embed"] = None, AWAY
    conn.execute("UPDATE jobs SET run_after = now()")
    health.check_now(conn)
    conn.commit()
    worker.loop("gpu", threading.Event(), once=True)
    assert health.state(conn)["down_since"]  # the job ended there, and asked no model
    assert minute() is None  # the gateway says where the models run, so it is back
    assert gate._extra_check(conn, _cfg(anonymiser__llm_sweep=True), "lan")["state"] == "ok"
    health.mark_down(conn, "gateway", gateway=True)
    health.mark_down(conn, "the server behind it")
    health.mark_down(conn, "gateway", gateway=True)
    assert minute()  # only a model's own answer shows that its server is back


@needs_db
def test_topics_stay_ungrouped(conn, wire):
    from tealeaves.analysis import llm_jobs
    _chat(conn)
    ctx = _llm_ctx(conn)
    topics = {f"{SECRET} {i}": {i} for i in range(20)}
    wire.at["local-embed"] = AWAY
    merged, note, why = llm_jobs._group_topics(ctx, topics, 1)
    assert merged is topics and note == {"grouping_failed": 20} and "outside your network" in why
    assert SECRET not in wire.bodies() and "/v1/embeddings" not in wire.paths()


def _topics_run(conn, pid, meanwhile=None, topics_max=1, route="outside", **scope):
    from tealeaves.analysis import llm_jobs
    ctx = _llm_ctx(conn)
    ctx.c = _cfg(analysis__topics_max=topics_max, analysis__routes={"topics": route})
    asked = []

    def run(job_type, system, user, person_ids, schema=None, answer_schema=None, session_ids=(), holds=None, small=False):
        asked.append(schema or "topics")
        if meanwhile:
            meanwhile()
        if schema == "topic_group":
            return {"name": "trips"}, route, "m"
        refs = sorted({w.rstrip(":") for w in user.split() if w[:1] == "S" and w[1:].isdigit()})
        return {"topics": [f"{SECRET} {r}" for r in refs],
                "sessions": [{"ref": r, "topics": [i]} for i, r in enumerate(refs)]}, route, "m"
    ctx.run = run
    return llm_jobs.job_topics(ctx, {"person_id": pid, **scope}), asked


SLOW = [httpx.ReadTimeout("slow"), httpx.Response(429), httpx.Response(503)]


@needs_db
@pytest.mark.parametrize("answer", SLOW)
def test_the_outside_model_is_asked_once_when_the_gateway_is_slow_at_the_last_step(conn, wire, answer):
    """Its topics are paid for, so they are stored and grouped later (#472)."""
    from tealeaves import worker
    _chat_id, pid = _chat(conn)
    wire.info = answer
    out, asked = _topics_run(conn, pid)
    assert "left ungrouped: that waits" in out["grouped"] and asked == ["topics"]
    assert out["topics"] == 4 and cfg.get_state(conn, gate.SKIPPED_KEY)
    with pytest.raises(llm_mod.ModelServerDown):  # the grouping job read nothing yet, so it waits like any other
        _topics_run(conn, pid, group=True)
    wire.info = None
    worker._queue_ungrouped(conn, _cfg(analysis__routes={"topics": "outside"}))
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'topics'").fetchone()[0] == 1
    out, asked = _topics_run(conn, pid, group=True)
    assert out["grouped"] == "4 topics grouped into 1" and asked == ["topic_group"]


def _stops():
    from tealeaves.privacy import anonymiser, names, outbound
    return [(llm_mod.PlaceUnsaid("the model gateway is too slow", alias="local-reader"), False),
            (llm_mod.ModelServerDown("the model gateway isn't answering", gateway=True), True),
            (outbound.GateShut("the privacy checks don't pass"), False),
            (anonymiser.ExtraCheckUnavailable("the extra check"), False), (names.NameModelUnavailable("no answer"), False)]


@needs_db
@pytest.mark.parametrize("error, down", _stops(), ids=lambda v: type(v).__name__)
def test_topics_are_kept_too_when_something_stops_the_naming_of_their_groups(conn, wire, error, down):
    from tealeaves import health
    _chat_id, pid = _chat(conn)
    calls = []

    def stops():
        calls.append(1)
        if len(calls) == 2:
            raise error
    out, asked = _topics_run(conn, pid, meanwhile=stops)
    assert "left ungrouped: that waits" in out["grouped"] and asked == ["topics", "topic_group"]
    assert out["topics"] == 4 and cfg.get_state(conn, gate.SKIPPED_KEY)
    assert bool(health.waiting(conn)) is down and "model_server" in out  # the worker doesn't mark it up


@needs_db
@pytest.mark.parametrize("error, passes", [(llm_mod.ModelTooSlow("no answer in 600 s"), True),
                                           (llm_mod.ModelChanged("the embedding model changed"), True),
                                           (llm_mod.LLMError("busy", status=429), True), (llm_mod.LLMError("no", status=400), False)])
def test_topics_are_grouped_later_when_the_embedding_call_fails_for_now(conn, wire, monkeypatch, error, passes):
    _chat_id, pid = _chat(conn)

    def fails(self, texts):
        raise error
    monkeypatch.setattr(llm_mod.LLM, "embed", fails)
    out, asked = _topics_run(conn, pid)
    assert "couldn't be embedded" in out["grouped"] and asked == ["topics"]
    assert bool(cfg.get_state(conn, gate.SKIPPED_KEY)) is passes
    # the job that groups them later fails like any other, so it is tried three times and then shows as failed
    cfg.set_state(conn, gate.SKIPPED_KEY, None)
    with pytest.raises(llm_mod.LLMError):
        _topics_run(conn, pid, group=True)
    assert not cfg.get_state(conn, gate.SKIPPED_KEY)


@needs_db
@pytest.mark.parametrize("error", [e for e, _ in _stops()[3:]], ids=lambda v: type(v).__name__)
def test_grouping_later_waits_for_the_privacy_checks(conn, wire, monkeypatch, error):
    from tealeaves.privacy import outbound
    _chat_id, pid = _chat(conn)
    wire.info = SLOW[0]
    _topics_run(conn, pid)
    wire.info = None

    def stops():
        raise error
    with pytest.raises(outbound.GateShut, match=str(error)):
        _topics_run(conn, pid, group=True, meanwhile=stops)
    # While every check passes it is one text that can't be read, so the try counts: a job that waited would be let go
    # at once, and ask the outside model for the other groups again each time.
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    with pytest.raises(type(error)):
        _topics_run(conn, pid, group=True, meanwhile=stops)


@needs_db
@pytest.mark.parametrize("apart", [True, False])
def test_your_own_models_topics_are_kept_while_only_the_search_models_server_is_down(conn, wire, monkeypatch, apart):
    """#533: else each try would read every summary again. With one server the job waits, as before."""
    from tealeaves import health, models
    _chat_id, pid = _chat(conn)
    cfg.set_state(conn, models.KEY, {"routes": [{"alias": a, "model": f"openai/{a}", "at": at} for a, at in (
        ("local-reader", "one"), ("local-embed", "two" if apart else "one"))]})

    def fails(self, texts):
        raise llm_mod.ModelServerDown("the model server isn't answering", alias="local-embed")
    monkeypatch.setattr(llm_mod.LLM, "embed", fails)
    if not apart:
        with pytest.raises(llm_mod.ModelServerDown):
            _topics_run(conn, pid, route="local")
        return
    out, asked = _topics_run(conn, pid, route="local")
    assert "left ungrouped: that waits" in out["grouped"] and asked == ["topics"] and out["topics"] == 4
    assert cfg.get_state(conn, gate.SKIPPED_KEY) and health.waiting(conn, "local-embed") and not health.waiting(conn)


@needs_db
def test_topics_take_their_locks_in_one_order(conn, wire, monkeypatch):
    """A person's topics, the note, the model server: two job slots that took them in another order would stop each other."""
    from tealeaves import health
    from tealeaves.analysis import llm_jobs
    _chat_id, pid = _chat(conn)
    order = []
    for where, name in ((llm_jobs, "_one_at_a_time"), (gate, "note_skipped"), (health, "mark_down")):
        monkeypatch.setattr(where, name, lambda *a, _was=getattr(where, name), _name=name: (order.append(_name), _was(*a))[1])
    wire.info = SLOW[0]
    _topics_run(conn, pid)
    assert order == ["_one_at_a_time", "note_skipped", "mark_down"]
    wire.info, order[:] = None, []

    def fails(self, texts):
        raise llm_mod.LLMError("busy", status=429)
    monkeypatch.setattr(llm_mod.LLM, "embed", fails)
    _topics_run(conn, pid)
    assert order == ["_one_at_a_time", "note_skipped"]


@needs_db
def test_a_group_name_that_waits_for_your_approval_holds_the_job_as_before(conn, wire):
    from tealeaves.privacy import outbound
    _chat_id, pid = _chat(conn)
    calls = []

    def held():
        calls.append(1)
        if len(calls) == 2:
            raise outbound.HeldForApproval(1)
    with pytest.raises(outbound.HeldForApproval):
        _topics_run(conn, pid, meanwhile=held)


@needs_db
def test_your_own_model_reads_again_when_the_gateway_is_down(conn, wire):
    """That costs nothing, and the job waits with the others until the server is back."""
    _chat_id, pid = _chat(conn)
    wire.info = httpx.ConnectError("no")
    with pytest.raises(llm_mod.ModelServerDown):
        _topics_run(conn, pid, route="local")


@needs_db
def test_topics_left_ungrouped_are_grouped_later_without_asking_for_them_again(conn, wire):
    """After an address that couldn't be looked up for a moment, also with topics from the outside model."""
    from tealeaves import worker
    _chat_id, pid = _chat(conn)
    c = _cfg(analysis__routes={"topics": "outside"})
    names = lambda: [r[0] for r in conn.execute(  # noqa: E731
        "SELECT payload->>'name' FROM findings WHERE kind = 'topic' AND superseded_by IS NULL ORDER BY id")]
    queued = lambda: [r for r in conn.execute("SELECT type, scope FROM jobs WHERE type = 'topics'")]  # noqa: E731
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    out, asked = _topics_run(conn, pid)
    assert "left ungrouped" in out["grouped"] and asked == ["topics"] and len(names()) == 4
    conn.commit()
    worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
    assert queued() == [] and cfg.get_state(conn, gate.SKIPPED_KEY)
    worker._queue_ungrouped(conn, _cfg())
    assert queued() == []  # the route changed since: the run that makes them again groups them
    worker._queue_ungrouped(conn, c)
    assert queued() == [("topics", {"person_id": pid, "group": True})]
    with pytest.raises(llm_mod.PlaceUnknown):  # it read nothing yet, so it waits
        _topics_run(conn, pid, group=True)
    wire.at["local-embed"] = AWAY
    out, asked = _topics_run(conn, pid, group=True)
    assert "left ungrouped" in out["skipped"] and asked == [] and len(names()) == 4
    wire.at["local-embed"] = HOME
    out, asked = _topics_run(conn, pid, group=True)
    assert out["grouped"] == "4 topics grouped into 1" and asked == ["topic_group"] and names() == ["trips"]
    fit, version, route, sids = conn.execute(
        """SELECT input_ref->'fit', prompt_version, route, input_ref->'session_ids' FROM findings
           WHERE kind = 'topic' AND superseded_by IS NULL""").fetchone()
    assert "grouping_failed" not in fit and fit["grouped_from"] == 4 and fit["group_model"] == "m" and "+topic_group" in version
    assert route == "outside" and len(sids) == 4
    assert "made again" in _topics_run(conn, pid, group=True)[0]["skipped"]


@needs_db
def test_grouping_later_never_puts_older_topics_back(conn, wire):
    _chat_id, pid = _chat(conn)
    wire.at["local-embed"] = AWAY
    _topics_run(conn, pid)
    wire.at["local-embed"] = HOME
    made_again = lambda: conn.execute("""UPDATE findings SET superseded_by = id WHERE kind = 'topic'""")  # noqa: E731
    out, _asked = _topics_run(conn, pid, meanwhile=made_again, group=True)  # by a job in another model slot
    assert out == {"person_id": pid, "skipped": "the topics were made again meanwhile"}
    conn.execute("UPDATE findings SET superseded_by = NULL WHERE kind = 'topic'")
    out, asked = _topics_run(conn, pid, topics_max=15, group=True)  # the setting was raised: nothing to group
    assert "few enough" in out["skipped"] and out["topics"] == 4 and asked == [] and "grouped" not in out


@needs_db
def test_grouping_later_is_tried_again_when_the_names_cant_be_embedded(conn, wire, monkeypatch):
    _chat_id, pid = _chat(conn)
    wire.at["local-embed"] = AWAY
    _topics_run(conn, pid)
    wire.at["local-embed"] = HOME

    def broken(self, texts):
        raise llm_mod.LLMError("the model is still loading", status=500)
    monkeypatch.setattr(llm_mod.LLM, "embed", broken)
    with pytest.raises(llm_mod.LLMError):
        _topics_run(conn, pid, group=True)


@needs_db
def test_a_grouping_that_waited_too_long_is_queued_again_once_the_model_is_back(conn, wire):
    import threading

    from tealeaves import jobs, worker
    _chat_id, pid = _chat(conn)
    wire.at["local-embed"] = AWAY
    _topics_run(conn, pid)
    conn.execute("UPDATE findings SET route = 'local' WHERE kind = 'topic'")
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.SKIPPED_KEY}",))
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('analysis.topics_max', '1', 'ui')")
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    jobs.enqueue(conn, "topics", {"person_id": pid, "group": True})
    conn.commit()
    for _ in range(7):
        worker.loop("gpu", threading.Event(), once=True)
        conn.execute("UPDATE jobs SET run_after = now()")
        conn.execute("UPDATE analysis_runs SET started_at = started_at - interval '10 minutes'")
        conn.commit()
    assert conn.execute("SELECT status FROM jobs WHERE type = 'topics'").fetchone()[0] == "failed"
    assert cfg.get_state(conn, gate.SKIPPED_KEY)


@needs_db
def test_a_newer_note_isnt_taken_away_with_an_earlier_one(conn, wire, monkeypatch):
    """A topics job can note that its names went without the embedding model while the worker acts on an older note."""
    from tealeaves import worker
    gate.note_skipped(conn)
    real = gate.record_embedding

    def and_a_job_writes(conn, c):
        monkeypatch.setattr(cfg, "get_state", lambda conn, key, default=None: 1.0 if key == gate.SKIPPED_KEY
                            else get_state(conn, key, default))
        return real(conn, c)
    get_state = cfg.get_state
    monkeypatch.setattr(gate, "record_embedding", and_a_job_writes)
    worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
    assert get_state(conn, gate.SKIPPED_KEY)


@needs_db
def test_long_jobs_read_a_spread_when_nothing_can_be_matched(conn, wire, monkeypatch):
    from test_retrieval import _sessions_with_vectors
    from tealeaves.analysis import retrieval
    retrieval._query_cache.clear()
    sessions = _sessions_with_vectors(conn)
    wire.at["local-embed"] = AWAY
    chosen, note = retrieval.choose(conn, llm_mod.LLM(_cfg()), "open_loops", sessions, 4)
    assert len(chosen) == 4 and note["by_match"] == 0 and note["spread"] == 4
    assert "/v1/embeddings" not in wire.paths()
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    ctx = _llm_ctx(conn)
    ctx.c, ctx.job_id = _cfg(analysis__retrieval=True, analysis__retrieval_sessions=10), 1
    many = [(n, *sessions[0][1:]) for n in range(20)]
    with pytest.raises(llm_mod.PlaceUnknown):  # back in a moment, so the job waits for a better choice
        llm_jobs._pick(ctx, "open_loops", many, None)
    monkeypatch.setattr(jobs, "waited_for_address", lambda conn, job_id: True)  # for an hour, not for ever
    chosen, note = llm_jobs._pick(ctx, "open_loops", many, None)
    assert len(chosen) == 10 and note["by_match"] == 0


@needs_db
def test_a_connected_apps_search_is_refused(conn, wire, gate_open, monkeypatch):
    from tealeaves.mcp_server import server
    _chat(conn)
    wire.at["local-embed"] = AWAY
    with pytest.raises(server.Refused, match="Search can't run: nothing was sent, because the model local-embed"):
        server.search(query=f"dinner with {SECRET}")
    assert SECRET not in wire.bodies()


# ---------------------------------------------------------------- the commands

@needs_db
@pytest.mark.parametrize("command, at", [
    (["model-bakeoff", "-n", "2"], {"local-reader": AWAY}), (["model-bakeoff", "-n", "2"], {"local-reader-alt": AWAY}),
    (["slots-check", "-n", "2"], {"local-reader": AWAY}), (["slots-check", "-n", "2"], {"local-reader": ""}),
])
def test_a_command_that_sends_conversations_as_they_are_stops_first(conn, wire, monkeypatch, command, at):
    from tealeaves.__main__ import main
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _served_at("https://8.8.8.8")))
    _seed(conn, body_me=SECRET, start=None)
    conn.execute("UPDATE sessions SET message_count = 6")
    conn.commit()
    wire.at |= at
    with pytest.raises(SystemExit, match=f"{command[0]}: nothing was sent, because .*each model must be on your network"):
        main(command)
    assert SECRET not in wire.bodies() and wire.paths() == {"/model/info"}


@needs_db
@pytest.mark.parametrize("command, checks", [("model-bakeoff", 2), ("slots-check", 1)])
def test_a_model_that_moves_out_meanwhile_gets_nothing_more(conn, wire, monkeypatch, command, checks):
    from tealeaves.__main__ import main
    _seed(conn, body_me=SECRET)
    conn.execute("UPDATE sessions SET message_count = 6")
    conn.commit()
    asked = []
    real = gate.require_on_network

    def moving(c, alias, **kw):
        asked.append(alias)
        if len(asked) == checks + 2:  # the checks at the start, then the first conversation
            wire.at["local-reader"] = AWAY
        return real(c, alias, **kw)

    monkeypatch.setattr(gate, "require_on_network", moving)
    with pytest.raises(SystemExit, match=f"{command}: .*outside your network"):
        main([command, "-n", "2"])
    assert [p for _m, p, _b in wire.sent].count("http://127.0.0.1:4000/v1/chat/completions") == 1


@needs_db
def test_a_gateway_that_misses_one_answer_doesnt_end_a_bakeoff(conn, wire, monkeypatch, capsys):
    """Nothing is sent for that conversation, which counts as failed, and the others are compared."""
    from tealeaves.__main__ import main
    _seed(conn, body_me=SECRET)
    conn.execute("UPDATE sessions SET message_count = 6")
    conn.commit()
    asked = []
    real = gate.require_on_network
    monkeypatch.setattr("tealeaves.__main__.time.sleep", lambda s: None)

    def once(c, alias, **kw):
        asked.append(alias)
        if 3 <= len(asked) <= 5:  # three times in a row, for one conversation
            raise llm_mod.ModelServerDown("the model gateway isn't answering (502)")
        return real(c, alias, **kw)

    monkeypatch.setattr(gate, "require_on_network", once)
    main(["model-bakeoff", "-n", "2"])
    assert conn.execute("SELECT count(*) FROM check_items").fetchone()[0] == 1


@needs_db
def test_a_gateway_that_stays_away_ends_a_slots_check_in_a_sentence(conn, wire, monkeypatch):
    from tealeaves.__main__ import main
    _seed(conn, body_me=SECRET)
    conn.execute("UPDATE sessions SET message_count = 6")
    conn.commit()
    asked = []
    monkeypatch.setattr("tealeaves.__main__.time.sleep", lambda s: None)
    monkeypatch.setattr(gate, "network_place", lambda c, alias, *_a: asked.append(alias) or "lan" if len(asked) < 2 else _gone())
    with pytest.raises(SystemExit, match="slots-check: the model gateway isn't answering: ReadTimeout. Run it again once"):
        main(["slots-check", "-n", "2"])


def _gone():
    raise llm_mod.ModelServerDown("the model gateway isn't answering: ReadTimeout", gateway=True)


# ---------------------------------------------------------------- the worker's record, and what the pages say

@needs_db
def test_the_worker_records_where_the_embedding_model_runs_and_indexes_once_it_is_back(conn, wire, monkeypatch):
    import threading

    from tealeaves import health, jobs, model_test, worker
    monkeypatch.setattr(model_test, "after_change", lambda conn, c: None)  # it queues a test of each model (#392)
    _chat(conn)
    c = cfg.Config.load(conn)
    waiting = lambda: [r[0] for r in conn.execute("SELECT type FROM jobs WHERE status = 'pending'")]  # noqa: E731

    def minute():
        worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
        return gate.embedding_refused(conn, c)

    assert gate.embedding_refused(conn, c) is None  # nothing recorded yet: the calls look for themselves
    assert minute() is None and waiting() == []
    wire.at["local-embed"] = AWAY
    assert minute() == "outside" and waiting() == []
    wire.at["local-embed"] = ""
    assert minute() == "unlisted"
    wire.at["local-embed"] = "http://embedder.internal:8080/v1"
    assert minute() == "unknown"
    wire.info = httpx.Response(401)
    assert minute() == "unlisted"
    wire.info = httpx.Response(502)
    assert minute() == "unlisted"  # no answer: the record stands until it is too old
    wire.info = None
    jobs.enqueue(conn, "embed_sessions", {})
    conn.commit()
    assert worker.loop("gpu", threading.Event(), once=True) == 1 and waiting() == []  # nothing sent, and not tried again
    assert health.state(conn)["last_ok"] is None  # no model answered
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.EMBED_KEY}",))  # the record went meanwhile
    conn.commit()
    wire.at["local-embed"] = HOME
    assert minute() is None and waiting() == ["embed_sessions"]
    conn.execute("DELETE FROM jobs")
    assert minute() is None and waiting() == []  # once
    _place(conn, place="outside", alias="another")
    assert gate.embedding_refused(conn, c) is None  # about another model
    _place(conn, place="outside", at=time.time() - gate.RECORD_MAX_SECONDS - 5)
    assert gate.embedding_refused(conn, c) is None  # the worker stopped recording


@needs_db
@pytest.mark.parametrize("rec, says", [({"place": "outside"}, "runs at an address outside your network"),
                                       ({"place": "unlisted"}, "say where the embedding model"),
                                       ({"place": "unknown"}, "be looked up from here"),
                                       ({"place": "gateway"}, "The model gateway, which passes text on")])
def test_status_ask_and_settings_say_why(conn, monkeypatch, rec, says):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    _chat(conn)
    _place(conn, **rec)
    client = TestClient(app)
    status = client.get("/status").text
    assert "Questions and search by meaning are off." in status and says in status
    page = client.get("/ask").text
    assert "Questions can&#39;t be answered now." in page and says in page
    assert '<button class="primary" disabled>Ask</button>' in page and "Nothing is sent to the embedding model now, so Ask can't find " in page
    refused = client.post("/ask", data={"question": "When did we plan lunch?"})
    assert refused.status_code == 422 and "this one wasn&#39;t saved" in refused.text
    assert "When did we plan lunch?" in refused.text  # what was typed is kept in the form
    assert conn.execute("SELECT count(*) FROM questions").fetchone()[0] == 0
    page = client.get("/settings/models").text
    assert "nothing is sent to it, and questions and search by meaning are off" in page
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")  # switched off: nothing is missing, so no notice
    assert "search by meaning are off" not in client.get("/status").text + client.get("/settings/models").text
    monkeypatch.delenv("TEALEAVES__ANALYSIS__EMBEDDINGS")
    _place(conn)
    assert "search by meaning are off" not in client.get("/status").text + client.get("/settings/models").text
    page = client.get("/ask").text
    assert '<button class="primary">Ask</button>' in page and "Ask can't find" not in page
