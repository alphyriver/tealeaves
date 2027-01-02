"""Testing a model before relying on it (#392), against a stand-in for the model gateway and the model server behind
it, and a real Postgres (DATABASE_URL, see conftest.py)."""
import json
import os
import re
import threading
import time
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_cov_llm_jobs import _cfg

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
GOOD = {"summary": "They will walk by the lake on Saturday.", "topics": ["weekend plans"], "mood": "positive"}


class Stack:
    """The gateway and an Ollama or OpenAI-compatible server at one address. says: what each path answers, as
    (status, body); a function of the request makes the body."""

    def __init__(self):
        self.asked, self.keys = [], {}
        self.says = {"/api/tags": (200, {"models": [{"name": "reader:14b"}, {"name": "second:14b"}, {"name": "embedder:latest"}]}),
                     "/v1/chat/completions": (200, self.chat), "/v1/embeddings": (200, self.embed)}
        self.answer, self.reads, self.dims = json.dumps(GOOD), 10 ** 6, [0.5] * 1024
        stack = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, body=None):
                path = self.path.split("?")[0]
                stack.keys[path] = self.headers.get("Authorization")
                status, said = stack.says.get(path, (404, {}))
                said = json.dumps(said(body) if callable(said) else said).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

            def do_GET(self):
                self.reply()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                stack.asked.append(body)
                self.reply(body)

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.says["/model/info"] = (200, {"data": [
            {"model_name": n, "litellm_params": {"model": m, **({"api_base": self.url} if n != "outside-reader" else {})}}
            for n, m in (("local-reader", "ollama_chat/reader:14b"), ("local-reader-alt", "ollama_chat/second:14b"),
                         ("local-embed", "ollama/embedder"), ("outside-reader", "openai/outside-model"))]})

    def chat(self, body):
        words = sum(len(m["content"].split()) for m in body["messages"])
        return {"choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": min(words, self.reads), "completion_tokens": 9}}

    def embed(self, body):
        return {"data": [{"index": 0, "embedding": self.dims}], "usage": {"prompt_tokens": 3}}


@pytest.fixture
def stack(monkeypatch, tmp_path):
    from tealeaves import llm
    from tealeaves.privacy import gate
    s = Stack()
    threading.Thread(target=s.http.serve_forever, daemon=True).start()
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", s.url + "/v1")
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    s.secrets = tmp_path
    yield s
    s.http.shutdown()
    s.http.server_close()


def _c(stack, **over):
    return _cfg(**{"llm__base_url": stack.url + "/v1", "llm__model_server__url": stack.url, **over})


def _run(conn, stack, role="reader", **over):
    from tealeaves import model_test
    return model_test.run(conn, _c(stack, **over), role)


def _failed(result) -> tuple[str, str]:
    """(the step that failed, what it said); every step before it passed or couldn't be told."""
    assert not result["ok"] and [s["ok"] for s in result["steps"][:-1]].count(False) == 0
    last = result["steps"][-1]
    assert last["ok"] is False
    return last["key"], last["text"]


def test_a_working_reader_passes_every_step_with_invented_text_only(conn, stack):
    got = _run(conn, stack, llm__json_schema=True)
    assert [(s["key"], s["ok"]) for s in got["steps"]] == [
        (k, True) for k in ("address", "key", "model", "place", "answers", "job", "context")]
    assert got["ok"] and got["server"] and got["job"]
    assert got["steps"][0]["text"] == f"The model server at {stack.url[7:]} answers."
    small, full = stack.asked
    assert small["response_format"]["type"] == "json_schema" and small["model"] == "local-reader"
    assert "Person A: Are you free next Saturday?" in small["messages"][1]["content"]
    assert len(full["messages"][0]["content"].split()) == 1 + int(16_384 * 0.85) and full["max_tokens"] == 4
    assert conn.execute("SELECT count(*) FROM llm_usage").fetchone()[0] == 0  # a test isn't a use of the model
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


def test_the_gateway_and_the_server_each_say_what_is_wrong(conn, stack):
    info = stack.says["/model/info"]
    for status, step, words in ((500, "address", "The model gateway at"), (401, "key", "docker compose restart litellm")):
        stack.says["/model/info"] = (status, {})
        key, text = _failed(_run(conn, stack))
        assert key == step and words in text
    stack.says["/model/info"] = (200, {"data": []})
    assert _failed(_run(conn, stack)) == (
        "model", "The model gateway has no model named local-reader. Set one with LLM_READER in .env.")
    stack.says["/model/info"] = info
    for status, step, words in ((503, "address", "isn't answering. Check that it runs, and LLM_API_BASE in .env."),
                                (401, "key", "MODEL_SERVER_API_KEY in .env")):
        stack.says["/api/tags"] = (status, {})
        got = _run(conn, stack)
        key, text = _failed(got)
        assert key == step and words in text and not got["server"] and not got["job"]
    assert stack.asked == []  # nothing was asked of a model that can't answer


