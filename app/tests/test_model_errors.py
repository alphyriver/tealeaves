"""What is kept of a model call that failed (#568): its kind in the app's own words, never the text of the gateway or the
model server, which can quote a prompt. Every name and text here is invented."""
import json
import logging

import httpx
import pytest
from test_cov_llm_jobs import _cfg, _ctx, _seed, needs_db
from test_slow_answers import _run, server  # noqa: F401 - the gateway and the model server behind it

from tealeaves import jobs, model_errors, models
from tealeaves import llm as llm_mod

NAME = "Zorbina Quandle"  # in no chat: only what the gateway says has it
GOOD = {"summary": "They planned lunch.", "topics": ["lunch"], "mood": "positive"}
QUOTES = httpx.Response(400, json={"error": {"message": f"can't read 'dinner with {NAME}' http://ada:hunter2@host/v1"}})


def _says(content) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def _everything(conn) -> str:
    """Every row of every table, as text."""
    tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    return "\n".join(conn.execute(f"SELECT coalesce(string_agg(t::text, E'\\n'), '') FROM {t} t").fetchone()[0] for t in tables)


def _nowhere(conn, caplog) -> None:
    kept = _everything(conn) + caplog.text
    assert "Zorbina" not in kept and "Quandle" not in kept and "hunter2" not in kept


def _result(conn) -> dict:
    return conn.execute("SELECT result FROM analysis_runs ORDER BY id DESC LIMIT 1").fetchone()[0]


# ---------------------------------------------------------------- the words

@pytest.mark.parametrize("status, text, said", [
    (404, "model 'reader' not found", "the model's server doesn't have it"),
    (400, "The model `reader` does not exist", "the model's server doesn't have it"),
    (500, "litellm.APIConnectionError: connection refused", "the model's server isn't answering"),
    (502, "", "the model's server isn't answering"),
    (408, "", "the model didn't answer in time"),
    (500, "litellm.Timeout", "the model didn't answer in time"),
    (500, "litellm.APIConnectionError: model requires more system memory (9 GiB)", "the model's server ran out of memory"),
    (500, "CUDA out of memory", "the model's server ran out of memory"),
    (500, "Context size has been exceeded", "the model ran out of room for the request and its answer"),
    (401, "", "the model's server refused the key"),
    (403, "", "the model's server refused the key"),
    (429, "a chat that says out of memory", "the model's server refused the request because of a limit"),
    (400, "a chat that says out of memory", "the model's server refused the request, and its own log says why"),
    (500, "KeyError", "the model's server had an error, and its own log says why"),
])
def test_each_kind_of_error_has_its_own_words(status, text, said):
    assert model_errors.words(status, f"{text} {NAME}") == f"{said} (gateway said {status})"


def test_only_the_apps_own_errors_keep_their_message_in_a_job_that_asks_a_model():
    assert model_errors.told(llm_mod.LLMError("ours"), True) == "ours"
    assert model_errors.told(ValueError(NAME), True) == "the job stopped on an error in the app: ValueError"
    assert model_errors.told(ValueError(NAME), False) == NAME   # as before, for the other jobs (#212)


def test_the_trace_has_the_errors_behind_an_error_without_their_messages():
    def first():
        raise ValueError(NAME)
    try:
        try:
            first()
        except ValueError as e:
            raise llm_mod.LLMError(NAME) from e
    except llm_mod.LLMError as e:
        got = model_errors.trace(e)
        e.__cause__.__cause__ = e   # a circle ends
        assert model_errors.trace(e) == got
    assert got.startswith(model_errors.TRACE + "\n") and "in first" in got and NAME not in got
    assert got.index("ValueError\nand then:\n") < got.rindex("LLMError")


# ---------------------------------------------------------------- a gateway that quotes a name

@needs_db
def test_a_run_that_goes_on_after_a_quoting_error_keeps_none_of_it(conn, server, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    chat_id, _pid = _seed(conn, sessions=2)
    answers = iter([QUOTES, _says(json.dumps(GOOD))])
    server.answer = lambda r: next(answers, QUOTES)   # the jobs that it queues fail in the same pass
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=1)
    _run(conn, job)
    done = conn.execute("SELECT result FROM analysis_runs WHERE job_id = %s", (job,)).fetchone()[0]
    assert done["summarised"] == 1
    assert done["errors"] == ["1 conversation: the model's server refused the request, and its own log says why (gateway said 400)"]
    _nowhere(conn, caplog)


