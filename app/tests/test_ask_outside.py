"""Questions on an install without a reading model of its own (#8): the outside model may answer them there, through the same
door as every job, and nowhere else. Invented names only. Needs DATABASE_URL (see conftest.py).
"""
import json
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_ask import AskLLM, _client, _index, _sessions, chat  # noqa: E402, F401 - a fixture
from test_cov_worker import _Http  # noqa: E402
from test_overview import _flat  # noqa: E402
from test_privacy_level import _set, checks  # noqa: E402, F401 - a fixture

from tealeaves import ask, chats, jobs, models, readiness, worker  # noqa: E402
from tealeaves import config as cfg  # noqa: E402
from tealeaves.privacy import forget, outbound  # noqa: E402

QUESTION = "What did Ana and Zorbina plan about 1?"


@pytest.fixture()
def outside(conn, chat, checks, no_presidio, monkeypatch):  # noqa: F811
    """No large model here, the search model at home, and questions set to the outside model on a level that needs no model of
    your own. Gives the model client that every job gets, which keeps what it was asked."""
    from tealeaves import embedding
    monkeypatch.setenv("LLM_READER", "none")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")  # indexed by the fixture
    _set(conn, analysis__outside__enabled=True, analysis__routes__ask="outside", analysis__outside__privacy_level="own_decision",
         anonymiser__presidio=False, anonymiser__llm_sweep=False)
    conn.execute("""UPDATE findings SET payload = payload || '{"summary": "Ana and Zorbina planned lunch at the market."}' WHERE kind = 'summary'""")
    conn.commit()
    llm = AskLLM(lambda user: {"answer": "With " + re.search(r"with (\w+)\)", user)[1] + ", a lunch at the market.", "refs": ["S1", "S2"]})
    llm.http = _Http()
    monkeypatch.setattr(worker, "LLM", lambda c, conn=None: llm)
    monkeypatch.setattr(embedding, "LLM", lambda c, conn=None: llm)
    return llm


def _ok(conn) -> None:
    """Your OK to questions, from before, on every level."""
    for on in (1, 2, 3):
        outbound.approve_type(conn, "ask", on)
    conn.commit()


def _asked(conn, question=QUESTION, person=None) -> int:
    qid = ask.ask(conn, question, person)
    conn.commit()
    return qid


def _ask_page() -> tuple[str, bool]:
    """Its words, and whether its button works."""
    page = _client().get("/ask").text
    return _flat(page), "disabled>Ask</button>" not in page


def _work(conn) -> None:
    """The worker's turn: every job that may run now."""
    c = cfg.Config.load(conn)
    while job := jobs.claim(conn, "gpu", tuple(worker._leave(conn, c, False))):
        worker._run("gpu", conn, c, *job)


def _approve(conn, qid: int, action="approve"):
    held = ask.request_held(conn, ask.get(conn, qid)["job_id"])
    conn.commit()
    return _client().post(f"/ask/{qid}/request", data={"request_id": held, "action": action}, follow_redirects=False)


def _sent(llm) -> str:
    assert [x["route"] for x in llm.calls] == ["outside"] * len(llm.calls) and llm.calls
    return json.dumps([x["messages"] for x in llm.calls], ensure_ascii=False)


def test_the_first_question_shows_what_would_leave_and_goes_after_your_ok(conn, outside, chat):  # noqa: F811
    qid = _asked(conn)
    _work(conn)
    q = ask.get(conn, qid)
    assert q["state"] == "approval" and not outside.calls  # no request without your OK
    conn.commit()
    client = _client()
    page = _flat(client.get(f"/ask/{qid}").text)
    held, people, sessions = conn.execute("SELECT payload->'body'->>'user', person_ids, session_ids FROM outbound_pending").fetchone()
    assert (people, sessions) == ([chat[1]], sorted(chat[2]))  # so that what goes takes it along
    assert "This hasn't been sent yet." in page and "4 summaries" in page and "for 30 days" in page
    assert "Ana" in page and not re.search("Ana|Zorbina", held) and re.search(r"Person_\d{3}", held)  # the question itself is yours
    assert "Waiting for your OK" in _flat(client.get("/ask").text) and "Waiting for your OK" in _flat(client.get("/ask/all").text)
    conn.commit()

    assert _approve(conn, qid).headers["location"] == f"/ask/{qid}"
    _work(conn)
    q = ask.get(conn, qid)
    assert (q["state"], q["answer"], q["outside"]) == ("answered", "With Ana, a lunch at the market.", True) and len(q["cited"]) == 2
    assert not re.search("Ana|Zorbina", _sent(outside))
    conn.commit()
    assert "by the outside model" in _flat(client.get(f"/ask/{qid}").text)
    assert outbound.approved_types(conn) == ["ask"]

    later = _asked(conn, "What about 2, with Ana?")
    _work(conn)
    assert ask.get(conn, later)["state"] == "answered" and len(outside.calls) == 2  # for 30 days
    assert conn.execute("SELECT count(*), min(approved_by) FROM outbound_log").fetchone() == (2, "job_type_approval")
    assert ask.delete(conn, qid) and not conn.execute("SELECT 1 FROM outbound_pending").fetchone()  # the one you approved