def test_counts_written_as_text_dont_end_a_test_without_a_result(conn, stack):
    stack.answer = "not JSON"
    chat = stack.chat
    stack.says["/v1/chat/completions"] = (200, lambda body: chat(body) | {"usage": {"prompt_tokens": 5, "completion_tokens": "12"}})
    key, _text = _failed(_run(conn, stack))
    assert key == "job"


def test_answers_of_another_shape_and_a_wrong_setting_are_said_and_break_nothing(conn, stack, monkeypatch):
    from tealeaves import llm, models
    for said in ({"data": None}, ["reader"], {"choices": []}, {}):
        stack.says["/v1/chat/completions"] = (200, said)
        key, text = _failed(_run(conn, stack))
        assert key == "answers" and "not as a model server does" in text
    good = json.dumps(GOOD)

    def chat(self, a, m, json_mode=True, **k):
        if json_mode:
            return good, {}
        raise llm.OddAnswer("the model answered, but not as a model server does")
    monkeypatch.setattr(llm.LLM, "chat", chat)
    assert _run(conn, stack)["steps"][-1]["ok"] is None
    bad = {"llm__model_server__kind": "lmstudio"}
    key, text = _failed(_run(conn, stack, **bad))
    assert key == "address" and text.startswith("A setting is wrong: llm.model_server.kind must be one of")
    models.record(conn, _c(stack, **bad))   # the worker's look goes on without the server's list
    assert models.recorded(conn)["local-reader"]["has"] is None
    stack.says["/model/info"] = (200, ["no"])
    key, text = _failed(_run(conn, stack))
    assert key == "address" and "without its list of models (200)" in text


def test_a_model_at_an_address_of_its_own_is_told_its_own_lines(conn, stack, monkeypatch):
    for line in ("LLM_READER_API_BASE", "READER_API_BASE"):   # .env's, and the one docker-compose.yml makes of it
        monkeypatch.setenv(line, stack.url)
    monkeypatch.setenv("READER_OWN_SERVER", "yes")
    (stack.secrets / "model_server_api_key").write_text("shared")   # for another server, so not sent to this one
    stack.says["/v1/models"] = (401, {})
    key, text = _failed(_run(conn, stack, llm__model_server__kind="openai"))
    assert key == "key" and text.endswith("Put the one it expects in LLM_READER_API_KEY in .env.")
    assert stack.keys["/v1/models"] is None
    stack.says["/api/tags"] = (503, {})
    assert _failed(_run(conn, stack))[1].endswith("Check that it runs, and LLM_READER_API_BASE in .env.")
    stack.says["/v1/embeddings"] = (401, {})   # the embedding model has none, and the worker can't see if it has a key
    assert _failed(_run(conn, stack, "embeddings", llm__model_server__kind="none"))[1].endswith(
        "Put the right one in MODEL_SERVER_API_KEY in .env, or in LLM_EMBED_API_KEY if this model has a key of its own.")
    monkeypatch.delenv("LLM_READER_API_BASE")   # at the shared address, with a key of its own
    (stack.secrets / "llm_reader_api_key").write_text("own")
    assert _failed(_run(conn, stack, llm__model_server__kind="openai"))[1].endswith("in LLM_READER_API_KEY in .env.")
    assert stack.keys["/v1/models"] == "Bearer own"


def test_the_bundled_ollama_is_asked_also_when_the_reader_runs_elsewhere(conn, stack, monkeypatch):
    from tealeaves import runs
    monkeypatch.setattr(runs, "BUNDLED_OLLAMA", stack.url)
    elsewhere = {"llm__model_server__kind": "openai", "llm__model_server__url": "http://127.0.0.1:9"}
    got = _run(conn, stack, "embeddings", **elsewhere)
    assert got["ok"] and [s["text"] for s in got["steps"][:3]] == [
        f"The model server at {stack.url[7:]} answers.", "It asks for no key.", "It has embedder."]
    stack.says["/api/tags"] = (200, {"models": []})
    key, text = _failed(_run(conn, stack, "embeddings", **elsewhere))
    assert key == "model" and "The worker downloads it by itself" in text


