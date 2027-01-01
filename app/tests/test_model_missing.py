"""A model that its server doesn't have (#428), and two model servers of which one is down (#533): which jobs wait, that they
use up no tries and go on by themselves, and what the pages say. A small server stands in for the model gateway."""
import json
import os
import re
import threading
import time
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tealeaves import config as cfg
from tealeaves import health, jobs, model_download, model_test, models, runs, worker
from tealeaves import llm as llm_mod
from tealeaves.llm import LLM, LLMError, ModelMissing, ModelServerDown

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs a database")
ONE, TWO = "http://192.168.1.20:8080/v1", "http://192.168.1.22:8080/v1"
GONE = (404, 'litellm.NotFoundError: OpenAIException - {"message": "The model `%s` does not exist.", "code": 404}')
DOWN = (500, "litellm.InternalServerError: Cannot connect to host")


class Gateway:
    """Leads the reader and the search model to servers of their own, and answers for each with what `says` has for it."""

    def __init__(self):
        self.at = {"local-reader": ONE, "local-embed": TWO}
        self.model = {"local-reader": "openai/reader", "local-embed": "openai/embedder"}
        self.says: dict[str, tuple[int, str]] = {}
        self.asked: list[str] = []
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, body, status=200):
                body = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.answer({"data": [{"model_name": a, "litellm_params": {"model": m, "api_base": me.at[a]}}
                                      for a, m in me.model.items()]})

            def do_POST(self):
                alias = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
                me.asked.append(alias)
                if alias in me.says:
                    self.answer(me.says[alias][1], me.says[alias][0])
                elif self.path.endswith("/embeddings"):
                    self.answer({"data": [{"index": 0, "embedding": [1.0] * 1024}]})
                else:
                    self.answer({"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {}})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"


@pytest.fixture
def gateway(monkeypatch):
    g = Gateway()
    monkeypatch.setenv("LLM_BASE_URL", g.url)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(runs, "bundled_models", lambda: {})
    monkeypatch.setattr(runs, "read_model_server", lambda c: None)   # the servers' own lists aren't known
    yield g
    g.http.shutdown()
    g.http.server_close()


@pytest.fixture
def work(conn, gateway, monkeypatch):
    """A worker whose jobs only ask the models that they need, and run(minutes later) for the GPU queue's passes."""
    def job(conn, c, llm, job_id, job_type, scope, **_kw):
        if job_type in ("embed_sessions", "ask") or scope.get("group"):
            llm.embed(["x"])
        if job_type != "embed_sessions":
            # one that the gateway doesn't place gets stand-ins (#480)
            llm.chat("local-reader", [{"role": "user", "content": "x"}], with_names=bool(gateway.at["local-reader"]))
        return {}
    monkeypatch.setattr(worker, "run_job", job)
    monkeypatch.setattr(worker, "start_run", lambda *a: None)

    def run(later=False):
        if later:   # as after a minute
            conn.execute("UPDATE jobs SET run_after = now()")
            health.check_now(conn)
        models.record(conn, cfg.Config.load(conn))
        conn.commit()
        gateway.asked.clear()
        worker.loop("gpu", threading.Event(), once=True)
        return gateway.asked[:]
    return run


def _queue(conn, *kinds):
    ids = {k: jobs.enqueue(conn, k.split(":")[0], {"group": True} if ":" in k else {"n": k}) for k in kinds}
    conn.commit()
    return lambda: {k: conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (i,)).fetchone() for k, i in ids.items()}


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", TestClient(app).get(path).text)))


@needs_db
def test_the_jobs_of_the_server_that_is_up_go_on_without_a_pause(conn, gateway, work):
    gateway.says["local-embed"] = DOWN
    now = _queue(conn, "embed_sessions", "session_summary", "ask", "topics", "topics:group", "open_loops")
    asked = work()
    assert asked == ["local-embed", "local-reader", "local-reader", "local-reader"]   # the search model once, not for each job
    got = now()
    assert {k for k, v in got.items() if v[0] == "done"} == {"session_summary", "topics", "open_loops"}
    assert {v for k, v in got.items() if k in ("embed_sessions", "ask", "topics:group")} == {("pending", 0)}
    assert not health.waiting(conn) and health.waiting(conn, "local-embed")
    assert health.state(conn)["down_since"] is None and health.state(conn, "local-embed")["down_since"]
    page = _page("/status")
    assert "Questions and search by meaning are paused: the search model embedder isn't answering." in page
    assert "Summaries are paused" not in page
    roles = {r.id: r for r in models.roles(conn, cfg.Config.load(conn))}
    assert roles["embeddings"].note == models.SERVER_DOWN and models.SERVER_DOWN not in roles["reader"].note
    # A summary that works doesn't mark the other server up
    since = health.state(conn, "local-embed")["down_since"]
    _queue(conn, "person_labels")
    assert work() == ["local-reader"] and health.state(conn, "local-embed")["down_since"] == since
    gateway.says.clear()
    work(later=True)
    assert {v[0] for v in now().values()} == {"done"} and health.state(conn, "local-embed")["down_since"] is None


@needs_db
def test_the_reading_models_server_down_leaves_the_search_model_at_work(conn, gateway, work):
    gateway.says["local-reader"] = DOWN
    now = _queue(conn, "ask", "session_summary", "embed_sessions")
    work()
    assert {k: v[0] for k, v in now().items()} == {"ask": "pending", "session_summary": "pending", "embed_sessions": "done"}
    assert "Summaries are paused: the language model reader isn't answering." in _page("/")
    assert "search model embedder isn't" not in _page("/status")


@needs_db
@pytest.mark.parametrize("known", [True, False])
def test_with_one_server_everything_waits_as_before(conn, gateway, work, known):
    """Whatever path its two addresses have, and also where the gateway doesn't say where a model runs."""
    gateway.at = {"local-reader": "http://192.168.1.20:8080", "local-embed": ONE}
    gateway.says = {"local-reader": DOWN}
    if not known:
        gateway.at["local-reader"] = ""
    now = _queue(conn, "session_summary", "embed_sessions", "ask")
    assert set(work()) == {"local-reader"} and set(now().values()) == {("pending", 0)}
    page = _page("/status")
    assert page.count("Summaries are paused: the model server isn't answering.") == 1 and "isn't answering. Nothing" in page
    gateway.says.clear()
    work(later=True)
    assert {v[0] for v in now().values()} == {"done"} and "are paused" not in _page("/status")


@needs_db
def test_the_gateway_down_pauses_everything(conn, gateway, work, monkeypatch):
    work()
    now = _queue(conn, "session_summary", "embed_sessions")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")
    worker.loop("gpu", threading.Event(), once=True)
    assert set(now().values()) == {("pending", 0)}
    assert health.waiting(conn) and health.waiting(conn, "local-embed") and health.state(conn)["gateway"]
    assert _page("/status").count("Summaries are paused: the model server isn't answering.") == 1
    monkeypatch.setenv("LLM_BASE_URL", gateway.url)
    # A model's server that fails shows that the gateway is back
    gateway.says["local-embed"] = DOWN
    work(later=True)
    assert {k: v[0] for k, v in now().items()} == {"session_summary": "done", "embed_sessions": "pending"}


@needs_db
def test_jobs_wait_for_a_model_that_isnt_there_and_start_by_themselves(conn, gateway, work):
    gateway.model["local-reader"] = "ollama_chat/reader:14b"
    gateway.at["local-reader"] = "http://192.168.1.20:11434"
    # LiteLLM can word it as a lost connection
    gateway.says["local-reader"] = (500, "litellm.APIConnectionError: OllamaException - {\"error\":\"model 'reader:14b' not found\"}")
    now = _queue(conn, "session_summary", "embed_sessions", "topics")
    for _minute in range(5):   # more than a job has tries
        assert work(later=True).count("local-reader") == 1
    assert now() == {"session_summary": ("pending", 0), "embed_sessions": ("done", 1), "topics": ("pending", 0)}
    assert health.state(conn)["down_since"] is None and health.missing(conn, "local-reader") == "reader:14b"
    for path in ("/", "/status"):
        page = _page(path)
        assert "The model server doesn't have the language model reader:14b. Summaries, ratings and questions wait for it" in page
        assert "Download it there with: ollama pull reader:14b" in page and "Summaries are paused" not in page
    note = {r.id: r for r in models.roles(conn, cfg.Config.load(conn))}["reader"].note
    assert note == "The model server doesn't have this model. Download it there with ollama pull reader:14b"
    gateway.says.clear()
    work(later=True)
    assert {v[0] for v in now().values()} == {"done"} and health.missing(conn, "local-reader") is None
    assert "doesn't have the language model" not in _page("/status")


@needs_db
def test_the_wait_ends_when_the_list_has_the_model_or_another_one_is_set(conn, gateway, work, monkeypatch):
    c = cfg.Config.load(conn)
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", ONE))
    there = {"other": {}, "another": {}}
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "openai", "models": there})
    gateway.says["local-reader"] = (GONE[0], GONE[1] % "reader")
    now = _queue(conn, "session_summary")
    work()
    assert now()["session_summary"] == ("pending", 0) and health.waiting(conn, "local-reader")
    assert "Check the name, which is LLM_READER in .env, or add the model there." in _page("/status") \
        or "Check the name, which is the local-reader entry in" in _page("/status")
    models.record(conn, c)
    assert health.waiting(conn, "local-reader")   # looked again at once, and it still isn't there
    there["reader"] = {}
    models.record(conn, c)
    assert not health.waiting(conn, "local-reader") and health.missing(conn, "local-reader") is None
    health.mark_missing(conn, "local-reader", "reader")
    gateway.model["local-reader"] = "openai/another"
    models.record(conn, c)
    assert health.missing(conn, "local-reader") is None