def test_ask_names_the_provider_where_it_is_known(conn, outside):
    """The one in use for what is to come, and the one that was asked for an answer."""
    from tealeaves import outside_key

    def provider(model):
        cfg.set_state(conn, models.KEY, {"routes": [{"alias": "outside-reader", "model": model, "place": "outside", "at": "", "key_given": "yes"}]})
        outside_key.settle(conn, cfg.Config.load(conn))
        _ok(conn)
    provider("mistral/one")
    assert "Mistral answers. It gets your question" in _ask_page()[0]
    qid = _asked(conn)
    conn.execute("UPDATE jobs SET status = 'running'")
    conn.commit()
    page = _flat(_client().get(f"/ask/{qid}").text)
    assert "The outside model is reading the closest" in page  # it isn't sent yet
    job = ask.get(conn, qid)["job_id"]
    conn.execute("UPDATE jobs SET started_at = now() - interval '1 minute' WHERE id = %s", (job,))
    conn.execute("""INSERT INTO outbound_log (destination, purpose, job_id, payload_hash, approved_by, preview_shown, provider)
                    VALUES ('outside', 'outside:ask', %s, 'x', 'test', false, 'mistral')""", (job,))
    provider("openai/other")  # set since
    conn.commit()
    assert "Mistral is reading the closest" in _flat(_client().get(f"/ask/{qid}").text)
    conn.execute("UPDATE jobs SET started_at = now() + interval '1 minute' WHERE id = %s", (job,))  # made again for the one of now
    conn.commit()
    assert "The outside model is reading the closest" in _flat(_client().get(f"/ask/{qid}").text)
    provider("mistral/one")
    conn.execute("UPDATE jobs SET status = 'pending'")
    conn.commit()
    _work(conn)
    provider("openai/two")
    page = _flat(_client().get(f"/ask/{qid}").text)
    assert "by Mistral (" in page and "OpenAI" not in page and "OpenAI answers." in _ask_page()[0]
    conn.execute("UPDATE outbound_log SET provider = NULL")  # sent before the provider was kept
    conn.commit()
    assert "by the outside model (" in _flat(_client().get(f"/ask/{qid}").text)


@pytest.mark.parametrize("always", [True, False])
def test_declined_sends_nothing_and_asked_about_every_one_approves_one(conn, outside, always):
    if always:
        _set(conn, analysis__outside__require_preview="always")
    first, second = _asked(conn), _asked(conn, "And about 3?")
    _work(conn)
    conn.commit()
    _approve(conn, first, "reject")
    _work(conn)
    assert ask.get(conn, first)["declined"] and not outside.calls
    page = _flat(_client().get(f"/ask/{first}").text)
    assert "You declined the request, so it wasn't sent." in page and "Ask again" in page
    conn.commit()
    _approve(conn, second)
    assert outbound.approved_types(conn) == ([] if always else ["ask"])
    _work(conn)
    assert ask.get(conn, second)["state"] == "answered" and len(outside.calls) == 1


