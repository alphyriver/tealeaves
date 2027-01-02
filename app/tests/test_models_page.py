"""The Models section of Settings (#391): which model does what, whether it works, and the line that changes it.

The worker's record of the gateway is written by hand or through models.record; no gateway, model server or names
service is called. Needs DATABASE_URL (see conftest.py) but for the compose check.
"""
import os
import re
import time
from html import unescape
from pathlib import Path

import httpx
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


def _record(conn, c, routes) -> None:
    """The worker's minute, with a gateway that answers with these routes, or not at all."""
    from tealeaves import models, runs
    with pytest.MonkeyPatch.context() as m:
        m.setattr(runs, "litellm_routes", lambda c: routes)
        models.record(conn, c)


def _known(conn, monkeypatch, served=("reader:14b", "second:14b", "embedder:latest"), kind="ollama", routes=ROUTES):
    """The worker's record, as it makes it from what the gateway and the model server say."""
    from tealeaves import runs
    from tealeaves.privacy import gate
    monkeypatch.setattr(runs, "read_model_server",
                        lambda c: None if served is None else {"kind": kind, "models": dict.fromkeys(served, "d")})
    monkeypatch.setattr(gate, "_host_place", lambda host: "lan")
    _record(conn, _cfg(), routes)


def _roles(conn, **over):
    from tealeaves import models
    return {r.id: r for r in models.roles(conn, _cfg(**over))}


def _used(conn, model, job_type, ago="1 hour", route="local"):
    conn.execute("""INSERT INTO llm_usage (route, model, job_type, valid, at)
                    VALUES (%s, %s, %s, true, now() - %s::interval)""", (route, model, job_type, ago))


def _sent(conn, kind):
    """Its jobs were sent to the outside model."""
    conn.execute("""INSERT INTO outbound_log (destination, purpose, job_id, payload_hash, replacements, preview_shown)
                    SELECT 'outside', type, id, 'h', 0, false FROM jobs WHERE type = %s""", (kind,))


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
    assert "Then run: docker compose up -d Everything written" in words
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
    from tealeaves import config as cfg, health, model_download, models
    from tealeaves.api.app import app
    assert {r.state for i, r in _roles(conn).items() if i in ("reader", "embeddings", "comparison")} == {"unknown"}
    _known(conn, monkeypatch, served=("embedder:latest",))
    got = _roles(conn)
    assert got["reader"].state == "downloading" and got["reader"].note.endswith("The worker downloads it within a minute or two.")
    download = {"model": "other:7b", "next": ["reader:14b"], "done": 0, "total": 0, "failed": {},
                "for": {"reader:14b": ["reading"]}}
    cfg.set_state(conn, model_download.KEY, {**download, "at": time.time()})
    assert _roles(conn)["reader"].note == "The worker is downloading it. The Status page shows how far it is."
    health.mark_down(conn, "refused")   # as while it started: it has said since which models it has
    assert _roles(conn)["reader"].state == "downloading"
    health.mark_ok(conn)
    cfg.set_state(conn, model_download.KEY, {**download, "failed": {"reader:14b": "no space left"}, "at": time.time()})
    got = _roles(conn)
    assert (got["reader"].state, got["reader"].note) == (
        "failing", "It couldn't be downloaded: no space left. The worker tries again every minute.")
    assert models.needs_a_look(list(got.values())) == "The reading model needs a look."
    assert got["comparison"].state == "unset"    # nothing waits for it
    assert (got["outside"].state, got["outside"].note) == ("off", "Nothing is sent to an outside model.")
    assert (got["emotion"].state, got["formality"].state, got["names"].state) == ("unset", "unset", "unset")
    assert (got["reviewing"].state, got["sentiment"].state) == ("off", "ready")
    assert got["emotion"].note == "Optional. A model that works is under Set one up."
    conn.commit()
    page = TestClient(app).get("/settings/models").text
    assert "The reading model needs a look." in page
    # .env already names another model: the gateway still runs the one it was made with.
    _known(conn, monkeypatch)
    monkeypatch.setenv("LLM_EMBED", "ollama/new-embedder")
    got = _roles(conn)["embeddings"]
    assert got.state == "restart" and got.line == "LLM_EMBED=ollama/new-embedder" and got.model == "embedder"
    assert "LLM_EMBED says ollama/new-embedder, but the model gateway still runs ollama/embedder" in got.note
    _known(conn, monkeypatch, routes=[{**r, "model": "ollama/new-embedder"} if r["alias"] == "local-embed" else r
                                      for r in ROUTES], served=("reader:14b", "second:14b", "new-embedder:latest"))
    got = _roles(conn)["embeddings"]     # set in .env or by a deploy tool: the app can't tell which, and doesn't say
    assert (got.state, got.source) == ("ready", "LLM_EMBED sets it.")
    monkeypatch.delenv("LLM_EMBED")
    _known(conn, monkeypatch)
    health.mark_down(conn, "down")
    got = _roles(conn, analysis__outside__enabled=True, analysis__routes__topics="outside")
    assert "isn't answering" in got["reader"].note and got["embeddings"].state == "failing"
    assert (got["outside"].state, got["comparison"].state) == ("ready", "ready")   # not on that server, or not waited for
    monkeypatch.setattr(models, "_routes", lambda conn: ({}, "", False))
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
    _sent(conn, "open_loops")
    _job(conn, "embed_sessions", "failed", "no room", ago="1 second")
    got = _roles(conn, analysis__routes__open_loops="outside", analysis__outside__enabled=True)
    assert got["outside"].note == "the provider said no" and got["embeddings"].note == "no room"
    got = _roles(conn, analysis__outside__enabled=True, analysis__embeddings=False)
    assert got["outside"].note == "Sending is allowed, but no job is set to use it."
    assert got["embeddings"].state == "off" and "questions find no conversations" in got["embeddings"].note