@needs_db
def test_a_new_install_without_models_says_so_before_there_is_a_job(conn, gateway, monkeypatch):
    """From the list of an Ollama of your own, within the worker's first minute."""
    c = cfg.Config.load(conn)
    for alias, name in (("local-reader", "ollama_chat/reader:14b"), ("local-embed", "ollama/embedder")):
        gateway.model[alias], gateway.at[alias] = name, "http://192.168.1.20:11434"
    monkeypatch.setattr(runs, "model_server", lambda c: ("ollama", "http://192.168.1.20:11434"))
    have = {}
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "ollama", "models": have})
    models.record(conn, c)
    assert [(s["kind"], s["model"], s["command"]) for s in models.stops(conn, c)] == [
        ("missing", "reader:14b", "ollama pull reader:14b"), ("missing", "embedder", "ollama pull embedder")]
    assert models.stopped(conn, c, "ask") == ("For the language model reader:14b, which the model server doesn't have. "
                                              "The notice on Status says how it gets there.")
    assert models.held(conn, c) == set()   # nothing has been refused yet
    have |= {"reader:14b": "d", "embedder:latest": "d"}
    models.record(conn, c)
    assert models.stops(conn, c) == []


@needs_db
def test_the_bundled_ollamas_models_come_by_themselves_and_a_download_that_failed_has_the_command(conn, gateway, monkeypatch):
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "ollama", "models": {}})
    c = cfg.Config.load(conn)
    for alias in gateway.at:
        gateway.model[alias], gateway.at[alias] = f"ollama/{alias[6:]}", runs.BUNDLED_OLLAMA
    models.record(conn, c)
    assert [(s["model"], s["fix"], s["command"]) for s in models.stops(conn, c)] == [
        ("reader", models.COMES, ""), ("embed", models.COMES, "")]
    cfg.set_state(conn, model_download.KEY, {"model": None, "next": [], "done": 0, "total": 0, "failed": {"reader": "no internet"},
                                             "for": {"reader": ["reading"], "embed": ["search"]}, "at": time.time()})
    conn.commit()
    assert models.stops(conn, c) == []   # the download's own notice says it
    assert "To download it yourself: docker compose exec ollama ollama pull reader" in _page("/status")


