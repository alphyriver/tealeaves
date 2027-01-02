"""An install without a large language model (#296): LLM_READER=none leaves the reading model out, and the search model can run alone.
Invented names and numbers only. The tests with conn need DATABASE_URL."""
import threading
import time

import pytest

from tealeaves import config as cfg
from tealeaves import health, jobs, leftovers, model_download, models, readiness, runs, worker
from tealeaves.privacy import gate
from test_cov_worker import fake_llm  # noqa: F401  (a fixture)
from test_first_install import NONE, _a_new_install, _as_the_worker_finds_it  # noqa: F401  (a fixture)
from test_overview import _client, _flat
from test_run_pins import needs_db

WAYS = {"counts": {}, "search": {"COMPOSE_PROFILES": "ollama", "LLM_READER": "none"}, "own": {"COMPOSE_PROFILES": "ollama"}}
PAGES = ("/", "/status", "/ask", "/search", "/you/follow-ups", "/settings/models", "/settings/sharing", "/requests/checks")
WRONG = ("outside your network", "outside it", "isn't answering", "can't tell where", "wait for the name check", "need a look", "Failing",
         "paused", "couldn't be downloaded")


def _way(monkeypatch, way: str) -> None:
    monkeypatch.delenv("COMPOSE_PROFILES", raising=False)
    for name, value in WAYS[way].items():
        monkeypatch.setenv(name, value)


def _as_the_worker_finds_the_search_model(conn):
    """What the worker records with the search model alone: the gateway doesn't list local-reader, which counts as outside."""
    _as_the_worker_finds_it(conn, "lan")
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.PLACE_KEY}",))
    gate._keep(conn, gate.PLACE_KEY, "outside", *gate._whose(cfg.Config.load(conn)), sure=False)
    known = cfg.get_state(conn, models.KEY)
    cfg.set_state(conn, models.KEY, {**known, "routes": [{**r, "has": True} for r in known["routes"] if r["alias"] != "local-reader"]})
    health.mark_ok(conn, "local-embed")
    gate._forget_place()
    conn.commit()


@pytest.mark.parametrize("line,left", [("none", True), (" None ", True), ("", False), ("ollama_chat/none", False), (None, False)])
def test_one_line_leaves_the_reading_model_out(monkeypatch, line, left):
    monkeypatch.delenv("LLM_READER", raising=False)
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
    if line is not None:
        monkeypatch.setenv("LLM_READER", line)
    c = cfg.Config(cfg.DEFAULTS)
    assert cfg.reader_left_out() is left
    assert ("local-reader" in model_download.in_use(c)) is not left and "local-embed" in model_download.in_use(c)
    monkeypatch.setenv("TEALEAVES_CONFIG", "/none.yaml")  # app/docker-compose.yml: its gateway reads a file of its own
    assert not cfg.reader_left_out()


@pytest.mark.parametrize("embed,kind", [("ollama/bge-m3", "ollama"), ("", "ollama"), ("openai/bge-m3", "openai")])
def test_a_server_of_your_own_is_then_the_search_models(monkeypatch, embed, kind):
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
    for name, value in {"LLM_READER": "none", "READER_MODEL": "none", "LLM_EMBED": embed, "READER_API_BASE": "http://192.168.1.20:8080/v1"}.items():
        monkeypatch.setenv(name, value)
    assert runs.model_server(cfg.Config(cfg.DEFAULTS)) == (kind, "http://192.168.1.20:8080/v1")
    monkeypatch.setenv("LLM_EMBED_API_BASE", "http://192.168.1.22:8080/v1")
    assert runs.model_server(cfg.Config(cfg.DEFAULTS))[1] == "http://192.168.1.22:8080/v1"
    assert runs.model_server(cfg.Config(cfg.DEFAULTS))[0] == kind


@needs_db
@pytest.mark.no_model
@pytest.mark.real_reader_place
def test_every_page_is_calm_with_the_search_model_alone(conn, monkeypatch):
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', 'k')")
    cfg.set_state(conn, readiness.LIST, "open")
    conn.commit()
    client = _client()
    pages = {path: _flat(client.get(path).text) for path in PAGES}
    for path, page in pages.items():
        assert not [wrong for wrong in WRONG if wrong in page], path
    for path in ("/status", "/ask"):
        assert "The search model is the only one here." in pages[path] and "need a large model" in pages[path], path
        assert "No language model is set up." not in pages[path] and "--profile ollama" not in pages[path], path
    c = cfg.Config.load(conn)
    parts = {p["key"]: p for p in readiness.parts(conn, c, NONE)}
    assert [parts[k]["word"] for k in ("readings", "ask")] == ["Not set up"] * 2 and "search" not in parts  # it searches summaries
    assert parts["meaning"]["word"] != "Not set up"
    roles = {r.id: r for r in models.roles(conn, c)}
    assert (roles["reader"].state, roles["comparison"].state, roles["embeddings"].state) == ("unset", "unset", "ready")
    assert "LLM_READER=none" in roles["reader"].note and roles["reader"].line == "LLM_READER=ollama_chat/qwen2.5:14b"
    answered = next(s for s in readiness.setup(conn, c, lambda: list(parts.values()))["later"] if s["key"] == "models")
    assert not answered["done"]  # by the search model's answer
    assert not [kept for kept in leftovers.can_stay(conn, c) if kept.key == "own_outside"]
    assert "Search model only" in pages["/settings/models"]
    r = client.post("/ask", data={"question": "When did we last talk about moving?"})
    assert r.status_code == 422 and "Questions need a language model of your own" in _flat(r.text)