@needs_db
@pytest.mark.parametrize("answer, said", [
    (QUOTES, "the model's server refused the request, and its own log says why (gateway said 400)"),
    (httpx.Response(500, text=f"boom: {NAME}"), "the model's server had an error, and its own log says why (gateway said 500)"),
    (httpx.Response(200, json={"error": NAME}), "the model answered, but not as a model server does"),
    (httpx.Response(200, text=NAME), "the model answered, but not as a model server does"),
    (_says([NAME]), "the model answered, but not as a model server does"),
    (httpx.Response(200, json={"choices": [{"message": {"content": NAME}, "finish_reason": NAME}]}), "finish other"),
    # Postgres can't store this one, and its error quotes it
    (_says(json.dumps({**GOOD, "summary": f"{NAME} \0"})), "the job stopped on an error in the app: UntranslatableCharacter"),
], ids=["400", "500", "an error as an answer", "no JSON", "a list", "a reason of its own", "not to be stored"])
def test_a_retried_and_a_failed_job_keep_none_of_it(conn, server, caplog, answer, said):  # noqa: F811
    caplog.set_level(logging.INFO)
    chat_id, _pid = _seed(conn, sessions=1)
    server.answer = lambda r: answer
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    for status, tries in (("pending", 1), ("pending", 2), ("failed", 3)):
        got = _run(conn, job)
        assert got[:2] == (status, tries) and said in got[2]
        assert said in _result(conn)["error"]
        _nowhere(conn, caplog)
    assert f"\n{model_errors.TRACE}\n" in conn.execute("SELECT last_error FROM jobs WHERE id = %s", (job,)).fetchone()[0]


def _embeds_badly(request) -> httpx.Response:
    return QUOTES if request.url.path.endswith("/embeddings") else _says(json.dumps(GOOD))


@needs_db
def test_an_indexing_job_that_fails_keeps_none_of_it_and_the_models_page_finds_it(conn, server, caplog):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    caplog.set_level(logging.INFO)
    chat_id, _pid = _seed(conn, sessions=1)
    server.answer = _embeds_badly
    llm_jobs.job_session_summary(_ctx(conn, llm=llm_mod.LLM(_cfg(), conn)), {"chat_id": chat_id})
    conn.execute("DELETE FROM jobs")
    job = jobs.enqueue(conn, "embed_sessions", {})
    said = "the search model's server refused the request, and its own log says why (gateway said 400)"
    for status, tries in (("pending", 1), ("pending", 2), ("failed", 3)):
        assert _run(conn, job) == (status, tries, said) and _result(conn)["error"] == said
        _nowhere(conn, caplog)
    assert models._failed(conn, ["embed_sessions"], None, like=models._search_failed(_cfg())) == said
    assert models._failed(conn, ["embed_sessions"], None, unlike=models._search_failed(_cfg())) is None


@needs_db
@pytest.mark.parametrize("answer, said", [
    (QUOTES, "the model gateway answered 400"), (httpx.Response(200, json={"data": [NAME]}), "the embedding call failed")])
def test_topics_that_go_on_without_the_search_model_keep_none_of_it(conn, server, caplog, answer, said):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    caplog.set_level(logging.INFO)
    chat_id, pid = _seed(conn, sessions=4)
    llm = llm_mod.LLM(_cfg(), conn)
    server.answer = lambda r: _says(json.dumps(GOOD))
    llm_jobs.job_session_summary(_ctx(conn, llm=llm), {"chat_id": chat_id})
    topics = {"topics": ["a", "b", "c", "d"], "sessions": [{"ref": f"S{n}", "topics": [n - 1]} for n in (1, 2, 3, 4)]}
    server.answer = lambda r: answer if r.url.path.endswith("/embeddings") else _says(json.dumps(topics))
    out = llm_jobs.job_topics(_ctx(conn, llm=llm, c=_cfg(analysis__topics_max=3)), {"person_id": pid})
    assert out["grouped"] == f"4 topics left ungrouped: the topic names couldn't be embedded ({said})"
    _nowhere(conn, caplog)


# ---------------------------------------------------------------- what was stored before

TRACEBACK = f"Traceback (most recent call last):\n  File \"x.py\"\ntealeaves.llm.LLMError: LiteLLM 400: {NAME}"