def test_a_declined_question_is_over_for_good(conn, outside, chat):  # noqa: F811
    """Also when its text has changed since, questions were approved for 30 days and it is tried again."""
    first, second = _asked(conn), _asked(conn, "And about 3?")
    _work(conn)
    conn.commit()
    _approve(conn, first, "reject")
    _approve(conn, second)
    _work(conn)
    assert len(outside.calls) == 1
    conn.execute("""UPDATE findings SET payload = payload || '{"summary": "Ana and Zorbina moved the lunch."}' WHERE kind = 'summary'""")
    job = ask.get(conn, first)["job_id"]
    conn.commit()
    client = _client()
    page = client.get("/status").text
    assert f"/jobs/{job}/retry" not in page and f'href="/ask/{first}"' in page
    assert "declined" in client.post(f"/jobs/{job}/retry", follow_redirects=False).headers["location"]
    conn.execute("UPDATE jobs SET status = 'pending', attempts = 0, last_error = NULL WHERE id = %s", (job,))  # as any other way would
    conn.commit()
    _work(conn)
    conn.execute("UPDATE jobs SET run_after = now()")
    conn.commit()
    _work(conn)
    assert len(outside.calls) == 1 and ask.get(conn, first)["answer"] is None
    ask.delete(conn, first)
    assert not conn.execute("SELECT 1 FROM jobs WHERE id = %s", (job,)).fetchone()  # nor does Status go on about it


def test_the_first_question_asks_whatever_the_setting_says(conn, outside, monkeypatch):
    monkeypatch.setenv("TEALEAVES__ANALYSIS__OUTSIDE__REQUIRE_PREVIEW", "never")
    client = _client()
    assert "but for your questions" in client.get("/settings/sharing").text and "but for your first question on Ask" in client.get("/requests").text
    conn.commit()
    qid = _asked(conn)
    _work(conn)
    assert ask.get(conn, qid)["state"] == "approval" and not outside.calls
    conn.commit()
    page = _flat(client.get("/requests").text)
    assert "nothing waits here" not in page and "A question you asked" in page
    _approve(conn, qid)
    later = _asked(conn, "And about 3?")
    _work(conn)
    assert [ask.get(conn, q)["state"] for q in (qid, later)] == ["answered"] * 2


def test_a_route_from_before_counts_once_there_is_no_model_and_still_asks(conn, outside, monkeypatch):
    """It was ignored until #8."""
    monkeypatch.delenv("LLM_READER")
    assert cfg.route(cfg.Config.load(conn), "ask") == "local"
    monkeypatch.setenv("LLM_READER", "none")
    qid = _asked(conn)
    _work(conn)
    assert ask.get(conn, qid)["state"] == "approval" and not outside.calls


@pytest.mark.parametrize("demo, left_out", [("0", False), ("", False), ("no", False), ("1", True)])
def test_an_older_install_stays_one_whatever_the_demos_line_says(monkeypatch, demo, left_out):
    monkeypatch.setenv("TEALEAVES_CONFIG", "/none.yaml")
    monkeypatch.setenv("LLM_READER", "none")
    monkeypatch.setenv("TEALEAVES_DEMO", demo)
    assert cfg.reader_left_out() is left_out


def test_only_the_request_that_was_shown_can_be_approved_there(conn, outside):
    qid, other = _asked(conn), _asked(conn, "And about 3?")
    _work(conn)
    theirs = ask.request_held(conn, ask.get(conn, other)["job_id"])
    conn.commit()
    _client().post(f"/ask/{qid}/request", data={"request_id": theirs, "action": "approve"}, follow_redirects=False)
    assert conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending'").fetchone()[0] == 2


@pytest.mark.parametrize("on, goes, real", [("careful", False, False), ("own_decision", True, False), ("as_written", True, True)])
def test_what_leaves_on_each_level(conn, outside, on, goes, real):
    if not goes:
        waits = _asked(conn)  # from before the level was lowered
    _set(conn, analysis__outside__privacy_level=on)
    _ok(conn)
    client = _client()
    page, works = _ask_page()
    assert works is goes
    if not goes:  # until the checks without a model of your own are there
        assert "The privacy checks stop questions here." in page
        with pytest.raises(ask.QuestionError, match="need a large model of your own"):
            _asked(conn)
        _work(conn)
        assert not outside.calls and ask.get(conn, waits)["state"] == "waiting" and "ask" in worker._leave(conn, cfg.Config.load(conn), False)
        conn.commit()
        return None if "with the settings of now" in _flat(client.get(f"/ask/{waits}").text) else pytest.fail("the page doesn't say so")
    assert "The outside model answers." in page and ("with the real names" in page) is real
    assert "Nothing is sent to an outside model" not in page
    conn.commit()
    qid = _asked(conn)
    _work(conn)
    assert ask.get(conn, qid)["answer"] == "With Ana, a lunch at the market."
    assert ("Zorbina" in _sent(outside), "with Ana" in _sent(outside)) == (real, real)


