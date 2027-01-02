"""The bundled Ollama's models download by themselves (#369): what is missing, the download with its progress, what
Status says, and that model jobs wait for it. A small server stands in for Ollama and the model gateway."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tealeaves import config as cfg
from tealeaves import db, health, jobs, model_download, models, runs, worker
from tealeaves.llm import LLM, LLMError, ModelMissing

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs a database")


class Server:
    def __init__(self):
        self.have = ["other:7b"]
        self.pulled, self.lines = [], None
        self.status = 200
        self.elsewhere: set[str] = set()
        self.routes = [("local-reader", "ollama_chat/reader:14b"), ("local-reader-alt", "ollama_chat/second:14b"),
                       ("local-embed", "ollama/embedder"), ("outside-reader", "someone/model")]
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, body: bytes, status=200):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    self.answer(json.dumps({"models": [{"name": n, "digest": "d"} for n in me.have]}).encode())
                else:
                    self.answer(json.dumps({"data": [{"model_name": a, "litellm_params": {
                        "model": m, "api_base": "http://127.0.0.1:9" if a in me.elsewhere else me.url}} for a, m in me.routes]}).encode())

            def do_POST(self):
                name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
                me.pulled.append(name)
                lines = me.lines or [{"status": "pulling manifest"},
                                     {"status": "pulling a", "digest": "a", "total": 4_000_000_000, "completed": 1_000_000_000},
                                     {"status": "pulling b", "digest": "b", "total": 1_000_000_000},
                                     {"status": "success"}]
                if me.lines is None and me.status == 200:
                    me.have.append(model_download._tag(name))
                self.answer(b"\n\n".join(json.dumps(x).encode() for x in lines), me.status)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def ollama(monkeypatch):
    s = Server()
    monkeypatch.setattr(runs, "BUNDLED_OLLAMA", s.url)
    monkeypatch.setenv("LLM_BASE_URL", s.url + "/v1")
    yield s
    s.http.shutdown()
    s.http.server_close()


def _config(**server):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"model_server": server}}))


def test_only_the_models_in_use_that_the_bundled_ollama_lacks_are_missing(ollama):
    c = _config()
    assert list(model_download.missing(c)) == ["reader:14b", "embedder"]   # not the second reader, not the outside model
    assert list(model_download.missing(c, ["local-reader-alt"])) == ["second:14b"]
    off = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"embeddings": False}}))
    assert list(model_download.missing(off)) == ["reader:14b"]   # nothing is indexed, so no search model
    ollama.have = ["reader:14b", "embedder:latest"]
    assert not model_download.missing(c)
    ollama.routes = [("local-reader", "ollama_chat/library/reader:14b"), ("local-embed", "ollama/library/embedder")]
    assert not model_download.missing(c)   # Ollama leaves its own library's name out of its list
    from tealeaves import models
    assert models._has({"kind": "ollama", "models": {"embedder:latest": "d"}}, ollama.url,
                       {"model": "ollama/library/embedder", "api_base": ollama.url}) is True
    ollama.have = []
    assert list(model_download.missing(_config(kind="openai", url="http://127.0.0.1:9"))) == [
        "library/reader:14b", "library/embedder"]   # it goes by the routes, not by the server the app asks about the reader
    ollama.elsewhere = {"local-reader"}   # on a server of your own, an Ollama included (#397): left as it is
    assert model_download.missing(c) == {"library/embedder": ["local-embed"]}
    ollama.routes = []
    assert not model_download.missing(c)


def test_nothing_is_missing_while_ollama_does_not_answer(ollama, monkeypatch):
    ollama.elsewhere = {"local-reader", "local-embed"}   # the routes lead to a bundled Ollama that is down
    monkeypatch.setattr(runs, "BUNDLED_OLLAMA", "http://127.0.0.1:9")
    assert not model_download.missing(_config())
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")   # and the gateway
    assert not model_download.missing(_config())


def test_a_download_says_how_far_it_is_and_why_it_stopped(ollama, monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):   # a proxy is for what is outside your network
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    seen = []
    model_download.pull("reader:14b", lambda done, total: seen.append((done, total)), ollama.url)
    assert seen == [(1_000_000_000, 4_000_000_000), (1_000_000_000, 5_000_000_000)]
    for lines, status, why in (([{"error": "no space left on device"}], 200, "no space left on device"),
                               ([{"status": "pulling manifest"}], 200, "stopped before it was done"),
                               ([{}], 500, "Ollama answered 500")):
        ollama.lines, ollama.status = lines, status
        with pytest.raises(model_download.DownloadFailed, match=why):
            model_download.pull("reader:14b", lambda *a: None, ollama.url)
    with pytest.raises(model_download.DownloadFailed, match="ConnectError"):
        model_download.pull("reader:14b", lambda *a: None, "http://127.0.0.1:9")


@needs_db
def test_the_worker_downloads_what_is_missing_and_the_jobs_that_need_it_wait_meanwhile(conn, ollama, monkeypatch):
    states = []
    save = model_download._save
    monkeypatch.setattr(model_download, "_save", lambda s: (save(s), states.append(s and (s["model"], s["next"], s["done"]))))
    monkeypatch.setattr(model_download, "SAVE_SECONDS", 0)
    ollama.lines = [{"error": "the network went"}]
    assert model_download.fetch_missing(_config()) == []
    s = model_download.state(conn)
    assert (s["model"], s["next"], s["failed"]) == (None, [], dict.fromkeys(("reader:14b", "embedder"), "the network went"))
    conn.commit()

    asked = []
    monkeypatch.setattr(jobs, "claim", lambda c, queue, leave=(): asked.append(set(leave)))
    worker._pass("gpu", conn, True, False, {"budget_checked": 0.0})
    assert set(jobs.MODEL_TYPES) <= asked[-1]

    ollama.lines = None
    states.clear()
    assert model_download.fetch_missing(_config()) == ["reader:14b", "embedder"] == ollama.pulled[2:]
    assert states == [("reader:14b", ["embedder"], 0), ("reader:14b", ["embedder"], 1_000_000_000),
                      ("reader:14b", ["embedder"], 1_000_000_000), ("embedder", [], 0), ("embedder", [], 1_000_000_000),
                      ("embedder", [], 1_000_000_000), None]
    assert model_download.state(conn) is None
    conn.commit()
    worker._pass("gpu", conn, True, False, {"budget_checked": 0.0})
    assert asked[-1] == set()


@needs_db
@pytest.mark.parametrize("have, left, held", [
    ("reader:14b", "embedder", {"embed_sessions", "embed_passages", "ask", "prepare_for_apps", jobs.GROUPING}), ("embedder:latest", "reader:14b", {*jobs.CHAT_TYPES, "prepare_for_apps", "app_messages_read"})])
def test_a_model_that_cant_be_downloaded_holds_only_its_own_jobs(conn, ollama, monkeypatch, have, left, held):
    ollama.have, ollama.lines = [have], [{"error": "no internet"}]
    assert model_download.fetch_missing(_config()) == [] and ollama.pulled == [left]
    asked = []
    monkeypatch.setattr(jobs, "claim", lambda c, queue, leave=(): asked.append(set(leave)))
    worker._pass("gpu", conn, True, False, {"budget_checked": 0.0})
    assert asked == [held]


@needs_db
def test_a_mistyped_reader_doesnt_keep_the_search_model_away(conn, ollama, monkeypatch):
    states, pull = [], model_download.pull

    def only_the_search_model(name, progress):
        states.append(model_download.state(conn))
        conn.commit()
        if name == "reader:14b":
            raise model_download.DownloadFailed("file does not exist")
        pull(name, progress)
    monkeypatch.setattr(model_download, "pull", only_the_search_model)
    assert model_download.fetch_missing(_config()) == ["embedder"] == ollama.pulled
    assert states[1]["model"] == "embedder" and states[1]["failed"] == {"reader:14b": "file does not exist"}
    s = model_download.state(conn)
    assert s["failed"] == {"reader:14b": "file does not exist"} and s["for"] == {"reader:14b": ["reading"]}
    assert models.held(conn, _config()) == jobs.CHAT_TYPES | {"prepare_for_apps", "app_messages_read"}


@needs_db
def test_a_job_whose_model_isnt_there_yet_doesnt_stop_the_others(conn, monkeypatch):
    def not_yet(*a, **k):
        raise ModelMissing("the model server doesn't have this model yet")
    monkeypatch.setattr(worker, "run_job", not_yet)
    job = jobs.enqueue(conn, "embed_sessions", {})
    conn.commit()
    worker._run("gpu", conn, _config(), job, "embed_sessions", {}, 1)
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "pending"
    assert health.state(conn)["down_since"] is None


@needs_db
def test_the_model_comparison_downloads_the_second_model_first(conn, ollama, capsys, monkeypatch, tmp_path):
    from argparse import Namespace
    from tealeaves.__main__ import cmd_model_bakeoff
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    ollama.have = ["reader:14b"]
    args = Namespace(model_a="local-reader", model_b="local-reader-alt", n=2, seed=0)
    with pytest.raises(SystemExit, match="model-bakeoff"):   # an empty database has no conversations to compare
        cmd_model_bakeoff(args)
    assert ollama.pulled == ["second:14b"] and "downloading second:14b" in capsys.readouterr().out
    ollama.have, ollama.lines = ["reader:14b"], [{"error": "no space left on device"}]
    with pytest.raises(SystemExit, match="second:14b couldn't be downloaded: no space left on device"):
        cmd_model_bakeoff(args)


@needs_db
def test_the_watch_goes_on_after_an_error_until_it_is_stopped(conn, monkeypatch):
    stop, looks = threading.Event(), []

    def look(c):
        looks.append(1)
        if len(looks) == 2:
            stop.set()
        raise RuntimeError("the database went")
    monkeypatch.setattr(model_download, "fetch_missing", look)
    monkeypatch.setattr(model_download, "CHECK_SECONDS", 0)
    model_download.watch(stop)
    assert len(looks) == 2


@needs_db
def test_status_says_how_far_the_download_is(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    client = TestClient(app)
    health.mark_down(conn, "the model server doesn't have this model yet")
    now = {"model": "reader:14b", "next": ["embedder"], "done": 3_221_225_472, "total": 9_663_676_416, "failed": {},
           "for": {"reader:14b": ["reading"], "embedder": ["search"]}}
    conn.commit()
    model_download._save(now)
    page = client.get("/status").text
    assert "The language model reader:14b is downloading: 3.0 GB of 9.0 GB." in page and "Next: embedder." in page
    assert "the model server isn&#39;t answering" not in page and "model server isn't answering" not in page
    model_download._save({**now, "model": None, "failed": {"reader:14b": "no space left on device"}})
    page = client.get("/status").text
    assert "couldn&#39;t be downloaded" in page or "couldn't be downloaded" in page
    assert "no space left on device" in page and "Summaries, ratings and questions wait for it" in page
    model_download._save({**now, "model": None, "failed": {"reader:14b": "no internet", "embedder": "no internet"}})
    assert [client.get("/status").text.count(f'data-key="{key}"') for key in ("download", "download-search")] == [1, 1]
    model_download._save({**now, "model": None, "failed": {"embedder": "no internet"}, "for": {"embedder": ["search"]}})
    page = client.get("/status").text
    assert "The search model embedder couldn" in page and "Summaries don&#39;t need it." in page.replace("don't", "don&#39;t")
    assert "Summaries, ratings and questions wait" not in page
    cfg.set_state(conn, model_download.KEY, {**now, "at": 1.0})   # a worker that stopped long ago
    conn.commit()
    assert "is downloading" not in client.get("/status").text


def test_a_job_waits_for_a_model_the_bundled_ollama_does_not_have_yet(ollama):
    import httpx
    said = "OllamaException - {\"error\":\"model 'reader:14b' not found\"}"
    routes = ollama.routes
    elsewhere = [(a, m.replace("ollama", "openai")) for a, m in routes]
    for there, own, reader, search in (
            (routes, set(), "it comes", "it comes"),
            (elsewhere, set(), "missing", "missing"),   # LLM_API_BASE without the MODEL_SERVER lines
            (routes, {"local-reader", "local-embed"}, "missing", LLMError)):   # an Ollama of your own, which can't be asked
        ollama.routes, ollama.elsewhere = there, own
        llm = LLM(_config())
        llm.http = httpx.Client(base_url="http://gateway", transport=httpx.MockTransport(
            lambda request: httpx.Response(404, text=said)))
        for call, expected in ((lambda: llm.chat("local-reader", [{"role": "user", "content": "x"}]), reader),
                               (lambda: llm.embed(["x"]), search)):   # the answer names the reader, not the search model
            with pytest.raises(LLMError) as e:
                call()
            if expected is LLMError:
                assert type(e.value) is LLMError
            else:
                assert type(e.value) is ModelMissing and e.value.comes is (expected == "it comes")


def test_without_a_graphics_card_mood_comes_from_the_word_list(monkeypatch, tmp_path):
    """GPU in .env: empty is none. An .env from before 0.13.0 has no such line, and the compose file then says nvidia."""
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    for gpu, backend in ((None, "transformers"), ("nvidia", "transformers"), ("", "lexicon")):
        monkeypatch.delenv("TEALEAVES_GPU", raising=False)
        if gpu is not None:
            monkeypatch.setenv("TEALEAVES_GPU", gpu)
        assert cfg.Config.load().get("analysis.classifier.backend") == backend
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND", "transformers")   # one you set wins
    assert cfg.Config.load().get("analysis.classifier.backend") == "transformers"
    assert cfg.DEFAULTS["analysis"]["classifier"]["backend"] == "transformers"


@needs_db
def test_the_demo_fills_only_an_empty_database(conn, capsys, tmp_path, monkeypatch):
    from tealeaves.__main__ import cmd_demo
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("PSEUDONYM_KEY", "not a key")
    with pytest.raises(SystemExit):
        cmd_demo(None)
    monkeypatch.delenv("PSEUDONYM_KEY")
    conn.execute("INSERT INTO persons (display_name) VALUES ('Someone')")
    conn.commit()
    cmd_demo(None)
    assert "left as it is" in capsys.readouterr().out
    assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == 1
    conn.execute("DELETE FROM persons")
    conn.commit()
    conn.execute("INSERT INTO auth_config DEFAULT VALUES")   # as a new database has it
    conn.commit()
    for change, undo in (("UPDATE auth_config SET client_id = 'mine'", "UPDATE auth_config SET client_id = ''"),
                         ("INSERT INTO mcp_tokens (name, token_hash, last4, scope) VALUES ('mine', 'x', 'abcd', '{}')", "DELETE FROM mcp_tokens"),
                         ("INSERT INTO settings (key, value, source) VALUES ('me.names', '[\"Mine\"]', 'ui')",
                          "DELETE FROM settings WHERE key = 'me.names'")):
        conn.execute(change)
        conn.commit()
        cmd_demo(None)
        assert "left as it is" in capsys.readouterr().out and not conn.execute("SELECT count(*) FROM persons").fetchone()[0], change
        conn.execute(undo)
        conn.commit()
    cmd_demo(None)
    assert "loaded the demo data" in capsys.readouterr().out
    with db.tx() as c:
        assert c.execute("SELECT count(*) FROM persons").fetchone()[0] > 3
        c.execute("UPDATE persons SET display_name = 'Changed since' WHERE id = 1")
    cmd_demo(None)   # a second start
    assert "left as it is" in capsys.readouterr().out
    assert conn.execute("SELECT display_name FROM persons WHERE id = 1").fetchone()[0] == "Changed since"
    assert (tmp_path / "admin_password").read_text()