def test_an_older_install_is_told_the_files_it_has(conn, stack, monkeypatch):
    monkeypatch.setenv("TEALEAVES_CONFIG", "/app/config.yaml")
    stack.says["/api/tags"] = (503, {})
    assert _failed(_run(conn, stack))[1].endswith("Check that it runs, and api_base in ./litellm/config.yaml.")
    stack.says["/api/tags"] = (401, {})
    assert _failed(_run(conn, stack))[1].endswith("Put the one it expects in app/secrets/model_server_api_key.")
    stack.says["/model/info"] = (200, {"data": []})
    assert _failed(_run(conn, stack))[1].endswith("Set one with the local-reader entry in ./litellm/config.yaml.")


def test_nothing_at_the_address(conn, stack, monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")
        key, text = _failed(_run(conn, stack))
    assert key == "address" and "The model gateway at 127.0.0.1:9 isn't answering" in text
    data = stack.says["/model/info"][1]["data"]
    data[0]["litellm_params"]["api_base"] = "http://127.0.0.1:9"
    key, text = _failed(_run(conn, stack, llm__model_server__url="http://127.0.0.1:9"))
    assert key == "address" and "The model server at 127.0.0.1:9 isn't answering" in text


def test_a_model_server_that_is_slow_to_list_its_models_is_asked_all_the_same(conn, stack, monkeypatch):
    import httpx
    from tealeaves import runs

    def slow(c):
        raise httpx.ReadTimeout("no")
    monkeypatch.setattr(runs, "read_model_server", slow)
    got = _run(conn, stack)
    assert got["ok"] and got["steps"][0]["ok"] is None and "took too long to say" in got["steps"][0]["text"]


def test_an_address_that_isnt_one_is_named_in_words():
    from tealeaves import model_test
    assert model_test._host({"api_base": "http://[::1"}) == model_test._host({}) == "the address it is given"


def test_a_name_that_goes_to_two_models_says_that_one_was_tested(conn, stack):
    data = stack.says["/model/info"][1]["data"]
    data.append({"model_name": "local-reader", "litellm_params": {"model": "ollama_chat/second:14b", "api_base": stack.url}})
    got = _run(conn, stack)
    assert got["ok"] and got["steps"][0] == {"key": "model", "ok": None, "text": (
        "The model gateway shares local-reader between 2 models, and this tests only the one that it picks.")}
    assert got["of"].startswith("ollama_chat/reader:14b and ollama_chat/second:14b ")


def test_a_missing_model_is_named_with_what_adds_it(conn, stack):
    stack.says["/api/tags"] = (200, {"models": []})
    key, text = _failed(_run(conn, stack))
    assert key == "model" and text == "It doesn't have reader:14b. Download it there with ollama pull reader:14b"
    (stack.secrets / "model_server_api_key").write_text("k")
    stack.says["/v1/models"] = (200, {"data": [{"id": "another"}]})
    got = _run(conn, stack, llm__model_server__kind="openai")
    assert got["ok"] and [s["text"] for s in got["steps"] if s["ok"] is None] == [
        "It doesn't list reader:14b, though a server may answer to other names than it lists."]
    chat, stack.says["/v1/chat/completions"] = stack.says["/v1/chat/completions"], (400, {})
    got = _run(conn, stack, llm__model_server__kind="openai")   # and this one doesn't answer to it
    assert _failed(got) == ("answers", "The server has no model named reader:14b. Check the name in LLM_READER in .env.")
    stack.says["/v1/chat/completions"] = chat
    assert got["steps"][1]["text"] == "It accepts the key." and stack.keys["/v1/models"] == "Bearer k"
    stack.says["/v1/models"] = (200, "not a list of models")  # it answers, and doesn't say what it has
    assert next(s for s in _run(conn, stack, llm__model_server__kind="openai")["steps"] if s["key"] == "model")["ok"] is None


@pytest.mark.parametrize("status,step,words", [
    (401, "key", "The key was refused. Put the right one in MODEL_SERVER_API_KEY in .env."),
    (404, "answers", "The server has no model named reader:14b. Check the name in LLM_READER in .env."),
    (429, "answers", "because of a limit (429)"), (400, "answers", "The server refused the request (400)."),
    (503, "address", "The model gateway couldn't reach the model's server.")])
def test_a_refused_request_says_which_step_and_what_to_change(conn, stack, status, step, words):
    stack.says["/v1/chat/completions"] = (status, {"error": "SECRET-DETAIL"})
    got = _run(conn, stack, llm__model_server__kind="none")
    key, text = _failed(got)
    assert key == step and words in text and "SECRET-DETAIL" not in json.dumps(got)
    assert got["steps"][0]["text"] == "The model gateway answers. It asks the model's own server."


def test_a_model_that_is_too_slow(conn, stack, monkeypatch):
    from tealeaves import llm
    def slow(self, *a, **k):
        raise llm.ModelTooSlow("the model took longer than 5 seconds to answer")
    with monkeypatch.context() as m:
        m.setattr(llm.LLM, "complete_json", slow)
        key, text = _failed(_run(conn, stack))
        assert key == "answers" and text.startswith("The model took longer than 5 seconds to answer. A smaller model")
    monkeypatch.setattr(llm.LLM, "chat", lambda self, a, m, json_mode=True, **k: slow(self) if not json_mode else
                        (json.dumps(GOOD), {}))
    key, text = _failed(_run(conn, stack))
    assert key == "context" and "was too slow" in text


def test_the_server_answers_and_the_model_did_the_job_are_two_results(conn, stack):
    stack.answer = "Sure! Here is a summary."
    got = _run(conn, stack)
    key, text = _failed(got)
    assert (got["server"], got["job"], key) == (True, False, "job")
    assert "TEALEAVES__LLM__JSON_SCHEMA in .env to true" in text and "Sure!" not in json.dumps(got)
    assert "Another model may do better." in _failed(_run(conn, stack, llm__json_schema=True))[1]
    stack.answer = json.dumps({**GOOD, "summary": " "})
    assert "an empty summary" in _failed(_run(conn, stack))[1]


def test_a_context_that_is_too_small_is_found_whether_the_server_says_so_or_not(conn, stack):
    stack.reads = 4096   # like a server that cuts a longer request without a word
    got = _run(conn, stack)
    key, text = _failed(got)
    assert key == "context" and "It read only 4,096 tokens of a request of 13,926" in text and got["server"]
    assert "TEALEAVES__ANALYSIS__CONTEXT_TOKENS in .env to what it has" in text
    assert _run(conn, stack, analysis__context_tokens=4096)["ok"]
    stack.reads = 0
    assert _run(conn, stack)["steps"][-1]["ok"] is None
    stack.says["/v1/models"] = (200, {"data": [{"id": "reader:14b", "context_length": 4096}]})
    n = len(stack.asked)
    key, text = _failed(_run(conn, stack, llm__model_server__kind="openai"))
    assert text.startswith("It takes 4,096 tokens at once, and the jobs need at least 8,192.") and len(stack.asked) == n + 1
    stack.says["/v1/models"][1]["data"][0]["context_length"] = 8192   # less than the setting, and the jobs send less then
    got = _run(conn, stack, llm__model_server__kind="openai")
    assert got["ok"] and got["steps"][-1]["text"].startswith("It takes 8,192 tokens at once, which is enough")


def test_the_context_of_a_model_on_another_server_isnt_read_from_the_one_the_app_knows(conn, stack):
    stack.says["/v1/models"] = (200, {"data": [{"id": "another", "context_length": 4096}]})
    stack.says["/model/info"][1]["data"][0]["litellm_params"]["api_base"] = stack.url.replace("127.0.0.1", "127.0.0.2")
    got = _run(conn, stack, llm__model_server__kind="openai")
    assert got["ok"] and got["steps"][-1]["text"].startswith("It read a request of 13,9")


def test_a_password_in_an_address_isnt_kept_or_shown(conn, stack, monkeypatch):
    from tealeaves import model_test
    data = stack.says["/model/info"][1]["data"]
    at = stack.url.replace("//", "//me:hunter2@")
    data[0]["litellm_params"]["api_base"] = at
    got = _run(conn, stack, llm__model_server__url=at)
    assert got["ok"] and got["steps"][0]["text"] == f"The model server at {stack.url[7:]} answers."
    assert "hunter2" not in json.dumps(got)
    assert "hunter2" not in model_test.about(_c(stack, anonymiser__name_model__url="http://me:hunter2@names:8082"), "names", {})
    monkeypatch.setenv("LLM_BASE_URL", "http://me:hunter2@127.0.0.1:9/v1")
    text = _failed(_run(conn, stack))[1]
    assert "The model gateway at 127.0.0.1:9 isn't answering" in text and "hunter2" not in text


def test_a_full_size_request_that_is_refused(conn, stack, monkeypatch):
    from tealeaves import llm
    def chat(self, a, m, json_mode=True, **k):
        if json_mode:
            return json.dumps(GOOD), {}
        raise llm.LLMError("no", status=400)
    monkeypatch.setattr(llm.LLM, "chat", chat)
    key, text = _failed(_run(conn, stack))
    assert key == "context" and "It couldn't read a request of 13,926 words (400)." in text

    def gone(self, a, m, json_mode=True, **k):
        if json_mode:
            return json.dumps(GOOD), {}
        raise llm.ModelServerDown("no")
    monkeypatch.setattr(llm.LLM, "chat", gone)
    got = _run(conn, stack)   # the server went away: that says nothing about the context, and it is tried again
    assert _failed(got)[0] == "address" and not got["server"]


def test_the_search_model_needs_1024_dimensions(conn, stack):
    got = _run(conn, stack, "embeddings")
    assert got["ok"] and got["steps"][-1]["text"] == "Its answer has the 1,024 dimensions the search index needs."
    stack.dims = [0.1] * 768
    key, text = _failed(_run(conn, stack, "embeddings"))
    assert key == "job" and "has 768 dimensions" in text and "LLM_EMBED in .env" in text
    stack.dims = [0.0] * 1024
    assert "all zeros" in _failed(_run(conn, stack, "embeddings"))[1]
    stack.says["/v1/embeddings"] = (200, {"data": None})
    assert "not as a model server does" in _failed(_run(conn, stack, "embeddings"))[1]
    stack.says["/v1/embeddings"] = (200, {"data": []})
    assert "not as a model server does" in _failed(_run(conn, stack, "embeddings"))[1]
    stack.says["/v1/embeddings"] = (404, {})
    assert _failed(_run(conn, stack, "embeddings"))[0] == "answers"


def test_a_prompt_that_is_longer_than_a_small_context(conn, stack):
    stack.says["/v1/chat/completions"] = (400, {"error": {"message": "the request exceeds the available context size",
                                                          "n_prompt_tokens": 900, "n_ctx": 512}})
    got = _run(conn, stack)
    key, text = _failed(got)
    assert key == "context" and got["server"] and text.startswith("Even a short conversation didn't fit the context")


@pytest.mark.parametrize("role,place,ok,words", [
    ("reader", "lan", True, "It runs on your own network."),
    ("reader", "outside", True, "so the model is treated as an outside one and reads stand-ins only."),
    ("reader", "unlisted", True, "The model gateway doesn't say where it runs, so the model is treated as an outside one"),
    ("reader", "unknown", False, "so it can't tell whether the model is on your network. It reads stand-ins only until that is "
     "known. Check LLM_API_BASE in .env."),
    ("embeddings", "outside", False, "outside your network, so nothing is sent to the model"),
    ("comparison", "unlisted", False, "so no comparison uses the model."),
    ("outside", "unknown", True, "It is treated as outside, so it only ever gets stand-ins.")])
def test_where_a_model_runs_is_said(conn, stack, monkeypatch, role, place, ok, words):
    from tealeaves.privacy import gate, outbound
    monkeypatch.setattr(gate, "route_place", lambda route: place)
    monkeypatch.setattr(outbound, "send_test", lambda *a: GOOD)
    got = _run(conn, stack, role)
    step = next(s for s in got["steps"] if s["key"] == "place")
    assert step["ok"] is ok and words in step["text"]
    assert ok or stack.asked == []   # nothing is asked of a model the app wouldn't use


@pytest.mark.parametrize("place,ok,words", [
    ("outside", True, "The model gateway is at an address outside your network, so the model is treated as an outside one"),
    ("unknown", False, "The app can't look up the model gateway's address")])
def test_a_gateway_that_isnt_on_your_network(conn, stack, monkeypatch, place, ok, words):
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "gateway_place", lambda c: place)
    step = next(s for s in _run(conn, stack)["steps"] if s["key"] == "place")
    assert step["ok"] is ok and words in step["text"]