@needs_db
def test_a_failed_job_counts_only_when_it_says_something_about_the_model(conn, one_env, monkeypatch):
    _known(conn, monkeypatch)
    _job(conn, "topics", "failed", "payload rejected by you")
    _job(conn, "person_labels", "failed", "PermissionError: you rejected this payload")
    _job(conn, "session_summary", "failed", "the worker stopped during this job; a newer copy is queued")
    _job(conn, "self_profile", "failed", "too slow")
    _job(conn, "self_profile", "done")          # done since, by the same key
    assert _roles(conn)["reader"].state == "ready"
    _job(conn, "ask", "failed", "the model gave no answer")   # questions are always its own work
    assert _roles(conn)["reader"].note == "the model gave no answer"


@needs_db
def test_a_failure_is_shown_beside_the_model_that_failed(conn, one_env, monkeypatch):
    """A question asks the search model first, and a job that went outside failed there, whatever its route is now."""
    _known(conn, monkeypatch)
    for error in ("embeddings 500: no room\nTraceback", "The embedding model x gives 768 numbers for each text",
                  "nothing was sent, because the model local-embed runs at an address outside your network"):
        conn.execute("DELETE FROM jobs")
        _job(conn, "ask", "failed", error)
        got = _roles(conn)
        assert got["reader"].state == "ready" and got["embeddings"].state == "failing", error
        assert got["embeddings"].note == error.split("\n")[0]
    conn.execute("DELETE FROM jobs")
    _job(conn, "topics", "failed", "LiteLLM 401: wrong key")
    outside = {"analysis__outside__enabled": True, "analysis__routes__topics": "outside"}
    assert _roles(conn, **outside)["outside"].state == "ready"   # it was your own model that failed
    _sent(conn, "topics")
    assert _roles(conn, **outside)["outside"].note == "LiteLLM 401: wrong key"
    got = _roles(conn)   # and back to your own model
    assert (got["reader"].state, got["outside"].state) == ("ready", "off")