@needs_db
@pytest.mark.no_model
@pytest.mark.real_reader_place
@pytest.mark.parametrize("sign", [
    "INSERT INTO llm_usage (route, model, job_type) VALUES ('local', 'm', 'session_summary')",
    "INSERT INTO findings (kind, route, model, payload, job_key, prompt_version) VALUES ('summary', 'local', 'm', '{}', 'k', '1')",
    "INSERT INTO check_batches (kind, purpose, title) VALUES ('pairs', 'model', 'Two models')",
    gate.MAYBE_OUTSIDE_KEY, gate.READ_BY_HAND_KEY])
def test_delete_says_so_when_a_large_model_read_here_before(conn, monkeypatch, sign):
    """Any sign that one did is enough: what it read may have been at an outside address."""
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    c = cfg.Config.load(conn)
    for other in ("INSERT INTO llm_usage (route, model, job_type) VALUES ('local', 'bge-m3', 'embed')",
                  "INSERT INTO check_batches (kind, purpose, title) VALUES ('sentiment', 'labels', 'Yours')"):
        conn.execute(other)
    assert not [kept for kept in leftovers.can_stay(conn, c) if kept.key == "own_outside"]
    if sign.startswith("INSERT"):
        conn.execute(sign)
    else:
        cfg.set_state(conn, sign, {"local-reader": 1.0})
    assert [kept for kept in leftovers.can_stay(conn, c) if kept.key == "own_outside"]


@needs_db
@pytest.mark.no_model
def test_only_what_the_search_model_does_is_taken_up(conn, monkeypatch, fake_llm):  # noqa: F811
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    c = cfg.Config.load(conn)
    left = set(worker._leave(conn, c, False))
    assert left == jobs.CHAT_TYPES | {"prepare_for_apps", "app_messages_read"}
    jobs.enqueue(conn, "session_summary", {"chat_id": 0})
    conn.commit()
    assert worker.loop("gpu", threading.Event(), once=True) == 0 and fake_llm == []
    monkeypatch.delenv("COMPOSE_PROFILES")  # no search model either
    _as_the_worker_finds_it(conn)  # and the gateway's list as shipped
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.EMBED_KEY}",))
    conn.commit()
    health.mark_ok(conn, "outside-reader")  # an answer of another model says nothing of this one
    assert not models.has_search(conn, cfg.Config.load(conn))
    assert set(worker._leave(conn, cfg.Config.load(conn), False)) >= jobs.MODEL_TYPES
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    monkeypatch.delenv("LLM_READER")  # a large one is added: what waited is read then
    _as_the_worker_finds_it(conn, "lan")
    conn.execute("DELETE FROM settings WHERE key = 'state.own_model_unchecked'")
    health.mark_ok(conn, "local-reader")
    conn.commit()
    assert "session_summary" not in worker._leave(conn, cfg.Config.load(conn), False)
    assert worker.loop("gpu", threading.Event(), once=True) == 1


@needs_db
@pytest.mark.no_model
def test_the_search_model_alone_says_so_when_it_is_down(conn, monkeypatch):
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    health.mark_down(conn, "refused", alias="local-embed")
    conn.commit()
    page = _flat(_client().get("/status").text)
    assert "Search by meaning is paused: the search model bge-m3 isn't answering." in page
    assert "Summaries are paused" not in page and "Questions" not in page.split("Search by meaning is paused")[1][:300]
    cfg.set_state(conn, model_download.KEY, {"model": "bge-m3", "next": [], "done": 1, "total": 9, "failed": {}, "for": {"bge-m3": ["search"]},
                                             "at": time.time()})
    conn.commit()
    page = _flat(_client().get("/status").text)
    assert "Search by meaning starts by itself once it is here. Everything else goes on meanwhile." in page and "Questions and" not in page