def test_the_outside_model_gets_the_invented_text_only_when_sending_is_allowed(conn, stack):
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg, model_test
    (stack.secrets / "pseudonym.key").write_text(Fernet.generate_key().decode())
    got = _run(conn, stack, "outside", analysis__outside__enabled=True)
    assert got["ok"] and stack.asked[-1]["model"] == "outside-reader" and len(stack.asked) == 1
    row = conn.execute("SELECT destination, purpose, approved_by, preview_shown, replacements FROM outbound_log").fetchone()
    assert row == ("outside", "outside:model_test", "test", False, 0)
    assert conn.execute("SELECT route, job_type FROM llm_usage").fetchall() == [("outside", "model_test")]
    stack.says["/v1/chat/completions"] = (401, {})
    assert "OUTSIDE_MODEL_API_KEY in .env" in _failed(_run(conn, stack, "outside", analysis__outside__enabled=True))[1]
    n = len(stack.asked)
    key, text = _failed(_run(conn, stack, "outside", analysis__outside__enabled=True,
                             analysis__outside__monthly_token_budget=1))
    assert "Nothing was sent: it needs about" in text and len(stack.asked) == n
    off = _failed(_run(conn, stack, "outside", analysis__outside__enabled=False))
    assert off == ("answers", "Nothing is sent to an outside model while that is off.")
    assert len(stack.asked) == n and cfg.get_state(conn, model_test.KEY) is None