@needs_db
def test_where_a_model_runs_is_said_as_the_privacy_checks_say_it(conn, one_env, monkeypatch):
    from tealeaves import config as cfg, models, runs
    from tealeaves.privacy import gate
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "openai", "models": {"reader:14b": "", "x": ""}})
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", "http://192.168.1.20:8080"))
    here = {"alias": "local-reader", "model": "openai/reader:14b", "api_base": "http://192.168.1.20:8080/v1"}
    away = {**here, "model": "openai/away", "api_base": "http://93.184.216.34/v1"}

    def kept(*routes):
        conn.execute("DELETE FROM settings")
        _record(conn, _cfg(), list(routes))
        got = models._routes(conn)[0]["local-reader"]
        return {k: got[k] for k in ("alias", "model", "place", "has")}
    at = ["lan"]
    monkeypatch.setattr(gate, "gateway_place", lambda c: at[0])
    assert kept(here) == {"alias": "local-reader", "model": "openai/reader:14b", "place": "lan", "has": True}
    for two in ((here, away), (away, here)):   # a name with two models: one of them is outside
        assert kept(*two) == {"alias": "local-reader", "model": "openai/away and openai/reader:14b", "place": "outside",
                              "has": None}
    assert kept(here, {**here, "model": "openai/missing"})["has"] is False
    broken = kept({**here, "api_base": "http://[fd00::1:8080/v1"})   # a bracket is missing: the worker goes on
    assert (broken["place"], broken["has"]) == ("unlisted", None)
    for gateway, place in (("outside", "outside"), ("unknown", "unknown")):
        at[0] = gateway
        assert kept(here)["place"] == place
    assert _roles(conn)["reader"].where == ""   # nobody here can say
    assert kept(away)["place"] == "outside"
    # What is wrong with the search model keeps its fix beside why nothing is sent.
    cfg.set_state(conn, gate.EMBED_KEY, {"place": "unlisted", "base_url": _cfg().get("llm.base_url"), "alias": "local-embed",
                                         "at": time.time()})
    got = _roles(conn)["embeddings"]
    assert got.state == "unset" and got.note.startswith("The model gateway has no model named local-embed. The model gateway doesn't")


@needs_db
def test_a_comparison_that_ran_is_the_second_models_last_use(conn, one_env, monkeypatch):
    from tealeaves import checks
    _known(conn, monkeypatch)
    assert _roles(conn)["comparison"].last is None
    pair = [{"subject": "s", "text_a": "a", "text_b": "b"}]
    checks.create_pairs(conn, "model", "t", "q", {"a": {"label": "local-reader"}, "b": {"label": "another"}}, pair)
    assert _roles(conn)["comparison"].last is None
    checks.create_pairs(conn, "model", "t", "q", {"a": {"label": "local-reader"}, "b": {"label": "local-reader-alt"}}, pair)
    assert _roles(conn)["comparison"].last is not None


@needs_db
def test_a_model_that_the_server_has_under_another_name_isnt_missing(conn, one_env, monkeypatch):
    from tealeaves import config as cfg, models, runs
    at = "http://192.168.1.20:8080"
    routes = [{**r, "api_base": f"{at}/v1"} for r in ROUTES[:3]]
    listed = {"kind": "openai", "models": {"/models/reader.gguf": {}}}
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", at))
    monkeypatch.setattr(runs, "read_model_server", lambda c: listed)

    def has(**over):
        conn.execute("DELETE FROM settings")
        _record(conn, _cfg(**over), routes)
        return [r["has"] for r in cfg.get_state(conn, models.KEY)["routes"]]
    assert has() == [None, None, None]     # one model, which answers to any name
    listed["models"] = {"mine": {}, "embedder": {}}
    assert has() == [False, False, True]
    assert has(llm__model_server__ids={"local-reader": "mine"}) == [True, False, True]
    has()
    assert _roles(conn)["reader"].note == "The model server doesn't have this model. Check the name, or add the model there."
    _used(conn, "local-reader", "session_summary")   # it answers to a name that it doesn't list
    assert _roles(conn)["reader"].state == "ready"


@needs_db
def test_a_model_on_the_bundled_ollama_is_looked_for_there_when_the_reader_is_elsewhere(conn, one_env, monkeypatch):
    """#397: each model can have an address of its own."""
    from tealeaves import runs
    routes = [{**ROUTES[0], "model": "openai/reader", "api_base": "http://192.168.1.20:8080"}, *ROUTES[1:]]
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", "http://192.168.1.20:8080"))
    monkeypatch.setattr(runs, "bundled_models", lambda: {"second:14b": "d"})
    _known(conn, monkeypatch, served=("reader",), kind="openai", routes=routes)
    got = _roles(conn)
    assert [got[i].state for i in ("reader", "embeddings", "comparison")] == ["ready", "downloading", "ready"]

    def off():
        raise httpx.ConnectError("off")
    monkeypatch.setattr(runs, "bundled_models", off)
    _record(conn, _cfg(), routes)
    got = _roles(conn)
    assert got["reader"].state == "ready"
    assert (got["embeddings"].state, got["embeddings"].note) == (
        "failing", "The model server isn't answering. Its jobs wait, and carry on once it does.")


