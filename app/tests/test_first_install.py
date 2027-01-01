"""What a new user meets first (#586): another port for connected apps, an install without a language model, and who you are.
Invented names and numbers only. The tests with conn need DATABASE_URL."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves import ask, chats, health, jobs, model_download, models, readiness, worker
from tealeaves import config as cfg
from tealeaves import telegram_account as tg
from tealeaves.importers import telegram_desktop
from tealeaves.importers.common import recover_interrupted
from tealeaves.privacy import gate
from test_cov_worker import fake_llm  # noqa: F401  (a fixture)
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
    for path in ("/status", "/ask", "/requests/checks"):
        assert "No language model is set up" in pages[path], path
    assert pages["/status"].count(CALM) == 1 and "suggested follow-ups, ratings and Ask need a large model" in pages["/status"]
    assert 'href="/settings/models">Add a model</a>' in c.get("/status").text
    # the app can't see a flag, so Status says what to do after one, and the other pages don't
    assert [path for path in pages if "--profile ollama" in pages[path]] == ["/status"]
    assert "it hasn't answered yet. Put COMPOSE_PROFILES=ollama in .env" in pages["/status"]
    parts = {p["key"]: p for p in readiness.parts(conn, cfg.Config.load(conn), NONE)}
    assert {k: parts[k]["word"] for k in ("readings", "search", "ask")} == dict.fromkeys(("readings", "search", "ask"), "Not set up")
    assert parts["outside"]["text"] == "Nothing goes to an outside model."
    assert "If you add a large model later See that the models answer Summaries, topics, suggested follow-ups, ratings and Ask need one." in pages["/"] and "Read a first summary" in pages["/"]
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
    assert not models.has_reader(conn, c)
    assert gate.embedding_refused(conn, c) == "unknown" and gate.unchecked(conn)
    with pytest.raises(ask.QuestionError):
        ask.ask(conn, "Where?")


@pytest.mark.no_model
@pytest.mark.real_reader_place
def test_a_connected_app_reads_that_there_is_no_model(conn):
    """#587: it read that your own model is at an outside address. Only the words differ: the gate is as shut as before."""
    from types import SimpleNamespace

    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    c = cfg.Config.load(conn)
    for place, says in (("unknown", "where your own model runs couldn't be checked"), ("outside", "the model gateway doesn't list it")):
        _as_the_worker_finds_it(conn, place)
        gate._forget_place()
        before = gate.status(conn, c)
        told, by_default = gate.reasons(before, models.has_reader(conn, c)), gate.reasons(before)
        assert told.count(gate.NO_MODEL) == 1 and not any("own model" in why for why in told)
        assert gate.NO_MODEL not in by_default and any(says in why for why in by_default)
        assert set(told) - {gate.NO_MODEL} == {why for why in by_default if "own model" not in why}
        assert gate.status(conn, c) == before and not before["open"]   # shut, with no model and with either words
        assert {ch["key"] for ch in before["checks"] if not ch["ok"]} >= {"extra_check", "reader"}
    with pytest.raises(server.Refused, match=gate.NO_MODEL):
        server._gate(conn, c)
    assert gate.NO_MODEL in server._withheld(conn, c)
    assert gate.NO_MODEL in check_jobs.next_tasks(SimpleNamespace(conn=conn, c=c))["notes"][0]


def test_an_extra_check_that_is_off_still_says_so():
    st = {"checks": [{"key": "extra_check", "ok": False, "state": "off"}, {"key": "reader", "ok": True, "state": "lan"}]}
    assert gate.reasons(st) == gate.reasons(st, model=False) == ["the extra check is off"]


@pytest.mark.no_model
def test_the_worker_asks_no_model_until_there_is_one(conn, fake_llm):  # noqa: F811
    """#587: each minute it tried a job again, and the gateway's log filled with what that raised there."""
    kinds = ("session_summary", "topics", "embed_sessions")
    for kind in kinds:
        jobs.enqueue(conn, kind, {"chat_id": 0, "session_id": 0, "person_id": 0})
    conn.commit()
    assert set(worker._leave(conn, cfg.Config.load(conn), False)) >= jobs.MODEL_TYPES
    assert worker.loop("gpu", threading.Event(), once=True) == 0 and fake_llm == []
    assert conn.execute("SELECT count(*) FROM jobs WHERE status = 'pending' AND attempts = 0").fetchone()[0] == len(kinds)
    conn.commit()
    _as_the_worker_finds_it(conn, "lan")   # one is there now, seen on the network
    health.mark_ok(conn, "local-reader")
    conn.commit()
    assert "embed_sessions" not in worker._leave(conn, cfg.Config.load(conn), False)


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
    assert not models.has_reader(conn, cfg.Config.load(conn))
    SEEN[what](conn)
    assert models.has_reader(conn, cfg.Config.load(conn))
    if what in ("an answer", "an address on your network", "a request"):   # what the others leave comes with one of these
        _as_the_worker_finds_it(conn)   # it is gone again
        assert models.has_reader(conn, cfg.Config.load(conn))