def test_the_name_model(conn, stack, monkeypatch):
    from tealeaves import model_test
    from tealeaves.privacy import gate, names

    class Detector:
        url = "http://127.0.0.1:8082"
        up, spans = True, [(0, 11, 0.9), (16, 28, 0.9)]

        def health(self):
            return {"ok": self.up, "model": "names-v1"}

        def find(self, texts):
            if self.spans is None:
                raise names.NameModelUnavailable("no")
            return [self.spans]
    d = Detector()
    monkeypatch.setattr(names, "for_anonymiser", lambda c: d)
    got = _run(conn, stack, "names")
    assert got["ok"] and got["of"] == model_test.about(_c(stack), "names", {})
    d.spans = [(0, 11, 0.9)]
    assert "It found 1 of 2 invented names." in _failed(_run(conn, stack, "names"))[1]
    d.spans = None
    assert _failed(_run(conn, stack, "names"))[0] == "answers"
    for place, words in (("outside", "Run it on your own network."), ("unknown", "can't be looked up now")):
        with monkeypatch.context() as m:
            m.setattr(gate, "address_place", lambda url, place=place: place)
            key, text = _failed(_run(conn, stack, "names"))
        assert key == "place" and "no text is sent to it" in text and words in text
    d.up = False
    assert _failed(_run(conn, stack, "names"))[0] == "address"
    monkeypatch.setattr(names, "for_anonymiser", lambda c: None)
    assert _failed(_run(conn, stack, "names")) == ("address", "No name model is set up.")