@pytest.mark.parametrize("on", ["own_decision", "as_written"])
def test_someone_kept_out_is_in_neither_the_question_nor_a_summary(conn, outside, on):
    conn.execute("INSERT INTO persons (display_name, excluded) VALUES ('Zorbina', true)")
    _set(conn, analysis__outside__privacy_level=on)
    _ok(conn)
    qid = _asked(conn)
    _work(conn)
    assert "zorbina" not in _sent(outside).lower() and ask.get(conn, qid)["state"] == "answered"


@pytest.mark.parametrize("how", ["question", "all", "chat", "forget", "forget_asked"])
def test_what_goes_while_a_question_waits_takes_its_request_along(conn, outside, chat, how):  # noqa: F811
    chat_id, pid, _sids = chat
    qid = _asked(conn, person=pid if how == "forget_asked" else None)
    _work(conn)
    assert ask.get(conn, qid)["state"] == "approval"
    conn.commit()
    match how:
        case "question":
            ask.delete(conn, qid)
        case "all":
            ask.delete_all(conn)
        case "chat":
            chats.delete(conn, chat_id, keep_out=False)
        case _:
            forget.forget(conn, pid)
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    _work(conn)
    q = ask.get(conn, qid)
    assert not outside.calls
    if how in ("chat", "forget"):  # it goes on with what is left, which is nothing
        assert q["state"] == "answered" and q["answer"] is None and q["read"] == []
    else:
        assert q is None and conn.execute("SELECT count(*) FROM jobs WHERE type = 'ask' AND status <> 'done'").fetchone()[0] == 0


@pytest.mark.parametrize("approved", [False, True])
def test_a_question_deleted_while_its_request_is_made_is_neither_kept_nor_sent(conn, outside, monkeypatch, approved):
    _set(conn, analysis__outside__monthly_token_budget=10)
    if approved:
        _ok(conn)
    qid = _asked(conn)
    real = outbound.check_gate  # the last of the checks before the request is held or goes

    def deleted_first(*a):
        ask.delete(conn, qid)
        conn.commit()
        return real(*a)
    monkeypatch.setattr(outbound, "check_gate", deleted_first)
    _work(conn)
    assert not outside.calls and not conn.execute("SELECT 1 FROM outbound_pending UNION ALL SELECT 1 FROM outbound_log").fetchone()
    assert set(conn.execute("SELECT status FROM jobs WHERE type = 'ask'").fetchall()) == {("done",)}


def test_a_question_deleted_between_two_tries_is_not_sent_again(conn, outside):
    _ok(conn)
    qid = _asked(conn)
    tries = []

    def complete(job_type, messages, schema, route="local", gate=None, with_names=True):
        gate.still()
        tries.append(route)
        ask.delete(conn, qid)
        gate.still()
        tries.append("again")
    outside.complete_json = complete
    _work(conn)
    assert tries == ["outside"]


def test_deleting_takes_the_requests_of_every_time_it_was_asked(conn, outside, chat):  # noqa: F811
    """A summary that changed while the model wrote has the question asked again, by another job."""
    qid = _asked(conn)
    _work(conn)
    conn.commit()
    _approve(conn, qid)

    def meanwhile(user):
        conn.execute("UPDATE findings SET superseded_by = id WHERE kind = 'summary' AND session_id = %s", (chat[2][0],))
        conn.commit()
        return {"answer": "A lunch.", "refs": ["S1"]}
    outside.answers["ask"] = meanwhile
    _work(conn)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'ask'").fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 1
    first = conn.execute("SELECT min(id) FROM jobs WHERE type = 'ask'").fetchone()[0]
    conn.execute("INSERT INTO outside_answers (job_id, key, answer) VALUES (%s, 'k', '{}')", (first,))
    ask.delete(conn, qid)
    assert not conn.execute("SELECT 1 FROM outbound_pending UNION ALL SELECT 1 FROM outside_answers").fetchone()