@needs_db
def test_an_ollama_of_your_own_is_named_and_a_kind_that_isnt_one_stops_nothing(conn, one_env, monkeypatch):
    from tealeaves import config as cfg, models, runs
    monkeypatch.setattr(runs, "model_server", lambda c: ("ollama", "http://192.168.1.20:11434"))
    routes = [{**r, "api_base": "http://192.168.1.20:11434"} for r in ROUTES[:3]]
    _known(conn, monkeypatch, served=(), routes=routes)
    assert _roles(conn)["reader"].note.endswith("Download it there with ollama pull reader:14b")
    monkeypatch.undo()
    conn.execute("DELETE FROM settings")
    _record(conn, _cfg(llm__model_server__kind="llamacpp"), routes)
    assert [r["has"] for r in cfg.get_state(conn, models.KEY)["routes"]] == [None, None, None]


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
    assert got["outside"].effect.endswith("goes in .env, as OUTSIDE_MODEL_API_KEY.")
    assert got["outside"].commands == ["docker compose up -d"]
    # An older install: its own files, but the environment still wins where it sets a key.
    path = tmp_path / "older.yaml"
    path.write_text("analysis: {classifier: {emotion_model: org/feelings}}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(path))
    got = {r.id: r for r in models.roles(conn, cfg.Config.load())}
    assert got["sentiment"].file == ".env"
    assert (got["emotion"].file, got["emotion"].line, got["emotion"].source) == (
        ".env", "TEALEAVES__ANALYSIS__CLASSIFIER__EMOTION_MODEL=org/feelings",
        "analysis.classifier.emotion_model in config.yaml sets it, and a line in .env wins over that.")
    assert got["emotion"].commands == ["docker compose up -d", models.SCORE_AGAIN]
    assert got["names"].commands[-1] == "docker compose --profile names up -d"
    assert got["formality"].source == "It is the default."
    assert got["outside"].effect.endswith("goes in app/secrets/outside_model_api_key.")
    assert got["reader"].file == "./litellm/config.yaml" and got["reader"].commands == ["docker compose restart litellm"]
    monkeypatch.setenv("LITELLM_CONFIG", "./litellm/mine.yaml")
    assert _roles(conn)["reader"].file == "./litellm/mine.yaml"


@needs_db
def test_the_word_list_and_the_names_service(conn, monkeypatch, one_env):
    from tealeaves.privacy import names
    got = _roles(conn, analysis__classifier__backend="lexicon")
    assert got["sentiment"].model == "A short word list" and got["sentiment"].state == "ready"
    assert "analysis.classifier.backend is lexicon" in got["sentiment"].note and got["emotion"].state == "off"
    monkeypatch.setenv("TEALEAVES_GPU", "")   # GPU empty in .env: the backend alone would score on the processor
    from tealeaves import config as cfg, models
    here = {r.id: r for r in models.roles(conn, cfg.Config.load())}["sentiment"]
    assert here.more[1] == "GPU=nvidia" and "NVIDIA graphics card" in here.more[0] and "because GPU is empty in .env" in here.note
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND", "lexicon")
    here = {r.id: r for r in models.roles(conn, cfg.Config.load())}["sentiment"]
    assert here.more[1] == "TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=transformers\nGPU=nvidia"
    monkeypatch.delenv("TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND")
    monkeypatch.delenv("TEALEAVES_GPU")
    for id_ in ("sentiment", "emotion", "formality"):   # a model of its own needs the word list off as well
        assert got[id_].line.startswith("TEALEAVES__ANALYSIS__CLASSIFIER__") and got[id_].lead == "To use a model instead, put"
        assert got[id_].more[1] == "TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=transformers"
    assert _roles(conn)["sentiment"].more is None
    _job(conn, "classify", "done")
    got = _roles(conn, analysis__classifier__backend="lexicon")
    assert got["sentiment"].last is not None and got["emotion"].last is None
    on = {"anonymiser__name_model__enabled": True}
    said = {"ok": False}
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: said)
    assert _roles(conn, **on)["names"].state == "failing"
    said = {"ok": True, "kind": "trained"}
    got = _roles(conn, **on)["names"]
    assert (got.state, got.model, got.never) == ("ready", "Trained on your own chats", "Answering now")
    assert got.line == "TEALEAVES__ANONYMISER__NAME_MODEL__KIND=gliner2" and not got.choose and got.more is None
    load = "docker compose --profile train run --rm names-job"   # the service loads only what is there already
    up = "docker compose --profile names up -d"
    assert got.commands == [f"{load} anonymiser-eval --archive --name-model gliner2", up]
    assert _roles(conn)["names"].commands == [load, up]
    got = _roles(conn, **on, anonymiser__name_model__kind="gliner2")["names"]
    assert got.model == "gliner2-multi-v1" and got.commands == [up] and not got.choose and got.more is None
    assert got.line == "TEALEAVES__ANONYMISER__NAME_MODEL__KIND=trained"
    got = _roles(conn, **on, anonymiser__name_model__kind="gliner")["names"]
    assert got.commands == [f"{load} anonymiser-eval --archive --name-model gliner", up]
    assert got.model == "gliner_multi-v2.1" and got.choose
    assert got.line == "TEALEAVES__ANONYMISER__NAME_MODEL__GLINER_MODEL=urchade/gliner_multi-v2.1"
    assert got.more[1] == "TEALEAVES__ANONYMISER__NAME_MODEL__KIND=trained"


