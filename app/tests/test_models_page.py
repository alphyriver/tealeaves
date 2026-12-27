"""The Models section of Settings (#391): which model does what, whether it works, and the line that changes it.

The worker's record of the gateway is written by hand or through models.record; no gateway, model server or names
service is called. Needs DATABASE_URL (see conftest.py) but for the compose check.
"""
import os
import re
import time
from html import unescape
from pathlib import Path

import pytest
import yaml

from test_cov_llm_jobs import _cfg

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
ROOT = Path(__file__).parents[2]
ROUTES = [{"alias": "local-reader", "model": "ollama_chat/reader:14b", "api_base": "http://ollama:11434"},
          {"alias": "local-reader-alt", "model": "ollama_chat/second:14b", "api_base": "http://ollama:11434"},
          {"alias": "local-embed", "model": "ollama/embedder", "api_base": "http://ollama:11434"},
          {"alias": "outside-reader", "model": "openai/outside-model"}]


@pytest.fixture
def one_env(monkeypatch):
    """An install from docker/docker-compose.yml: no config.yaml, every line in .env."""
    from tealeaves.privacy import gate
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    for name in ("LLM_READER", "LLM_READER_ALT", "LLM_EMBED", "LLM_OUTSIDE", "LLM_REQUEST_TIMEOUT", "LITELLM_CONFIG"):
        monkeypatch.delenv(name, raising=False)


def _known(conn, monkeypatch, served=("reader:14b", "second:14b", "embedder:latest"), kind="ollama"):
    """The worker's record, as it makes it from what the gateway and the model server say."""
    from tealeaves import models, runs
    from tealeaves.privacy import gate
    monkeypatch.setattr(runs, "model_server_models",
                        lambda c: None if served is None else {"kind": kind, "models": dict.fromkeys(served, "d")})
    monkeypatch.setattr(gate, "_host_place", lambda host: "lan")
    models.record(conn, _cfg(), ROUTES)


def _roles(conn, **over):
    from tealeaves import models
    return {r.id: r for r in models.roles(conn, _cfg(**over))}


def _used(conn, model, job_type, ago="1 hour", route="local"):
    conn.execute("""INSERT INTO llm_usage (route, model, job_type, valid, at)
                    VALUES (%s, %s, %s, true, now() - %s::interval)""", (route, model, job_type, ago))