def test_the_mood_models(conn, stack, monkeypatch):
    from tealeaves.analysis import classifier
    words = classifier.LexiconClassifier()

    class Good:
        def score(self, texts):
            return words.score(texts)
    good = Good()
    monkeypatch.setattr(classifier, "get_classifier", lambda c: words)
    key, text = _failed(_run(conn, stack, "sentiment"))   # no torch, so the worker fell back to the word list
    assert key == "job" and "short word list instead of the model" in text
    assert _run(conn, stack, "sentiment", analysis__classifier__backend="lexicon")["ok"]
    monkeypatch.setattr(classifier, "get_classifier", lambda c: good)
    got = _run(conn, stack, "sentiment")
    assert got["ok"] and got["of"].startswith("transformers ")
    assert got["of"] != _run(conn, stack, "sentiment", analysis__classifier__backend="lexicon")["of"]
    monkeypatch.setattr(good, "score", lambda texts: [{"sentiment": 0.0}] * 2)
    assert _failed(_run(conn, stack, "sentiment"))[0] == "job"

    def broken(c):
        raise OSError("no such model")
    monkeypatch.setattr(classifier, "get_classifier", broken)
    key, text = _failed(_run(conn, stack, "sentiment"))
    assert key == "answers" and "(OSError)" in text


def _waiting(conn):
    return [r[0] for r in conn.execute("SELECT scope->>'role' FROM jobs WHERE type = 'model_test' AND status = 'pending' "
                                       "ORDER BY id").fetchall()]


def _drain(conn, stack):
    """Run what waits, as the worker does."""
    from tealeaves import model_test
    for (scope,) in conn.execute("SELECT scope FROM jobs WHERE type = 'model_test' AND status = 'pending' ORDER BY id").fetchall():
        model_test.handle(conn, _c(stack), 0, scope)
    conn.execute("UPDATE jobs SET status = 'done' WHERE type = 'model_test'")