def _older(conn) -> None:
    """Jobs and runs as 0.12.0 left them, none of which names a person or a chat."""
    for kind, status, error in (
            ("self_profile", "failed", f"LiteLLM 401: {NAME}\n{TRACEBACK}"),
            ("ask", "failed", f"embeddings 500: {NAME}\n{TRACEBACK}"),
            ("embed_sessions", "pending", f"KeyError: {NAME}\nTraceback (most recent call last):\nKeyError: {NAME}"),
            ("rollups", "done", f"LiteLLM 429: {NAME}\n{TRACEBACK}; a newer copy is queued"),
            ("topics", "failed", f"The embedding model x gives 768 numbers for each text\n{TRACEBACK}"),
            ("classify", "failed", "x" * 3950 + NAME),
            ("open_loops", "failed", "payload rejected by you")):
        conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status, last_error, finished_at) "
                     "VALUES ('gpu', %s, '{}', %s, %s, %s, now())", (kind, f"old {kind}", status, error))
    for status, result in (
            ("failed", {"error": f"LiteLLM 500: {NAME}"}), ("failed", {"error": f"'{NAME}' is not of type 'array'"}),
            ("done", {"topics": 2, "errors": [f"call 1 of 2: LiteLLM 400: {NAME} (3 topics)", f"call 2 of 2: {NAME}"]}),
            ("done", {"loops": 1, "check_error": f"LiteLLM 503: {NAME}"}),
            ("held", {"reason": "the model gateway isn't answering: ConnectError"}), ("done", None)):
        _older_run(conn, status, result, "1 day")
    conn.commit()


def _older_run(conn, status, result, ago) -> None:
    conn.execute("""INSERT INTO analysis_runs (kind, code_version, config_hash, config, status, result, started_at)
                    VALUES ('topics', 'v', 'h', '{}', %s, %s::jsonb, now() - %s::interval)""",
                 (status, None if result is None else json.dumps(result), ago))


def _forget(conn, chat_id, pid) -> None:
    from tealeaves.privacy import forget
    forget.forget(conn, pid)


def _delete(conn, chat_id, pid) -> None:
    from tealeaves import chats
    chats.delete(conn, chat_id)


@needs_db
@pytest.mark.parametrize("how", [_forget, _delete])
def test_forget_and_deleting_a_chat_clear_what_was_stored_before(conn, how, monkeypatch, tmp_path):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, pid = _seed(conn, sessions=1)
    _older(conn)
    model_errors.note_start(conn)
    since = conn.execute("SELECT value FROM settings WHERE key = 'state.own_error_words_since'").fetchone()
    model_errors.note_start(conn)   # a later start changes nothing
    assert conn.execute("SELECT value FROM settings WHERE key = 'state.own_error_words_since'").fetchone() == since
    ours = f"the job stopped on an error in the app: KeyError\n{model_errors.TRACE}\n  File x\nKeyError"
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, last_error) VALUES ('gpu', 'person_labels', 'new', 'failed', %s)", (ours,))
    _older_run(conn, "failed", {"error": "the model took longer than 600 seconds to answer"}, "-1 minute")
    conn.commit()
    assert NAME in _everything(conn)
    how(conn, chat_id, pid)
    conn.commit()
    assert NAME not in _everything(conn)
    cleared = model_errors.CLEARED
    assert dict(conn.execute("SELECT type, last_error FROM jobs WHERE dedupe_key LIKE 'old %' OR dedupe_key = 'new'").fetchall()) == {
        "self_profile": "the model's server refused the key (gateway said 401)",
        "ask": "the search model's server had an error, and its own log says why (gateway said 500)",
        "embed_sessions": cleared,
        "rollups": "the model's server refused the request because of a limit (gateway said 429); a newer copy is queued",
        "topics": "The embedding model x gives 768 numbers for each text",
        "classify": cleared, "open_loops": "payload rejected by you", "person_labels": ours}
    results = [r[0] for r in conn.execute("SELECT result FROM analysis_runs ORDER BY id")]
    assert results == [
        {"error": "the model's server had an error, and its own log says why (gateway said 500)"}, {"error": cleared},
        {"topics": 2, "errors": ["the model's server refused the request, and its own log says why (gateway said 400)", cleared]},
        {"loops": 1, "check_error": "the model's server isn't answering (gateway said 503)"},
        {"reason": "the model gateway isn't answering: ConnectError"}, None,
        {"error": "the model took longer than 600 seconds to answer"}]
    model_errors.clear_stored(conn)   # again, as for the next person
    assert results == [r[0] for r in conn.execute("SELECT result FROM analysis_runs ORDER BY id")]


@needs_db
def test_before_the_worker_ran_once_every_run_counts_as_older(conn):
    _older_run(conn, "failed", {"error": NAME}, "-1 minute")
    model_errors.clear_stored(conn)
    assert _result(conn) == {"error": model_errors.CLEARED}
