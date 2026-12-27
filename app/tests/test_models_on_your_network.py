"""Models that read names must be on your network (#408): the embedding model, model-bakeoff's and slots-check's
models, and the model server's token counter. Every request the app makes is recorded here in place of being sent, so
each test can say what left: with a model at an outside address, or one the gateway doesn't place, nothing that holds
a word of the chats. Invented names only. The database tests need DATABASE_URL (see conftest.py).
"""
import json
import time

import httpx
import pytest

from test_cov_llm_jobs import _cfg, _ctx, _seed, _summarise, needs_db

from tealeaves import config as cfg
from tealeaves import llm as llm_mod
from tealeaves import runs
from tealeaves.privacy import gate

HOME, AWAY = "http://192.168.1.20:8080/v1", "https://8.8.8.8/v1"
SECRET = "Wilhelmina Quaresma"  # an invented name in every text that must stay here


class Wire:
    """What the app puts on the network, answered as the model gateway and a model server would."""

    def __init__(self, embed=HOME, reader=HOME, alt=HOME):
        self.sent, self.at = [], {"local-embed": embed, "local-reader": reader, "local-reader-alt": alt}
        self.info = None  # an answer of its own to /model/info: a response, or an exception to raise

    def __call__(self, request):
        body = request.content.decode()
        self.sent.append((request.method, str(request.url), body))
        path = request.url.path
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
    client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}])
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
    from tealeaves.api import settings_page
    rows = dict((what, now) for what, now, _keys in settings_page.server_rows(_cfg(), "gateway"))
    assert "the gateway is at an address outside your network, so it reads stand-ins only" in rows["Summary model"]
    assert "the gateway is at an address outside your network, so nothing is sent" in rows["Outside and embedding models"]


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
    client.chat(client.local_alias, [{"role": "user", "content": "Person_001"}])
    assert way == {"straight": [], "by proxy": ["/v1/chat/completions"]}


def test_text_with_names_waits_when_only_the_proxy_could_find_the_gateway(proxied, monkeypatch):
    """Also for a moment, as while its container is replaced: the text would hold names by then."""
    way, _find = proxied
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.internal:4000/v1")
    client = llm_mod.LLM(_cfg())
    client.chat(client.local_alias, [{"role": "user", "content": SECRET}])
    assert way == {"straight": ["/v1/chat/completions"], "by proxy": []}  # a real one isn't found that way
    client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}])
    runs.litellm_routes(_cfg())  # nor is the gateway's key sent that way
    assert way == {"straight": ["/v1/chat/completions"] * 2 + ["/model/info"], "by proxy": []}


def test_the_gateways_way_can_change_while_it_is_used(proxied, monkeypatch):
    way, _find = proxied
    place = ["lan"]
    monkeypatch.setattr(gate, "gateway_place", lambda c: place[0])
    client = llm_mod.LLM(_cfg())
    for place[0] in ("lan", "outside", "unknown"):
        client.chat(client.outside_alias, [{"role": "user", "content": "Person_001"}])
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


@needs_db
@pytest.mark.parametrize("said, place, read", [
    ({}, "unknown", False), ({"data": None}, "unknown", False), ({"data": {"local-reader": {}}}, "unknown", False),
    (["local-reader"], "unknown", False), ({"data": ["local-reader"]}, "unknown", False), (None, "unknown", False),
    ({"data": [{"litellm_params": "ollama/x"}]}, "unknown", False), ("<html>", "unknown", False), (404, "unknown", False),
    ({"data": []}, "outside", False), ({"data": [{"model_name": "another"}]}, "outside", False),
    ({"data": [{"model_name": "*", "litellm_params": {"model": "ollama/*"}}]}, "outside", False),
    ({"data": [{"model_name": "anthropic/*", "litellm_params": {"model": "anthropic/*"}}]}, "outside", False),
    ({"data": [{"model_name": "*", "litellm_params": {"model": "openai/*"}}]}, "outside", True)])
def test_an_older_record_doesnt_outlive_an_answer(conn, monkeypatch, said, place, read):
    """The gateway answered without a list, or doesn't list your own model: "on your network" ends at once (#467). Only
    a route that takes any name can have let the model read something at an outside address."""
    answer = {"text": said} if said == "<html>" else {"json": said}
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        said if isinstance(said, int) else 200, request=httpx.Request("GET", url), **answer))
    c = _cfg()
    cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader",
                                         "at": time.time()})
    conn.commit()
    assert gate.record_place(conn, c) == gate.record_place(conn, c) == place
    assert cfg.get_state(conn, gate.PLACE_KEY)["place"] == place
    assert bool(cfg.get_state(conn, gate.WAS_OUTSIDE_KEY)) == gate.were_outside(conn, c) == read
    conn.commit()
    gate._forget_place()
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "sk-test")
    assert gate.reader_place(c) == place