@needs_db
@pytest.mark.no_model
@pytest.mark.parametrize("line", ["download", "lan", "TEALEAVES__ANALYSIS__MODELS__EMBED", "TEALEAVES__LLM__MODEL_SERVER__URL", "LLM_EMBED"])
def test_a_search_model_is_seen_though_compose_was_started_with_a_flag(conn, monkeypatch, line):
    monkeypatch.setenv("LLM_READER", "none")
    _as_the_worker_finds_it(conn)
    assert not models.has_search(conn, cfg.Config.load(conn))
    page = _flat(_client().get("/status").text)
    assert "No language model is set up." in page and "--profile ollama" in page
    if line == "download":
        cfg.set_state(conn, model_download.KEY, {"model": "bge-m3", "next": [], "done": 1, "total": 9, "failed": {},
                                                 "for": {"bge-m3": ["search"]}, "at": time.time()})
    elif line == "lan":
        gate._keep(conn, gate.EMBED_KEY, "lan", gate._whose(cfg.Config.load(conn))[0], "local-embed")
    else:
        monkeypatch.setenv(line, "http://192.168.1.20:8080")
    conn.commit()
    assert models.has_search(conn, cfg.Config.load(conn))


@needs_db
@pytest.mark.no_model
def test_what_the_outside_model_writes_waits_for_the_gateway_and_says_so(conn, monkeypatch):
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    for key, value in {"analysis.outside.enabled": True, "analysis.routes.self_profile": "outside",
                       "analysis.outside.privacy_level": "as_written"}.items():
        cfg.set_ui_setting(conn, key, value)
    jobs.enqueue(conn, "session_summary", {"chat_id": 0})
    conn.commit()
    c = cfg.Config.load(conn)
    left = worker._leave(conn, c, False)
    assert "self_profile" not in left and "session_summary" in left   # each kind for itself
    assert models.writes(conn, c) and not models.writes(conn, c, "session_summary")
    readings = next(p for p in readiness.parts(conn, c, NONE) if p["key"] == "readings")
    assert readings["text"] == "For a large model of your own, which LLM_READER=none leaves out."
    health.mark_down(conn, "refused", gateway=True)
    conn.commit()
    assert "self_profile" in worker._leave(conn, c, False)
    page = _flat(_client().get("/status").text)
    assert "Summaries are paused: the model server isn't answering." in page and "Search by meaning is paused" not in page


@needs_db
@pytest.mark.no_model
@pytest.mark.parametrize("level,check,goes", [("careful", True, False), ("careful", False, False), ("own_decision", True, False),
                                              ("own_decision", False, True), ("as_written", True, True)])
def test_the_outside_model_writes_without_your_own_only_where_no_check_needs_it(conn, monkeypatch, level, check, goes):
    _way(monkeypatch, "search")
    _as_the_worker_finds_the_search_model(conn)
    for key, value in {"analysis.outside.enabled": True, "analysis.routes.session_summary": "outside", "analysis.outside.privacy_level": level,
                       "anonymiser.llm_sweep": check}.items():
        cfg.set_ui_setting(conn, key, value)
    conn.commit()
    c = cfg.Config.load(conn)
    left = worker._leave(conn, c, False)
    assert ("session_summary" not in left) is goes and models.writes(conn, c) is goes and not models.has_reader(conn, c)
    assert {"topics", "ask"} <= set(left)
    assert ("The search model is the only one here." in _flat(_client().get("/status").text)) is not goes


@needs_db
@pytest.mark.no_model
@pytest.mark.real_reader_place
@pytest.mark.parametrize("place", ["lan", "outside", "unknown"])
def test_what_may_leave_is_the_same_in_every_way(conn, monkeypatch, place):
    said = {}
    for way in WAYS:
        _way(monkeypatch, way)
        _as_the_worker_finds_it(conn, place)
        gate._forget_place()
        c = cfg.Config.load(conn)
        said[way] = (gate.status(conn, c), gate.reader_place(c), gate.embedding_refused(conn, c), gate.unchecked(conn), gate.reader_on_network(c))
        monkeypatch.delenv("LLM_READER", raising=False)
    assert said["counts"] == said["search"] == said["own"] and not said["own"][0]["open"]


@needs_db
@pytest.mark.no_model
@pytest.mark.parametrize("way", WAYS)
def test_setting_up_can_be_finished_without_a_large_model(conn, monkeypatch, way):
    _way(monkeypatch, way)
    cfg.set_state(conn, readiness.LIST, "open")
    cfg.set_ui_setting(conn, "me.names", ["Kai"])
    conn.commit()
    c, own = cfg.Config.load(conn), way == "own"
    found = readiness.setup(conn, c, lambda: readiness.parts(conn, c, NONE))
    assert [s["key"] for s in found["later"]] == ([] if own else ["models", "summary"])
    assert ("models" in [s["key"] for s in found["steps"]]) is own and found["done"] == 1
    page = _flat(_client().get("/").text)
    assert f"1 of {len(found['steps'])} steps done" in page and ("If you add a large model later" in page) is not own
    conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana', true)")
    parts = [{**p, "state": "ready"} if p["key"] in ("chats", "backups") else p for p in readiness.parts(conn, c, NONE)]
    done = readiness.setup(conn, c, lambda: parts)
    assert (done is None) is not own and (cfg.get_state(conn, readiness.LIST) == "closed") is not own