def _job(conn, kind, status, error=None, ago="1 minute"):
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, last_error, finished_at)
                    VALUES ('gpu', %s, %s, %s, %s, now() - %s::interval)""", (kind, kind, status, error, ago))


@needs_db
def test_the_page_says_which_model_writes_summaries_and_where_to_change_it(conn, one_env, monkeypatch):
    """The issue's own question, with no name of the gateway's to know first."""
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    _known(conn, monkeypatch)
    _used(conn, "local-reader", "session_summary")
    conn.commit()
    page = TestClient(app).get("/settings/models")
    assert page.status_code == 200
    row = page.text.split('id="reader"')[1].split('<div class="set role"')[0]
    words = " ".join(unescape(re.sub(r"<[^>]+>", " ", row)).split())
    assert words.startswith("> Reading model Writes summaries, topics and follow-ups")
    assert "LLM_READER isn't set. To change it, put this line in .env , with the model you want: LLM_READER=ollama_chat/reader:14b" in words
    assert "Then run: docker compose up -d --force-recreate litellm" in words
    assert "Ready reader:14b Your own server, through the model gateway Last used" in words
    assert "local-reader" not in words
    assert "config.yaml" not in page.text.split('id="reader"')[1]
    assert re.findall(r"<h3>([^<]+)</h3>", page.text) == [
        "Reading model", "Search model", "Second reading model", "Outside model", "Mood model", "Emotion model",
        "Formality model", "Name model", "Reviewing model", "Time for one answer"]
    assert 'data-key="models-wrong"' not in page.text and "reader:14b writes summaries" in page.text
    assert "not by LLM_OUTSIDE" in page.text and "savebar" not in page.text


@needs_db
def test_what_isnt_ready_is_said_with_what_fixes_it(conn, one_env, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves import health
    from tealeaves.api.app import app
    assert {r.state for i, r in _roles(conn).items() if i in ("reader", "embeddings", "comparison")} == {"unknown"}
    _known(conn, monkeypatch, served=("embedder:latest",))
    got = _roles(conn)
    assert got["reader"].state == "failing"
    assert got["reader"].note.endswith("docker compose exec ollama ollama pull reader:14b")
    assert got["comparison"].state == "unset"    # nothing waits for it
    assert (got["outside"].state, got["outside"].note) == ("off", "Nothing is sent to an outside model.")
    assert (got["emotion"].state, got["formality"].state, got["names"].state) == ("unset", "unset", "unset")
    assert (got["reviewing"].state, got["sentiment"].state) == ("off", "ready")
    conn.commit()
    page = TestClient(app).get("/settings/models").text
    assert "Reading model needs a look." in page
    # .env already names another model: the gateway still runs the one it was made with.
    _known(conn, monkeypatch)
    monkeypatch.setenv("LLM_EMBED", "ollama/new-embedder")
    got = _roles(conn)["embeddings"]
    assert got.state == "restart" and got.line == "LLM_EMBED=ollama/new-embedder" and got.model == "embedder"
    assert ".env says ollama/new-embedder, but the model gateway still runs ollama/embedder" in got.note
    monkeypatch.delenv("LLM_EMBED")
    health.mark_down(conn, "down")
    assert "isn't answering" in _roles(conn)["reader"].note


@needs_db
def test_a_job_that_failed_since_the_last_answer_counts_and_an_older_one_doesnt(conn, one_env, monkeypatch):
    _known(conn, monkeypatch)
    _used(conn, "local-reader", "session_summary", ago="1 day")
    _used(conn, "local-embed", "embed", ago="1 minute")
    _job(conn, "topics", "failed", "the model took too long\nTraceback")
    _job(conn, "embed_sessions", "failed", "old trouble", ago="1 hour")
    _job(conn, "classify", "done", ago="1 hour")
    _job(conn, "classify", "failed", None)
    got = _roles(conn, analysis__routes__open_loops="outside", analysis__outside__enabled=True,
                 analysis__routes__check_labels="mcp")
    assert (got["reader"].state, got["reader"].note) == ("failing", "the model took too long")
    assert got["embeddings"].state == "ready" and got["embeddings"].last is not None
    assert (got["sentiment"].state, got["sentiment"].note) == ("failing", "The last job failed.")
    assert got["outside"].state == "ready" and got["outside"].last is None and got["reviewing"].state == "ready"
    _job(conn, "open_loops", "failed", "the provider said no")
    _job(conn, "embed_sessions", "failed", "no room", ago="1 second")
    got = _roles(conn, analysis__routes__open_loops="outside", analysis__outside__enabled=True)
    assert got["outside"].note == "the provider said no" and got["embeddings"].note == "no room"
    got = _roles(conn, analysis__outside__enabled=True, analysis__embeddings=False)
    assert got["outside"].note == "Sending is allowed, but no job is set to use it."
    assert got["embeddings"].state == "off" and "questions find no conversations" in got["embeddings"].note


@needs_db
def test_a_line_in_the_environment_is_named_and_config_yaml_only_where_there_is_one(conn, monkeypatch, one_env, tmp_path):
    from tealeaves import config as cfg
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__SENTIMENT_MODEL", "org/mood")
    c = cfg.Config.load()
    from tealeaves import models
    got = {r.id: r for r in models.roles(conn, c)}
    assert got["sentiment"].model == "mood" and got["sentiment"].file == ".env"
    assert got["sentiment"].line == "TEALEAVES__ANALYSIS__CLASSIFIER__SENTIMENT_MODEL=org/mood"
    assert got["sentiment"].commands == ["docker compose up -d", models.SCORE_AGAIN]
    assert got["emotion"].line.startswith("TEALEAVES__ANALYSIS__CLASSIFIER__EMOTION_MODEL=tabularisai/")
    assert got["names"].line == "TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED=true"
    # An older install: its own files, but the environment still wins where it sets a key.
    path = tmp_path / "older.yaml"
    path.write_text("analysis: {classifier: {emotion_model: org/feelings}}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(path))
    got = {r.id: r for r in models.roles(conn, cfg.Config.load())}
    assert got["sentiment"].file == ".env"
    assert (got["emotion"].file, got["emotion"].line, got["emotion"].source) == (
        "config.yaml", "analysis.classifier.emotion_model: org/feelings",
        "analysis.classifier.emotion_model in config.yaml sets it.")
    assert got["formality"].source == "It is the default."
    assert got["reader"].file == "./litellm/config.yaml" and got["reader"].commands == ["docker compose restart litellm"]
    monkeypatch.setenv("LITELLM_CONFIG", "./litellm/mine.yaml")
    assert _roles(conn)["reader"].file == "./litellm/mine.yaml"


@needs_db
def test_the_word_list_and_the_names_service(conn, monkeypatch, one_env):
    from tealeaves.privacy import names
    got = _roles(conn, analysis__classifier__backend="lexicon")
    assert got["sentiment"].model == "A short word list" and got["sentiment"].state == "ready"
    assert "analysis.classifier.backend is lexicon" in got["sentiment"].note and got["emotion"].state == "off"
    on = {"anonymiser__name_model__enabled": True}
    said = {"ok": False}
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: said)
    assert _roles(conn, **on)["names"].state == "failing"
    said = {"ok": True, "kind": "trained"}
    got = _roles(conn, **on)["names"]
    assert (got.state, got.model, got.never) == ("ready", "Trained on your own chats", "Answering now")
    got = _roles(conn, **on, anonymiser__name_model__kind="gliner")["names"]
    assert got.model == "gliner_multi-v2.1" and got.line == "TEALEAVES__ANONYMISER__NAME_MODEL__KIND=gliner"


@needs_db
def test_the_worker_keeps_what_the_gateway_said_and_writes_it_only_when_it_changes(conn, monkeypatch, one_env):
    from tealeaves import config as cfg, models, runs
    asked = []
    monkeypatch.setattr(runs, "model_server_models", lambda c: asked.append(1) or {"kind": "ollama", "models": {}})
    models.record(conn, _cfg(), None)
    assert cfg.get_state(conn, models.KEY) is None
    models.record(conn, _cfg(), ROUTES)
    first = cfg.get_state(conn, models.KEY)
    assert [r["has"] for r in first["routes"]] == [False, False, False, None]   # the outside one isn't this server's
    assert "api_base" not in str(first)
    models.record(conn, _cfg(), ROUTES)
    assert len(asked) == 2 and cfg.get_state(conn, models.KEY) == first   # a missing model is looked for again
    monkeypatch.setattr(runs, "model_server_models", lambda c: asked.append(1) or {
        "kind": "ollama", "models": {"reader:14b": "", "second:14b": "", "embedder:latest": ""}})
    models.record(conn, _cfg(), ROUTES)
    first = cfg.get_state(conn, models.KEY)
    assert [r["has"] for r in first["routes"]] == [True, True, True, None]
    models.record(conn, _cfg(), ROUTES)
    assert len(asked) == 3 and cfg.get_state(conn, models.KEY) == first
    cfg.set_state(conn, models.KEY, {**first, "at": time.time() - 400})   # asked again, but nothing to write
    models.record(conn, _cfg(), ROUTES)
    assert len(asked) == 4 and cfg.get_state(conn, models.KEY)["at"] < time.time() - 300
    cfg.set_state(conn, models.KEY, {**first, "at": time.time() - 7200})
    got = _roles(conn)["reader"]
    assert got.state == "unknown" and "may be out of date" in got.note and got.model == "reader:14b"
    models.record(conn, _cfg(), ROUTES[1:])
    got = _roles(conn)
    assert got["reader"].state == "unset" and "no model named local-reader" in got["reader"].note
    assert _roles(conn, analysis__models__local="my-reader")["reader"].line == "model: provider/model"
    _known(conn, monkeypatch, served=(), kind="openai")
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", "http://ollama:11434/v1"))
    models.record(conn, _cfg(), ROUTES)
    assert _roles(conn)["reader"].note.startswith("The model server doesn't have this model.")


@needs_db
def test_the_lower_time_limit_is_shown_and_a_higher_one_in_the_app_is_warned_about(conn, monkeypatch, one_env):
    from fastapi.testclient import TestClient
    from tealeaves import models
    from tealeaves.api.app import app
    assert models.timeouts(_cfg())["applies"] == 600 and not models.timeouts(_cfg())["over"]
    got = models.timeouts(_cfg(llm__timeout_seconds=900))
    assert (got["applies"], got["over"], got["line"]) == (600, True, "LLM_REQUEST_TIMEOUT=900")
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "1200")
    assert models.timeouts(_cfg(llm__timeout_seconds=900))["applies"] == 900
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "long")
    assert models.timeouts(_cfg())["gateway"] == 600
    monkeypatch.setenv("TEALEAVES_CONFIG", "/nowhere/config.yaml")
    assert models.timeouts(_cfg())["line"] == "request_timeout: 600"
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "300")
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
    page = " ".join(re.sub(r"<[^>]+>", " ", TestClient(app).get("/settings/models").text).split())
    assert "300 seconds The app waits 600 seconds, the model gateway 300 ." in page.replace("300.", "300 .")
    assert "so the gateway stops a long answer first" in page


def test_the_lines_and_defaults_are_the_compose_files_own():
    from tealeaves import models
    text = (ROOT / "docker" / "docker-compose.yml").read_text()
    content = yaml.safe_load(text)["configs"]["litellm"]["content"]
    found = dict(re.findall(r"model_name: (\S+)\n\s+litellm_params:\n\s+model: \$\{([^}]+)\}", content))
    assert found == {alias: f"{line}:-{model}" for alias, (line, model) in models.LINES.items()}
    assert f"request_timeout: ${{{models.TIMEOUT_LINE}:-{models.GATEWAY_TIMEOUT}}}" in content