@needs_db
def test_the_steps_on_the_page_name_every_line(conn, monkeypatch, one_env):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.privacy import names
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": True})
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND", "lexicon")
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")

    def words():
        return " ".join(re.sub(r"<[^>]+>", " ", unescape(TestClient(app).get("/settings/models").text)).split())
    page = words()
    assert "To use a model instead, put this line in .env , with the model you want: TEALEAVES__ANALYSIS__CLASSIFIER__" in page
    assert "as the word list is used without it: TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=transformers Then run" in page
    assert "put this line in .env : TEALEAVES__ANONYMISER__NAME_MODEL__KIND=gliner2 Then run, one after the other:" in page
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__KIND", "gliner")
    page = words()
    assert "with the model you want: TEALEAVES__ANONYMISER__NAME_MODEL__GLINER_MODEL=urchade/" in page
    assert "only this line and the last command: TEALEAVES__ANONYMISER__NAME_MODEL__KIND=trained Then run" in page


@needs_db
def test_a_model_server_that_is_off_is_never_ready(conn, monkeypatch, one_env):
    """The worker finds out by itself, with no job queued, and one that is only slow or wants a key isn't off."""
    from tealeaves import config as cfg, models, runs
    says: list = [None]

    def ask(c):
        if isinstance(says[0], Exception):
            raise says[0]
        return says[0]

    def look(answer, *routes):
        says[0] = answer
        cfg.set_state(conn, models.KEY, {**(cfg.get_state(conn, models.KEY) or {}), "at": 0})   # it is time to ask again
        _record(conn, _cfg(), list(routes or ROUTES))
        return [r["has"] for r in cfg.get_state(conn, models.KEY)["routes"]]

    def status(code):
        return httpx.HTTPStatusError("no", request=httpx.Request("GET", "http://x"), response=httpx.Response(code))
    monkeypatch.setattr(runs, "read_model_server", ask)
    here = {"kind": "ollama", "models": {"reader:14b": "", "embedder:latest": ""}}
    assert look(here) == [True, False, True, None]
    assert look(httpx.ReadTimeout("slow")) == [True, False, True, None]   # what it said last still holds
    for off in (httpx.ConnectError("refused"), httpx.ConnectTimeout("no route"), httpx.ReadError("cut"), status(503),
                httpx.RemoteProtocolError("hung up")):
        assert look(off) == ["down", "down", "down", None], off
    got = _roles(conn)
    for id_ in ("reader", "embeddings"):
        assert (got[id_].state, got[id_].note) == ("failing", models.SERVER_DOWN)
    assert got["comparison"].state == "unknown" and "isn't answering" in got["comparison"].note
    assert look(httpx.ReadTimeout("slow")) == [None, None, None, None]   # it is up again, and busy
    for unsaid in (status(401), status(501), ValueError("not JSON"), None):
        assert look(unsaid) == [None, None, None, None], unsaid
    assert look(httpx.ConnectError("refused"), ROUTES[0], {**ROUTES[0], "api_base": "http://192.168.1.9:1"}) == ["down", None]
    assert _roles(conn)["reader"].note == models.SERVER_DOWN   # one of two places that the name goes to is off
    asked = []
    monkeypatch.setattr(runs, "read_model_server", lambda c: asked.append(1) or here)
    _record(conn, _cfg(), ROUTES[:1])
    _record(conn, _cfg(), ROUTES[:1])
    assert asked == [1] and _roles(conn)["reader"].state == "ready"   # and it is asked at once when it was off