def _says(monkeypatch, gateway, status, text, has, alias="local-reader"):
    monkeypatch.setattr(models, "listed", lambda c, routes: has)
    gateway.says[alias] = (status, text)
    llm = LLM(cfg.Config(cfg.DEFAULTS))
    with pytest.raises(LLMError) as e:
        llm.chat(alias, [{"role": "user", "content": "x"}]) if alias == "local-reader" else llm.embed(["x"])
    return type(e.value)


@pytest.mark.parametrize("status, text, has, expected", [
    (404, GONE[1] % "reader", None, ModelMissing),
    (404, GONE[1] % "reader", False, ModelMissing),
    (404, GONE[1] % "reader", True, LLMError),                                  # its list has it: something else is wrong
    (400, "{\"error\":{\"message\":\"model 'reader' not found\"}}", None, ModelMissing),   # llama-server's router
    (404, "model \\\"reader:latest\\\" not found, try pulling it first", None, ModelMissing),
    (404, "{\"code\": \"model_not_found\"}", False, ModelMissing),
    (404, "{\"code\": \"model_not_found\"}", None, LLMError),                   # it doesn't say which
    (404, "The model `reader` does not exist or you do not have access to it.", None, LLMError),   # it may be the key
    (404, "The model `another` does not exist.", None, LLMError),
    (404, "Not Found", False, LLMError),
    (401, GONE[1] % "reader", False, LLMError),
    (500, "failed to load model reader: file not found", None, LLMError),
    (503, GONE[1] % "reader", False, ModelServerDown),
])
def test_only_an_answer_that_surely_says_so_means_that_the_model_is_missing(monkeypatch, gateway, status, text, has, expected):
    assert _says(monkeypatch, gateway, status, text, has) is expected
    assert _says(monkeypatch, gateway, status, text.replace("reader", "embedder"), has, "local-embed") is expected