@pytest.mark.parametrize("how", ["chat", "summary"])
def test_an_answer_from_what_went_while_it_was_written_is_not_kept(conn, outside, chat, how):  # noqa: F811
    _ok(conn)
    chat_id, _pid, sids = chat
    qid = _asked(conn)
    first = ask.get(conn, qid)["job_id"]
    conn.commit()

    def meanwhile(user):
        if how == "chat":
            chats.delete(conn, chat_id, keep_out=True)
        else:
            conn.execute("UPDATE findings SET superseded_by = id WHERE kind = 'summary' AND session_id = ANY(%s)", (sids,))
        conn.commit()
        return {"answer": "A lunch.", "refs": ["S1"]}
    outside.answers["ask"] = meanwhile
    job = jobs.claim(conn, "gpu")
    worker._run("gpu", conn, cfg.Config.load(conn), *job)
    q = ask.get(conn, qid)
    assert (q["state"], q["read"]) == ("waiting", []) and q["job_id"] != first
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0


def test_a_question_waits_for_the_checks_and_for_the_budget_and_says_so(conn, outside, checks, monkeypatch):  # noqa: F811
    client = _client()
    _ok(conn)
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    checks["name_model"] = "down"
    qid = _asked(conn)
    job = jobs.claim(conn, "gpu")
    worker._run("gpu", conn, cfg.Config.load(conn), *job)
    assert conn.execute("SELECT status FROM jobs WHERE type = 'ask'").fetchone()[0] == "waiting_gate" and not outside.calls
    conn.commit()
    assert "Waiting for the privacy checks. It goes on by itself" in _flat(client.get(f"/ask/{qid}").text)
    assert "Waiting for the privacy checks" in _flat(client.get("/ask").text)
    checks["name_model"] = "ok"
    monkeypatch.delenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED")
    _set(conn, analysis__outside__monthly_token_budget=10)
    conn.execute("UPDATE jobs SET status = 'pending', run_after = now()")
    conn.commit()
    _work(conn)
    assert conn.execute("SELECT status FROM jobs WHERE type = 'ask'").fetchone()[0] == "waiting_budget" and not outside.calls
    conn.commit()
    assert "room in the monthly budget" in _flat(client.get(f"/ask/{qid}").text) and "Waiting for the budget" in _flat(client.get("/ask").text)
    assert ask.delete(conn, qid) and not conn.execute("SELECT 1 FROM jobs").fetchone()  # one that waits for these goes too


@pytest.mark.parametrize("where", ["config.yaml", "Settings", "environment"])
def test_with_a_model_of_your_own_no_question_leaves_whatever_a_file_says(conn, outside, tmp_path, monkeypatch, where):
    conn.execute("DELETE FROM settings WHERE key = 'analysis.routes.ask'")
    if where == "config.yaml":
        path = tmp_path / "config.yaml"
        path.write_text("analysis: {routes: {ask: outside}}")
        monkeypatch.setattr(cfg, "config_path", lambda: path, raising=False)
        monkeypatch.setenv("TEALEAVES_CONFIG", str(path))
    elif where == "environment":
        monkeypatch.setenv("TEALEAVES__ANALYSIS__ROUTES__ASK", "outside")
    else:
        _set(conn, analysis__routes__ask="outside")  # from when there was none
    monkeypatch.delenv("LLM_READER")
    _set(conn, analysis__outside__privacy_level="as_written")
    _ok(conn)
    c = cfg.Config.load(conn)
    assert cfg.route(c, "ask") == "local" and c.kept_local and models.no_answers(conn, c) == ""
    conn.commit()
    page = _flat(_client().get("/ask").text)
    assert "Your own model answers on your network" in page and "Nothing is sent to an outside model." in page
    conn.commit()
    _asked(conn)
    worker._run("gpu", conn, c, *jobs.claim(conn, "gpu"))
    assert [x["route"] for x in outside.calls] == ["local"] and not conn.execute("SELECT 1 FROM outbound_log").fetchone()
    with pytest.raises(ValueError, match="cannot be changed"):
        cfg.set_ui_setting(conn, "analysis.routes.ask", "outside")


def test_a_request_that_waited_is_answered_at_home_once_there_is_a_model(conn, outside, monkeypatch):
    qid = _asked(conn)
    _work(conn)
    assert outbound.release_questions(conn, cfg.Config.load(conn)) == 0 and ask.get(conn, qid)["state"] == "approval"
    conn.commit()
    monkeypatch.delenv("LLM_READER")
    page = _flat(_client().get(f"/ask/{qid}").text)
    assert "your own model answers it in a moment" in page and "Approve" not in page
    c = cfg.Config.load(conn)
    assert outbound.release_questions(conn, c) == 1 and not conn.execute("SELECT 1 FROM outbound_pending").fetchone()
    worker._run("gpu", conn, c, *jobs.claim(conn, "gpu"))
    assert ask.get(conn, qid)["state"] == "answered" and [x["route"] for x in outside.calls] == ["local"]