@needs_db
def test_a_model_that_isnt_listed_read_nothing_whatever_the_gateway_says_next(conn, monkeypatch):
    says = [httpx.Response(200, json={"data": []})]

    def get(url, **kw):
        says[0].request = httpx.Request("GET", url)
        return says[0]
    monkeypatch.setattr(httpx, "get", get)
    c = _cfg()
    assert gate.record_place(conn, c) == "outside" and not gate.were_outside(conn, c)
    says[0] = httpx.Response(403)
    assert gate.record_place(conn, c) == "outside" and not gate.were_outside(conn, c)
    monkeypatch.setattr(gate, "reader_outside", lambda c: True)
    assert gate.were_outside(conn, _cfg(analysis={"models": {"local": "another"}}))  # the record isn't about this one


@needs_db
@pytest.mark.parametrize("answer", [httpx.Response(403), httpx.Response(200, json={}), None])
def test_a_model_outside_stays_outside_until_the_gateway_says_otherwise(conn, monkeypatch, answer):
    """Not knowing where it runs mustn't let it read names again."""
    c, listed = _cfg(), {"data": [{"model_name": "local-reader", "litellm_params": {"model": "openai/x", "api_base": AWAY}}]}
    says = [httpx.Response(200, json=listed)]

    def get(url, **kw):
        if says[0] is None:
            raise httpx.ConnectError("refused")
        says[0].request = httpx.Request("GET", url)
        return says[0]
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "sk-test")
    assert gate.record_place(conn, c) == "outside"
    conn.commit()
    says[0] = answer
    assert gate.record_place(conn, c) == (None if answer is None else "outside")
    conn.commit()
    gate._forget_place()
    assert gate.reader_place(c) == "outside"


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
def test_a_gateway_that_is_back_opens_the_gate_again(conn, wire):
    """It was down when a job asked where the model runs, and that job then ended without asking any model."""
    import threading

    from tealeaves import health, jobs, worker

    def minute():
        worker._pass("cpu", conn, True, False, {"budget_checked": 0.0, "embedding_checked": time.time()})
        return health.state(conn)["down_since"]

    _chat(conn)
    wire.info = httpx.Response(429)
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


def _topics_run(conn, pid, meanwhile=None, topics_max=1, **scope):
    from tealeaves.analysis import llm_jobs
    ctx = _llm_ctx(conn)
    ctx.c = _cfg(analysis__topics_max=topics_max, analysis__routes={"topics": "outside"})
    asked = []

    def run(job_type, system, user, person_ids, schema=None, answer_schema=None, session_ids=()):
        asked.append(schema or "topics")
        if meanwhile:
            meanwhile()
        if schema == "topic_group":
            return {"name": "trips"}, "outside", "m"
        refs = sorted({w.rstrip(":") for w in user.split() if w[:1] == "S" and w[1:].isdigit()})
        return {"topics": [f"{SECRET} {r}" for r in refs],
                "sessions": [{"ref": r, "topics": [i]} for i, r in enumerate(refs)]}, "outside", "m"
    ctx.run = run
    return llm_jobs.job_topics(ctx, {"person_id": pid, **scope}), asked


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

    def moving(c, alias):
        asked.append(alias)
        if len(asked) == checks + 2:  # the checks at the start, then the first conversation
            wire.at["local-reader"] = AWAY
        return real(c, alias)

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

    def once(c, alias):
        asked.append(alias)
        if 3 <= len(asked) <= 5:  # three times in a row, for one conversation
            raise llm_mod.ModelServerDown("the model gateway isn't answering (502)")
        return real(c, alias)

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
    monkeypatch.setattr(gate, "network_place", lambda c, alias: asked.append(alias) or "lan" if len(asked) < 2 else _gone())
    with pytest.raises(SystemExit, match="slots-check: the model gateway isn't answering: ReadTimeout. Run it again once"):
        main(["slots-check", "-n", "2"])


def _gone():
    raise llm_mod.ModelServerDown("the model gateway isn't answering: ReadTimeout", gateway=True)


# ---------------------------------------------------------------- the worker's record, and what the pages say

@needs_db
def test_the_worker_records_where_the_embedding_model_runs_and_indexes_once_it_is_back(conn, wire, monkeypatch):
    import threading

    from tealeaves import health, jobs, worker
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
    _chat(conn)
    _place(conn, **rec)
    client = TestClient(app)
    status = client.get("/status").text
    assert "Questions and search by meaning are off." in status and says in status
    page = client.get("/ask").text
    assert "Questions can&#39;t be answered now." in page and says in page
    assert '<button class="primary" disabled>Ask</button>' in page and "once the worker has indexed them" not in page
    refused = client.post("/ask", data={"question": "When did we plan lunch?"})
    assert refused.status_code == 422 and "this one wasn&#39;t saved" in refused.text
    assert "When did we plan lunch?" in refused.text  # what was typed is kept in the form
    assert conn.execute("SELECT count(*) FROM questions").fetchone()[0] == 0
    server = client.get("/settings/server").text
    assert "nothing is sent to it, and questions and search by meaning are off" in server
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")  # switched off: nothing is missing, so no notice
    assert "search by meaning are off" not in client.get("/status").text + client.get("/settings/server").text
    monkeypatch.delenv("TEALEAVES__ANALYSIS__EMBEDDINGS")
    _place(conn)
    assert "search by meaning are off" not in client.get("/status").text + client.get("/settings/server").text
    page = client.get("/ask").text
    assert '<button class="primary">Ask</button>' in page and "once the worker has indexed them" in page