def test_what_needs_a_look_is_a_sentence():
    from tealeaves.models import Role, needs_a_look

    def said(*wrong):
        return needs_a_look([Role("x", t, "", state="failing" if t in wrong else "ready")
                             for t in ("Reading model", "Search model", "Name model")])
    assert said() == ""
    assert said("Search model") == "The search model needs a look."
    assert said("Reading model", "Search model") == "The reading model and the search model need a look."
    assert said("Reading model", "Search model", "Name model") == (
        "The reading model, the search model and the name model need a look.")


@needs_db
def test_the_worker_keeps_what_the_gateway_said_and_writes_it_only_when_it_changes(conn, monkeypatch, one_env):
    from tealeaves import config as cfg, models, runs
    asked = []
    monkeypatch.setattr(runs, "read_model_server", lambda c: asked.append(1) or {"kind": "ollama", "models": {}})
    _record(conn, _cfg(), None)
    assert cfg.get_state(conn, models.KEY) is None
    _record(conn, _cfg(), ROUTES)
    first = cfg.get_state(conn, models.KEY)
    assert [r["has"] for r in first["routes"]] == [False, False, False, None]   # the outside one isn't this server's
    assert "api_base" not in str(first)
    _record(conn, _cfg(), ROUTES)
    assert len(asked) == 2 and cfg.get_state(conn, models.KEY) == first   # a missing model is looked for again
    monkeypatch.setattr(runs, "read_model_server", lambda c: asked.append(1) or {
        "kind": "ollama", "models": {"reader:14b": "", "second:14b": "", "embedder:latest": ""}})
    _record(conn, _cfg(), ROUTES)
    first = cfg.get_state(conn, models.KEY)
    assert [r["has"] for r in first["routes"]] == [True, True, True, None]
    _record(conn, _cfg(), ROUTES)
    assert len(asked) == 3 and cfg.get_state(conn, models.KEY) == first
    cfg.set_state(conn, models.KEY, {**first, "at": time.time() - 400})   # asked again, but nothing to write
    _record(conn, _cfg(), ROUTES)
    assert len(asked) == 4 and cfg.get_state(conn, models.KEY)["at"] < time.time() - 300
    cfg.set_state(conn, models.KEY, {**first, "at": time.time() - 7200})
    got = _roles(conn)["reader"]
    assert got.state == "unknown" and "may be out of date" in got.note and got.model == "reader:14b"
    _record(conn, _cfg(), ROUTES[1:])
    got = _roles(conn)
    assert got["reader"].state == "unset" and "no model named local-reader" in got["reader"].note
    assert _roles(conn, analysis__models__local="my-reader")["reader"].line == "model: provider/model"
    _known(conn, monkeypatch, served=(), kind="openai")
    monkeypatch.setattr(runs, "model_server", lambda c: ("openai", "http://ollama:11434/v1"))
    _record(conn, _cfg(), ROUTES)
    assert _roles(conn)["reader"].note.startswith("The model server doesn't have this model yet.")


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
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "300")
    monkeypatch.setenv("LLM_READER", "ollama_chat/unused")   # its gateway reads a file of its own
    got = models.timeouts(_cfg(llm__timeout_seconds=900))
    assert (got["line"], got["gateway"], got["applies"], got["over"]) == ("request_timeout: 900", None, None, False)
    assert "unused" not in models.reader_words(conn, _cfg())
    page = " ".join(re.sub(r"<[^>]+>", " ", unescape(TestClient(app).get("/settings/models").text)).split())
    assert "600 seconds in the app" in page and "in ./litellm/config.yaml , which can't be read from here." in page
    assert "model gateway 600" not in page and "stops a long answer first" not in page
    monkeypatch.delenv("LLM_READER")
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