@pytest.mark.parametrize("change", [{"analysis__outside__privacy_level": "careful"}, {"analysis__outside__enabled": False},
                                    {"analysis__routes__ask": "local"}])
def test_a_request_that_the_settings_of_now_stop_is_not_offered(conn, outside, change):
    qid = _asked(conn)
    _work(conn)
    _set(conn, **change)
    page = _flat(_client().get(f"/ask/{qid}").text)
    assert "can't be answered with the settings of now" in page and "Approve" not in page


def test_status_says_when_only_questions_are_set_to_the_outside_model(conn, outside):
    page = _flat(_client().get("/status").text)
    assert "No job writes summaries here." in page and "need a large model" not in page
    conn.commit()
    _set(conn, analysis__routes__session_summary="outside")
    assert "No job writes summaries here." not in _flat(_client().get("/status").text)


def test_the_extra_check_alone_stops_questions_too_and_ask_says_so(conn, outside):
    _set(conn, anonymiser__llm_sweep=True)
    page, works = _ask_page()
    assert "The extra check of what leaves needs a large model of your own" in page and not works


def test_on_careful_questions_go_once_you_said_that_the_other_checks_are_enough(conn, outside, monkeypatch):
    from test_without_own_model import Service

    from tealeaves.privacy import names
    monkeypatch.setattr(names, "for_anonymiser", lambda c: Service())
    _set(conn, analysis__outside__privacy_level="careful", anonymiser__llm_sweep=True)
    page, works = _ask_page()
    assert "The privacy checks stop questions here." in page and "Settings can go without it." in page and not works
    with pytest.raises(ask.QuestionError, match="privacy checks"):
        _asked(conn)
    conn.rollback()
    _set(conn, anonymiser__without_own_model=True)
    assert _ask_page()[1]
    _ok(conn)
    qid = _asked(conn)
    _work(conn)
    assert ask.get(conn, qid)["state"] == "answered" and not re.search("Ana|Zorbina", _sent(outside))


def test_where_questions_are_answered_is_offered_only_without_a_model_of_your_own(conn, outside, monkeypatch):
    client = _client()
    page = client.get("/settings/sharing").text
    assert 'name="analysis.routes.ask"' in page and "always answered by your own model" not in _flat(page)
    assert "Questions you ask" in _flat(page).split("Outside model")[1]  # the table of where text can go
    res = client.post("/settings/sharing", data={"analysis.routes.ask": "local"}, follow_redirects=False)
    assert "Saved" in res.headers["location"] and cfg.route(cfg.Config.load(conn), "ask") == "local"
    conn.commit()
    page, works = _ask_page()
    assert "No model answers questions yet." in page and not works
    with pytest.raises(ask.QuestionError, match="aren't set to the outside model"):
        _asked(conn)
    conn.commit()
    _set(conn, analysis__routes__ask="outside")
    client.post("/settings/sharing/reset/analysis.routes.ask", follow_redirects=False)
    assert cfg.route(cfg.Config.load(conn), "ask") == "local"
    conn.commit()

    monkeypatch.delenv("LLM_READER")
    page = client.get("/settings/sharing").text
    assert "analysis.routes.ask" not in page and "always answered by your own model" in _flat(page)
    res = client.post("/settings/sharing", data={"analysis.routes.ask": "outside"}, follow_redirects=False)
    assert "Nothing" in res.headers["location"] and not conn.execute("SELECT 1 FROM settings WHERE key = 'analysis.routes.ask' AND value = '\"outside\"'").fetchone()


@pytest.mark.no_model
def test_ask_says_when_the_search_model_is_missing(conn, outside):
    conn.execute("DELETE FROM embeddings")
    conn.commit()
    c = cfg.Config.load(conn)
    assert models.no_answers(conn, c) == "search"
    page, works = _ask_page()
    assert "Questions need the search model." in page and "COMPOSE_PROFILES=ollama" in page and not works
    with pytest.raises(ask.QuestionError, match="need the search model"):
        _asked(conn)
    part = next(p for p in readiness.parts(conn, c, {"kind": "none"}) if p["key"] == "ask")
    assert part["word"] == "Not set up" and "search model" in part["text"]