def _a_tracked_chat(conn, body):
    """A conversation of two messages with someone you track, photos where body is None, and the job that summarises it."""
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage, finish_import, start_import, write_chats
    c, iid, at = cfg.Config.load(conn), start_import(conn, "telegram", "api", None, None), datetime.now(timezone.utc) - timedelta(days=2)
    stats = write_chats(conn, "telegram", "api", [ParsedChat(
        platform_chat_id="555", kind="direct", title="Ana", member_count=2, member_count_source="api",
        counterpart_platform_id="user555", counterpart_name="Ana", messages=[ParsedMessage(
            platform_message_id=str(i), sent_at=at + timedelta(minutes=i), sender_platform_id="user1" if i % 2 else "user555",
            sender_name="x", body=body, media_type=None if body else "photo") for i in (1, 2)])], "user1", iid, c)
    finish_import(conn, iid, stats, "done", None)
    chat, person = conn.execute("SELECT id, counterpart_person_id FROM chats").fetchone()
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (person,))
    build_sessions(conn, chat, 6)
    conn.execute("DELETE FROM jobs")
    jobs.enqueue(conn, "session_summary", {"chat_id": chat})
    conn.commit()


@pytest.mark.no_model
@pytest.mark.parametrize("body, asked", [(None, False), ("We can meet at the station", True)])
def test_a_job_that_asked_no_model_doesnt_say_that_one_answered(conn, fake_llm, monkeypatch, body, asked):  # noqa: F811
    monkeypatch.setenv("TEALEAVES__ANALYSIS__SUMMARY_MIN_MESSAGES", "1")
    _a_tracked_chat(conn, body)
    monkeypatch.setattr(worker, "_leave", lambda *_a: ())   # or the job waits until there is a model (#587)
    worker.loop("gpu", threading.Event(), once=True)
    assert conn.execute("SELECT status FROM jobs WHERE type = 'session_summary'").fetchone()[0] == "done"
    assert any(llm.calls for llm in fake_llm) is asked
    assert (health.state(conn)["last_ok"] is not None) is asked
    assert models.has_reader(conn, cfg.Config.load(conn)) is asked
    if not asked:
        assert CALM in _flat(_client().get("/status").text)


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
    assert page.count("Needs a large language model") == 2 and "The worker is writing conversation summaries" not in page
    assert "Not summarised yet" not in _flat(_client().get("/").text)
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    page = _flat(_client().get("/status").text)
    assert "Needs a large language model" not in page and "The worker is writing conversation summaries" in page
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


def test_a_guess_stays_one_when_its_import_is_killed(conn, tmp_path, monkeypatch):
    real = telegram_desktop.write_chats

    def killed(*a, **k):
        real(*a, **k)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(telegram_desktop, "write_chats", killed)
        with pytest.raises(SystemExit):
            _load(conn, tmp_path, _chat(KAI, [KAI, ME]))
    conn.rollback()
    iid, status = conn.execute("SELECT id, status FROM imports").fetchone()
    assert status == "running" and conn.execute("SELECT count(*) FROM messages").fetchone()[0]
    assert not _who(conn)
    recover_interrupted(conn)
    conn.commit()
    assert "It ended before it could count its chats" in _flat(_client().get(f"/import/history/{iid}").text)
    _load(conn, tmp_path, _chat(KAI, [KAI, ME]))   # the same file again: you are known by then, by the same guess
    assert not _who(conn)


@pytest.mark.parametrize("line, value, done", [
    ("TEALEAVES__ME__DISPLAY_NAME", "Sam", True), ("TEALEAVES__ME__DISPLAY_NAME", "Me", False),
    ("TEALEAVES__ME__NAMES", "[Sam]", True), ("TEALEAVES__ME__TELEGRAM_USER_ID", "11", True)])
def test_what_was_set_says_who_you_are(conn, monkeypatch, line, value, done):
    monkeypatch.setenv(line, value)
    assert _who(conn) is done


def test_the_connected_account_says_who_you_are(conn, monkeypatch):
    monkeypatch.setattr(tg, "state", lambda store: "logged_in")
    assert _who(conn)
