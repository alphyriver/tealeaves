"""What a new user meets first (#586): another port for connected apps, an install without a language model, and who you are.
Invented names and numbers only. The tests with conn need DATABASE_URL."""
import json
import time

import pytest

from tealeaves import ask, chats, health, model_download, models, readiness
from tealeaves import config as cfg
from tealeaves import telegram_account as tg
from tealeaves.importers import telegram_desktop
from tealeaves.privacy import gate
from test_overview import _client, _flat
from test_run_pins import needs_db
from test_single_chat_owner import KAI, ME, _chat, _full

pytestmark = needs_db
NONE = {"kind": "none"}
CALM = "No language model is set up."


@pytest.fixture(autouse=True)
def _a_new_install(monkeypatch):
    for name in ("TEALEAVES_DEMO", "TEALEAVES_CONFIG", "MCP_PUBLISH_PORT", *models.SERVER_LINES, *(line for line, _m in models.LINES.values())):
        monkeypatch.delenv(name, raising=False)


# ---- the port for connected apps

@pytest.mark.parametrize("env, shown", [({}, ":8081/mcp"), ({"MCP_PUBLISH_PORT": "18082"}, ":18082/mcp"),
                                        ({"MCP_PUBLISH_PORT": ""}, ":8081/mcp"), ({"MCP_PUBLISH_PORT": "8090-8099"}, ":8081/mcp"),
                                        ({"MCP_PUBLISH_PORT": "18082", "TEALEAVES_CONFIG": "/none.yaml"}, ":8081/mcp"),  # app/docker-compose.yml
                                        ({"MCP_PUBLISH_PORT": "18082", "TEALEAVES__MCP__PUBLIC_URL": "https://mcp.example.com/mcp"},
                                         "https://mcp.example.com/mcp")])
def test_the_apps_page_shows_the_port_that_is_published(conn, monkeypatch, env, shown):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    page = _client().get("/apps").text
    assert shown in page and (":18082" in page) is (":18082" in shown) and (":8081/mcp" in page) is (":8081" in shown)


# ---- an install without a model

def _as_the_worker_finds_it(conn, place="unknown"):
    """What the worker records with the gateway up and nothing at the bundled Ollama's address."""
    c = cfg.Config.load(conn)
    gate._keep(conn, gate.PLACE_KEY, place, *gate._whose(c))
    gate._keep(conn, gate.EMBED_KEY, place, gate._whose(c)[0], "local-embed")
    cfg.set_state(conn, models.KEY, {"at": time.time(), "server": "ollama", "routes": [
        {"alias": a, "model": m, "place": place, "server": "s", "at": "one", "bundled": a != "outside-reader",
         "has": models.DOWN} for a, (_line, m) in models.LINES.items()]})
    health.mark_down(conn, "refused", alias="local-reader")
    gate.note_unchecked(conn)
    conn.commit()


@pytest.mark.no_model
@pytest.mark.real_reader_place
def test_an_install_without_a_model_says_so_calmly(conn):
    _as_the_worker_finds_it(conn)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', 'k')")
    cfg.set_state(conn, readiness.LIST, "open")
    conn.commit()
    c = _client()
    pages = {path: _flat(c.get(path).text) for path in ("/", "/status", "/ask", "/settings/models", "/settings/sharing", "/requests/checks")}
    for path, page in pages.items():
        for wrong in ("outside your network", "outside it", "isn't answering", "can't tell where", "wait for the name check", "need a look"):
            assert wrong not in page, (path, wrong)
    for path in ("/", "/status", "/ask", "/requests/checks"):
        assert "No language model is set up" in pages[path], path
    assert pages["/status"].count(CALM) == 1 and "ratings, search by meaning and Ask need one" in pages["/status"]
    assert 'href="/settings/models">Add a model</a>' in c.get("/status").text
    parts = {p["key"]: p for p in readiness.parts(conn, cfg.Config.load(conn), NONE)}
    assert {k: parts[k]["word"] for k in ("readings", "search", "ask")} == dict.fromkeys(("readings", "search", "ask"), "Not set up")
    assert parts["outside"]["text"] == "Nothing goes to an outside model."
    assert "See that the models answer Not set up" in pages["/"] and "Read a first summary Not set up" in pages["/"]
    # the page of the models says what sets one up
    assert "COMPOSE_PROFILES=ollama" in pages["/settings/models"] and "LLM_API_BASE=http" in pages["/settings/models"]
    roles = {r.id: r for r in models.roles(conn, cfg.Config.load(conn))}
    assert {roles[i].state for i in ("reader", "embeddings", "comparison")} == {"unset"}
    # and a question isn't kept to wait for nothing
    r = c.post("/ask", data={"question": "When did we last talk about moving?"})
    assert r.status_code == 422 and "Questions need a language model" in _flat(r.text)
    assert conn.execute("SELECT count(*) FROM questions").fetchone()[0] == 0


@pytest.mark.no_model
def test_only_the_words_change_and_never_what_may_be_sent(conn):
    _as_the_worker_finds_it(conn)
    c = cfg.Config.load(conn)
    assert not models.set_up(conn, c)
    assert gate.embedding_refused(conn, c) == "unknown" and gate.unchecked(conn)
    with pytest.raises(ask.QuestionError):
        ask.ask(conn, "Where?")