def test_a_models_own_servers_list_is_asked(monkeypatch, gateway):
    c = cfg.Config(cfg.DEFAULTS)
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", ONE))
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "openai", "models": {"reader": {}, "x": {}}})
    monkeypatch.setattr(runs, "bundled_models", lambda: {"x:latest": "d"})

    def has(model, at):
        return {"alias": "local-reader", "model": model, "api_base": at}
    here, gone, elsewhere = has("openai/reader", ONE), has("openai/gone", ONE), has("openai/reader", TWO)
    assert [models.listed(c, r) for r in ([here], [gone], [elsewhere], [here, gone], [here, elsewhere], [])] == [
        True, False, None, False, None, None]
    assert models.listed(c, [has("ollama/x", runs.BUNDLED_OLLAMA)]) is True
    assert models.listed(c, [has("ollama/y", runs.BUNDLED_OLLAMA)]) is False

    def refused(c):
        raise ValueError("no such kind")
    monkeypatch.setattr(runs, "model_server", refused)
    assert models.listed(c, [here]) is None


@needs_db
def test_the_automatic_test_finds_a_missing_model_and_looks_again(conn, gateway, monkeypatch):
    """A server whose list isn't known: the worker's own test, in the first minute, is what finds it."""
    c = cfg.Config.load(conn)
    models.record(conn, c)
    gateway.says["local-embed"] = (GONE[0], GONE[1] % "embedder")
    got = model_test.run(conn, c, "embeddings", 0, auto=True)
    assert [s["text"] for s in got["steps"] if s["ok"] is False] == [
        "The model server doesn't have this model. Check the name, or add the model there."]
    assert health.missing(conn, "local-embed") == "embedder"
    monkeypatch.setattr(model_test, "AUTO", ("embeddings",))
    for ago, wanted in ((0, 0), (model_test.RETRY_SECONDS + 1, 1)):
        cfg.set_state(conn, model_test.KEY, {"embeddings": {**got, "at": time.time() - ago}})
        model_test.after_change(conn, c)
        assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'model_test'").fetchone()[0] == wanted
    gateway.says.clear()
    assert model_test.run(conn, c, "embeddings", 0)["ok"] and health.missing(conn, "local-embed") is None


@needs_db
def test_what_is_known_of_a_server_goes_with_its_address(conn, gateway):
    c = cfg.Config.load(conn)
    models.record(conn, c)
    health.mark_down(conn, "refused", False, "local-embed")
    gateway.at["local-embed"] = "http://192.168.1.23:8080/v1"
    models.record(conn, c)
    gateway.at["local-embed"] = TWO
    models.record(conn, c)
    assert health.state(conn, "local-embed")["down_since"] is None
    assert models.address_mark({"api_base": "http://[fd00::1:8080/v1"}) == "" == models.address_mark({})