def test_the_worker_tests_a_new_or_changed_model_once(conn, stack, monkeypatch):
    from tealeaves import model_test, models, rebuild
    from tealeaves.privacy import gate
    c = _c(stack)
    look = lambda: (models.record(conn, c), model_test.after_change(conn, c))  # noqa: E731
    look()
    look()
    assert _waiting(conn) == ["reader", "embeddings"]  # neither the outside model nor the second reader
    _drain(conn, stack)
    look()
    assert _waiting(conn) == [] and all(r["ok"] for r in model_test.results(conn).values())

    stack.says["/model/info"][1]["data"][0]["litellm_params"]["model"] = "ollama_chat/new:7b"
    monkeypatch.setattr(rebuild, "in_llm_hours", lambda c: False)
    look()
    assert _waiting(conn) == []   # it waits for the hours model jobs may run
    monkeypatch.setattr(rebuild, "in_llm_hours", lambda c: True)
    look()
    assert _waiting(conn) == ["reader"]
    _drain(conn, stack)
    assert "It doesn't have new:7b" in model_test.failure(model_test.results(conn)["reader"])
    look()
    assert _waiting(conn) == []   # still missing: not asked again each minute
    stack.says["/api/tags"][1]["models"].append({"name": "new:7b"})
    look()
    assert _waiting(conn) == ["reader"]   # it is there now
    _drain(conn, stack)
    assert model_test.results(conn)["reader"]["ok"]

    tags, stack.says["/api/tags"] = stack.says["/api/tags"], (503, {})
    stack.says["/model/info"][1]["data"][0]["litellm_params"]["model"] = "ollama_chat/second:14b"
    look()
    _drain(conn, stack)      # the model server isn't up yet
    stack.says["/api/tags"] = tags
    look()
    assert _waiting(conn) == []
    monkeypatch.setattr(model_test, "RETRY_SECONDS", -1)
    look()
    assert _waiting(conn) == ["reader"]   # a while later it is tried again
    _drain(conn, stack)
    look()
    assert _waiting(conn) == []

    stack.says["/model/info"][1]["data"][0]["litellm_params"]["model"] = "ollama_chat/reader:14b"
    monkeypatch.setattr(gate, "route_place", lambda route: "outside")
    models.record(conn, c)
    model_test.after_change(conn, _c(stack, analysis__embeddings=False))
    assert _waiting(conn) == []   # nothing goes to an address outside your network by itself


def test_a_test_nobody_asked_for_checks_the_place_and_the_hours_again_when_it_runs(conn, stack, monkeypatch):
    from tealeaves import model_test, models, rebuild
    from tealeaves.privacy import gate
    c = _c(stack)
    models.record(conn, c)
    model_test.after_change(conn, c)
    assert _waiting(conn) == ["reader", "embeddings"]
    asked_server = []
    monkeypatch.setitem(stack.says, "/api/tags", (200, lambda body: asked_server.append(1) or {"models": [{"name": "reader:14b"}]}))
    auto = {"role": "reader", "auto": True}

    def nothing(scope=auto):
        assert "skipped" in model_test.handle(conn, c, 0, scope)
        assert stack.asked == [] and asked_server == [] and model_test.results(conn) == {}
    with monkeypatch.context() as m:
        m.setattr(rebuild, "in_llm_hours", lambda c: False)
        nothing()
    for place in ("outside", "unlisted", "unknown"):
        with monkeypatch.context() as m:
            m.setattr(gate, "route_place", lambda route, place=place: place)
            nothing()
            nothing({"role": "embeddings", "auto": True})
    for place in ("outside", "unknown"):
        with monkeypatch.context() as m:
            m.setattr(gate, "gateway_place", lambda c, place=place: place)
            nothing()

    # the route moves while the summary is written: the long request isn't sent
    chat = stack.chat

    def moves(body):
        stack.says["/model/info"][1]["data"][0]["litellm_params"]["api_base"] = "http://203.0.113.9"
        return chat(body)
    stack.says["/v1/chat/completions"] = (200, moves)
    model_test.handle(conn, c, 0, auto)
    last = model_test.results(conn)["reader"]["steps"][-1]
    assert len(stack.asked) == 1 and last["key"] == "context" and last["ok"] is None

    with monkeypatch.context() as m:   # one that you asked for runs at any hour
        m.setattr(rebuild, "in_llm_hours", lambda c: False)
        assert "skipped" not in model_test.handle(conn, c, 0, {"role": "reader"})


def test_a_gateway_that_is_down_is_tried_again_every_ten_minutes_only(conn, stack, monkeypatch):
    from tealeaves import model_test, models
    c = _c(stack, analysis__embeddings=False)
    models.record(conn, c)
    model_test.after_change(conn, c)
    stack.says["/model/info"] = (503, {})
    _drain(conn, stack)
    assert model_test.results(conn)["reader"]["of"] == ""
    model_test.after_change(conn, c)
    assert _waiting(conn) == []
    monkeypatch.setattr(model_test, "RETRY_SECONDS", -1)
    model_test.after_change(conn, c)
    assert _waiting(conn) == ["reader"]


def test_a_failure_to_answer_is_over_once_the_model_has_worked_since(conn, stack):
    from tealeaves import model_test, models
    c = _c(stack)
    models.record(conn, c)
    reader = lambda: next(r for r in models.roles(conn, c) if r.id == "reader")  # noqa: E731
    worked = lambda: conn.execute("INSERT INTO llm_usage (route, model, job_type, valid) VALUES "  # noqa: E731
                                  "('local', 'local-reader', 'session_summary', true)")
    works = stack.says["/v1/chat/completions"]
    worked()
    conn.commit()
    for status in (429, 401):
        stack.says["/v1/chat/completions"] = (status, {})
        model_test.handle(conn, c, 0, {"role": "reader"})
        conn.commit()
        assert reader().state == "failing" and "failed its test" in _client().get("/status").text
        worked()
        conn.commit()
        assert reader().state == "ready" and reader().test is None
        assert "failed its test" not in _client().get("/status").text
    stack.says["/v1/chat/completions"], stack.reads = works, 4096
    model_test.handle(conn, c, 0, {"role": "reader"})
    worked()
    conn.commit()
    assert reader().state == "failing"   # a short job that went well doesn't make the context larger


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _row(page, role):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", page.split(f'id="{role}"')[1].split('<div class="set role"')[0])).split())