@pytest.mark.no_model
@pytest.mark.real_reader_place
@pytest.mark.parametrize("line, value", [
    ("COMPOSE_PROFILES", "obs, ollama"), ("COMPOSE_PROFILES", "*"), ("LLM_API_BASE", "http://192.168.1.20:8080/v1"),
    ("LLM_READER_API_BASE", "http://192.168.1.20:8080/v1"), ("LLM_READER", "openai/reader"), ("LLM_EMBED", "openai/embedder"),
    ("LLM_OUTSIDE", "provider/model"), ("TEALEAVES__LLM__BASE_URL", "http://gateway:4000/v1"),
    ("TEALEAVES__LLM__MODEL_SERVER__URL", "http://192.168.1.20:8080"), ("TEALEAVES__ANALYSIS__OUTSIDE__ENABLED", "true"),
    ("TEALEAVES_CONFIG", "/none.yaml")])
def test_a_model_that_was_set_and_is_down_still_says_so(conn, monkeypatch, line, value):
    monkeypatch.setenv(line, value)
    _as_the_worker_finds_it(conn)
    page = _flat(_client().get("/status").text)
    assert "Summaries are paused: the model server isn't answering." in page and CALM not in page
    if line != "TEALEAVES__LLM__BASE_URL":   # what was recorded is about the gateway before
        assert "may be outside your network" in page and "Failed" in page
    assert "Summaries are paused" in _flat(_client().get("/").text)


SEEN = {
    "an answer": lambda conn: health.mark_ok(conn, "local-reader"),
    "a server without the model": lambda conn: health.mark_missing(conn, "local-reader", "reader:14b"),
    "a download": lambda conn: cfg.set_state(conn, model_download.KEY, {
        "model": "reader:14b", "next": [], "done": 1, "total": 9, "failed": {}, "for": {"reader:14b": ["reading"]}, "at": time.time()}),
    "an address on your network": lambda conn: _as_the_worker_finds_it(conn, "lan"),
    "a request": lambda conn: conn.execute("INSERT INTO llm_usage (route, model, job_type) VALUES ('local', 'local-reader', 'topics')"),
    "a gateway of its own": lambda conn: cfg.set_state(conn, models.KEY, {"at": 0, "server": "", "routes": [
        {"alias": "local-reader", "model": "openai/reader", "place": "lan", "bundled": False}]}),
}


@pytest.mark.no_model
@pytest.mark.parametrize("what", SEEN)
def test_a_model_that_was_ever_seen_counts_though_no_line_names_it(conn, what):
    """As with `docker compose --profile ollama`, which no container can see."""
    assert not models.set_up(conn, cfg.Config.load(conn))
    SEEN[what](conn)
    assert models.set_up(conn, cfg.Config.load(conn))
    if what in ("an answer", "an address on your network", "a request"):   # what the others leave comes with one of these
        _as_the_worker_finds_it(conn)   # it is gone again
        assert models.set_up(conn, cfg.Config.load(conn))


@pytest.mark.no_model
def test_the_steps_of_an_import_say_what_needs_a_model(conn, monkeypatch):
    from test_reading_pages import _seed
    _seed(conn)
    for table in ("findings", "embeddings", "llm_usage"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM jobs")
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', 'k')")
    conn.commit()
    page = _flat(_client().get("/status").text)
    assert page.count("Needs a language model") == 2 and "The worker is writing conversation summaries" not in page
    assert "Not summarised yet" not in _flat(_client().get("/").text)
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    page = _flat(_client().get("/status").text)
    assert "Needs a language model" not in page and "The worker is writing conversation summaries" in page
    assert "Not summarised yet" in _flat(_client().get("/").text)


# ---- who you are

def _who(conn) -> bool:
    cfg.set_state(conn, readiness.LIST, "open")
    c = cfg.Config.load(conn)
    steps = readiness.setup(conn, c, lambda: readiness.parts(conn, c, NONE))["steps"]
    return next(s["done"] for s in steps if s["key"] == "who")


def _load(conn, tmp_path, data, name="result.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    telegram_desktop.import_file(conn, path, cfg.Config.load(conn))


def test_an_export_with_your_account_says_who_you_are(conn, tmp_path):
    assert not _who(conn)
    data = _full([_chat(KAI, [KAI, ME])])
    data["personal_information"] = {"user_id": ME, "first_name": "Sam", "last_name": "Orlo"}
    _load(conn, tmp_path, data)
    assert _who(conn)
    conn.execute("DELETE FROM own_names")   # an account without a name still has its id
    assert _who(conn)


def test_a_guess_from_one_chat_isnt_enough_until_something_says_it(conn, tmp_path):
    _load(conn, tmp_path, _chat(KAI, [KAI, ME]))
    assert conn.execute("SELECT report->'owner_guess'->>'id' FROM imports").fetchone()[0] == f"user{ME}"
    assert not _who(conn)
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0], keep_out=False)
    assert not _who(conn)
    data = _full([_chat(KAI, [KAI, ME])])
    data["personal_information"] = {"user_id": ME, "first_name": "Sam", "last_name": "Orlo"}
    _load(conn, tmp_path, data, "second.json")
    assert _who(conn)


@pytest.mark.parametrize("line, value, done", [
    ("TEALEAVES__ME__DISPLAY_NAME", "Sam", True), ("TEALEAVES__ME__DISPLAY_NAME", "Me", False),
    ("TEALEAVES__ME__NAMES", "[Sam]", True), ("TEALEAVES__ME__TELEGRAM_USER_ID", "11", True)])
def test_what_was_set_says_who_you_are(conn, monkeypatch, line, value, done):
    monkeypatch.setenv(line, value)
    assert _who(conn) is done


def test_the_connected_account_says_who_you_are(conn, monkeypatch):
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    assert _who(conn)