@needs_db
def test_a_server_that_answered_in_a_job_that_stopped_at_the_other_is_up(conn, gateway, work):
    models.record(conn, cfg.Config.load(conn))
    health.mark_down(conn, "refused", False, "local-embed")
    gateway.says["local-reader"] = DOWN
    _queue(conn, "ask")
    work(later=True)
    assert health.state(conn, "local-embed")["down_since"] is None and health.state(conn)["down_since"]


@needs_db
def test_failed_jobs_stand_with_what_stops_the_work_on_overview(conn, monkeypatch):
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, last_error) VALUES ('gpu', 'topics', 't', 'failed', 'boom')")
    conn.commit()
    page = _page("/")
    assert page.index("1 job failed and needs a look. Status says why, and lets you try again.") < page.index("In the last 7 days")
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    assert "Status says why, and lets you try again." not in _page("/")


@needs_db
def test_a_server_that_goes_down_after_it_lacked_a_model_is_said_to_be_down(conn, gateway, work):
    gateway.at["local-embed"] = ONE   # one server for both
    gateway.says = {"local-reader": (GONE[0], GONE[1] % "reader")}
    now = _queue(conn, "session_summary", "embed_sessions")
    work()
    assert now() == {"session_summary": ("pending", 0), "embed_sessions": ("done", 1)}
    gateway.says = {"local-reader": DOWN}
    work(later=True)
    assert health.missing(conn, "local-reader") is None
    assert [(s["kind"], s["model"]) for s in models.stops(conn, cfg.Config.load(conn))] == [("model", "")]
    # The search model finds the server down while the reading model is still known to be missing: both are said
    health.mark_missing(conn, "local-reader", "reader")
    health.mark_down(conn, "refused", False, "local-embed")
    assert [s["kind"] for s in models.stops(conn, cfg.Config.load(conn))] == ["missing", "model"]


@needs_db
def test_what_was_noted_before_the_server_was_known_doesnt_hide_its_own_state(conn, gateway, work):
    """As when an update runs while a server is down, or in a new install's first minute."""
    health.mark_down(conn, "refused", False, "local-embed")   # nothing is recorded yet
    now = _queue(conn, "ask", "embed_sessions", "topics:group", "session_summary")
    gateway.says["local-embed"] = DOWN
    for _minute in range(2):
        asked = work(later=True)
        assert asked.count("local-embed") == 1
    assert now()["session_summary"][0] == "done" and health.waiting(conn, "local-embed") and not health.waiting(conn)


@needs_db
def test_the_gate_is_shut_while_the_model_of_the_extra_check_is_missing(conn, gateway):
    from tealeaves.privacy import gate
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"llm_sweep": True}}))
    assert gate._extra_check(conn, c, "lan")["ok"]
    health.mark_missing(conn, "local-embed", "embedder")   # it doesn't read the text
    assert gate._extra_check(conn, c, "lan")["ok"]
    health.mark_missing(conn, "local-reader", "reader")
    assert gate._extra_check(conn, c, "lan") == {"key": "extra_check", "ok": False, "state": "down"}
    health.found(conn, "local-reader")
    assert gate._extra_check(conn, c, "lan")["ok"]


@needs_db
@pytest.mark.parametrize("says, there", [
    ((500, "out of memory"), True), ((401, "wrong key"), False), ((404, "no such page"), False), ((429, "too many"), False), (DOWN, False)])
def test_a_model_that_is_back_but_fails_is_no_longer_said_to_be_missing(conn, gateway, says, there):
    """Its jobs would wait for good, and the notice would be untrue."""
    c = cfg.Config.load(conn)
    models.record(conn, c)
    health.mark_missing(conn, "local-embed", "embedder")
    gateway.says["local-embed"] = says
    assert not model_test.run(conn, c, "embeddings", 0, auto=True)["ok"]
    assert (health.missing(conn, "local-embed") is None) is there


@needs_db
@pytest.mark.parametrize("on", [True, False])
def test_a_search_model_that_only_the_readings_use_has_its_notice(conn, gateway, on):
    """Search by meaning is off, and follow-ups still ask the search model which conversations to read."""
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"retrieval": on, "embeddings": False}}))
    models.record(conn, c)
    health.mark_missing(conn, "local-embed", "embedder")
    assert [(s["kind"], s["model"]) for s in models.stops(conn, c)] == ([("missing", "embedder")] if on else [])
    health.found(conn, "local-embed")
    health.mark_down(conn, "refused", False, "local-embed")
    assert [s["kind"] for s in models.stops(conn, c)] == (["model"] if on else [])