def test_the_page_has_a_button_and_shows_both_results(conn, stack):
    from tealeaves import model_test, models
    c = _c(stack)
    models.record(conn, c)
    conn.commit()
    client = _client()
    page = client.get("/settings/models").text
    assert "Test this model" in _row(page, "reader") and "Test" not in _row(page, "outside")   # sending is off
    assert "Test" not in _row(page, "reviewing") and 'data-live-every="off"' in page
    wrong = client.post("/settings/models/test", data={"role": "outside"})
    assert "There is no model to test there." in wrong.text and _waiting(conn) == []

    asked = client.post("/settings/models/test", data={"role": "reader"}).text
    assert "Testing now." in _row(asked, "reader") and "Test this model" not in _row(asked, "reader")
    assert 'data-live-every="4"' in asked and _waiting(conn) == ["reader"]
    _drain(conn, stack)
    conn.commit()
    row = _row(client.get("/settings/models").text, "reader")
    assert "The server answers The model did the job" in row and "Passed: It has reader:14b." in row and "Ready" in row

    stack.answer = "no"
    model_test.handle(conn, c, 0, {"role": "reader"})
    conn.commit()
    row = _row(client.get("/settings/models").text, "reader")
    assert "Failing" in row and "The server answers The model didn't do the job" in row and "Failed: It answered twice" in row
    status = unescape(client.get("/status").text)
    assert "The reading model failed its test." in status and "It answered twice, but not in the form" in status

    stack.says["/model/info"][1]["data"][0]["litellm_params"]["model"] = "ollama_chat/second:14b"
    models.record(conn, c)   # another model now: the old one's result says nothing about it
    conn.commit()
    assert "didn't do the job" not in _row(client.get("/settings/models").text, "reader")
    assert "failed its test" not in client.get("/status").text


def test_the_command_waits_for_the_worker_and_says_each_step(conn, stack, monkeypatch, capsys):
    import time as clock
    from tealeaves import __main__ as cli, model_test, models
    models.record(conn, _c(stack))
    conn.commit()
    end = {"status": "done"}

    def worker(seconds):
        if end["status"] == "done":
            for role in _waiting(conn):
                model_test.handle(conn, _c(stack), 0, {"role": role})
        conn.execute("UPDATE jobs SET status = %s WHERE type = 'model_test' AND status = 'pending'", (end["status"],))
        conn.commit()
    monkeypatch.setattr(clock, "sleep", worker)
    cli.main(["test-model"])
    out = capsys.readouterr().out
    assert "Reading model: testing." in out and "Search model: testing." in out and "  ok         It has reader:14b." in out
    stack.reads = 100
    with pytest.raises(SystemExit) as e:
        cli.main(["test-model", "reading"])
    assert e.value.code == 1 and "  FAILED     It read only 100 tokens" in capsys.readouterr().out
    end["status"] = "failed"
    with pytest.raises(SystemExit, match="The test itself failed"):
        cli.main(["test-model", "search"])
    with pytest.raises(SystemExit, match="Outside model: there is none to test. Nothing is sent"):
        cli.main(["test-model", "outside"])
    end["status"] = "pending"
    with pytest.raises(SystemExit, match="No result yet"):
        cli.main(["test-model", "reading", "--wait", "0"])


def test_a_model_that_is_still_downloading_isnt_tested_by_itself(conn, stack):
    """The bundled Ollama gets its models by itself (#369), so a missing one isn't reported as a failed test."""
    from tealeaves import model_test, models
    c = _c(stack)

    def record(has):
        models.cfg.set_state(conn, models.KEY, {"server": "ollama", "at": time.time(), "routes": [
            {"alias": a, "model": f"ollama/{a}", "server": "ollama:11434", "bundled": True, "place": "lan", "has": has}
            for a in (model_test.alias(c, "reader"), model_test.alias(c, "embeddings"))]})
        model_test.after_change(conn, c)
        return model_test.running(conn)

    assert record(False) == set()
    assert record(True) == {"reader", "embeddings"}