@needs_db
def test_where_a_model_runs_goes_by_the_rules_of_the_privacy_checks(conn, one_env, monkeypatch):
    """#467: a stored credential or a fallback can send text elsewhere, and one of Ollama's cloud models always does."""
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    _known(conn, monkeypatch, served=("reader:14b", "reader:cloud", "reader:120b-cloud"))
    here = ROUTES[0]
    for route, place in ((here, "lan"), ({**here, "credential": True}, "unlisted"), ({**here, "also": True}, "unlisted"),
                         ({**here, "model": "ollama_chat/reader:120b-cloud"}, "outside"),
                         ({**here, "provider": "openai", "api_base": None}, "outside")):
        conn.execute("DELETE FROM settings")
        _record(conn, _cfg(), [route])
        got = _roles(conn)["reader"]
        assert got.where == {"lan": "Your own server, through the model gateway",
                             "outside": "Outside your network, through the model gateway",
                             "unlisted": "The model gateway doesn't show where"}[place]
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    reads = " It reads stand-ins only, the extra check doesn't run and the reviewing model's label tasks wait."
    for routes, why in (([{**here, "credential": True}], "The model gateway doesn't show where it runs, so it counts as outside your network."),
                        ([{**here, "model": "ollama_chat/reader:cloud"}], "It is at an address outside your network."),
                        (ROUTES[1:], "The model gateway has no model named local-reader. It counts as outside your network "
                                     "until the model gateway says where it runs.")):
        conn.execute("DELETE FROM settings")
        _record(conn, _cfg(), routes)
        assert _roles(conn)["reader"].note == why + reads
    gate.note_unchecked(conn)
    assert _roles(conn)["reader"].note.endswith(" Its jobs wait until the name model can read their text first.")
    assert cfg.get_state(conn, gate.UNCHECKED_KEY)


@needs_db
def test_the_models_page_says_why_it_reads_stand_ins(conn, one_env, monkeypatch):
    """While the app can't tell where your own model runs (#464), with what to check."""
    from tealeaves.privacy import gate
    _known(conn, monkeypatch, served=("reader:14b",))
    monkeypatch.setattr(gate, "reader_place", lambda c: "unknown")
    then = " It reads stand-ins only, the extra check doesn't run and the reviewing model's label tasks wait."

    def note():
        return _roles(conn)["reader"].note
    assert _roles(conn)["reader"].where == ""  # it would say "your own server", from the gateway's last list
    assert note() == ("The app can't tell where it runs. The model gateway has to answer and list it with an address on your "
                      "network." + then)
    conn.execute("DELETE FROM settings")
    with monkeypatch.context() as m:
        m.setattr(gate, "_host_place", lambda host: "unknown" if host == "reader.internal" else "lan")
        _record(conn, _cfg(), [{**ROUTES[0], "api_base": "http://reader.internal:8080/v1"}])
    assert "Its address can't be looked up from here: check LLM_API_BASE in .env." + then in note()
    monkeypatch.setattr(gate, "gateway_place", lambda c: "unknown")
    assert "The model gateway's address can't be looked up from here: check that the gateway runs, and TEALEAVES__LLM__BASE_URL in " \
           ".env." + then in note()
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    assert "can't tell" not in note()


@needs_db
def test_a_names_service_outside_your_network_is_never_asked(conn, one_env, monkeypatch):
    from tealeaves.privacy import gate, names
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: pytest.fail("nothing is sent there"))
    monkeypatch.setattr(gate, "address_place", lambda url: "outside")
    got = _roles(conn, anonymiser__name_model__enabled=True)["names"]
    assert (got.state, got.where, got.never) == ("failing", "At an address outside your network", "")
    assert got.note == "No text is sent to it there, so nothing with free text is sent out. Run it on your own network."