@needs_db
def test_a_missing_reader_is_looked_for_again_when_only_jobs_behind_the_gate_wait(conn, gateway, monkeypatch):
    c = cfg.Config.load(conn)
    models.record(conn, c)
    monkeypatch.setattr(model_test, "AUTO", ("reader",))
    route = models.recorded(conn)["local-reader"]
    for ago, wanted in ((0, 0), (model_test.RETRY_SECONDS + 1, 1)):   # its last test passed, before the model went
        cfg.set_state(conn, model_test.KEY, {"reader": {"of": f"{route['model']} {route['server']}", "at": time.time() - ago, "steps": []}})
        health.mark_missing(conn, "local-reader", "reader")
        model_test.after_change(conn, c)
        assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'model_test'").fetchone()[0] == wanted


@needs_db
def test_the_list_of_your_own_ollama_tells_the_gate_too(conn, gateway, monkeypatch):
    """No job of the reader's own may have asked for it, when all of them go to the outside model."""
    at = "http://192.168.1.20:11434"
    gateway.at["local-reader"], gateway.model["local-reader"] = at, "ollama_chat/reader:14b"
    monkeypatch.setattr(runs, "model_server", lambda c: ("ollama", at))
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "ollama", "models": {"other:7b": "d"}})
    c = cfg.Config.load(conn)
    assert not model_test.run(conn, c, "reader", 0, auto=True)["ok"]
    assert health.missing(conn, "local-reader") == "reader:14b" and gateway.asked == []


@needs_db
@pytest.mark.parametrize("on", [True, False])
def test_readings_that_search_first_wait_with_the_search_model(conn, gateway, monkeypatch, on):
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"retrieval": on}}))
    models.record(conn, c)
    more = {"open_loops", "person_labels", "self_profile"}
    base = {"embed_sessions", "embed_passages", "prepare_for_apps", "ask", jobs.GROUPING}
    assert models.held(conn, c) == set()
    health.mark_down(conn, "refused", False, "local-embed")
    assert models.held(conn, c) == (base | more if on else base)
    assert models.stops(conn, c)[0]["also"] is on
    health.mark_ok(conn, "local-embed")
    cfg.set_state(conn, model_download.KEY, {"for": {"embedder": ["search"]}, "failed": {}, "model": "embedder", "next": [],
                                             "done": 0, "total": 0, "at": time.time()})
    assert models.held(conn, c) == (base | more if on else base)
    monkeypatch.setattr("tealeaves.analysis.retrieval.on", lambda c: on)
    conn.commit()
    assert ("Follow-ups, ratings and your profile wait too" in _page("/status")) is on


@needs_db
def test_a_server_that_answered_in_a_job_that_stopped_at_a_missing_model_is_up(conn, gateway, work):
    models.record(conn, cfg.Config.load(conn))
    health.mark_down(conn, "refused", False, "local-embed")
    gateway.says["local-reader"] = (GONE[0], GONE[1] % "reader")
    _queue(conn, "ask")
    work(later=True)
    assert health.missing(conn, "local-reader") == "reader" and health.state(conn, "local-embed")["down_since"] is None


@needs_db
def test_a_name_that_two_models_share_stays_missing_until_one_changes(conn, gateway, monkeypatch):
    two = [{"alias": "local-reader", "model": m, "api_base": ONE} for m in ("openai/a", "openai/b")]
    monkeypatch.setattr(runs, "litellm_routes", lambda c: two)
    c = cfg.Config.load(conn)
    gateway.says["local-reader"] = (404, '{"code": "model_not_found"}')
    monkeypatch.setattr(models, "listed", lambda c, routes: False)
    with pytest.raises(ModelMissing) as e:
        LLM(c).chat("local-reader", [{"role": "user", "content": "x"}])
    health.mark_missing(conn, "local-reader", e.value.model)
    models.record(conn, c)
    assert health.missing(conn, "local-reader") == "a and b"
    two.pop()
    models.record(conn, c)
    assert health.missing(conn, "local-reader") is None
