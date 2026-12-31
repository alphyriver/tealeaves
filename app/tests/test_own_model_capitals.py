"""Text for your own model gets the check for capitalised words that could be a name, as an outside model's does, whenever that
model isn't known to be on your network (#575). Zorbina and Quellmark are invented, and nobody told the app about them.
Needs DATABASE_URL (see conftest.py)."""
import json
import re

import httpx
import pytest

from test_ask import AskLLM, _index, _sessions
from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed, _summarise, needs_db
from test_models_on_your_network import ASK, AWAY, _llm_ctx, wire  # noqa: F401 - a fixture

from tealeaves.privacy import anonymiser, gate

pytestmark = pytest.mark.real_reader_place
HERE = "hi, Zorbina called"
PLACES = ["outside", "unknown"]


@pytest.fixture()
def place(monkeypatch, tmp_path, request):
    """Where your own model is: "lan" until a test says otherwise."""
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    now = ["lan"]
    monkeypatch.setattr(gate, "reader_place", lambda c: now[0])
    return now


class Echo(FakeLLM):
    """Answers a summary with all that it read, and a topic with the first name in it."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def complete_json(self, job_type, messages, schema, route="local", with_names=True):
        self.sent.append([m["content"] for m in messages])
        said = messages[1]["content"]
        if job_type == "topics":
            found = re.search(r"\[name_\d+\]|zorbina", said, re.IGNORECASE)
            return {"topics": [f"{found.group(0)} calls"], "sessions": [{"ref": "S1", "topics": [0]}]}
        return {"summary": said, "mood": "warm", "topics": []}


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_a_summary_and_its_topics_send_no_word_that_could_be_a_name(conn, place, where):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=1, name="Ana", body_me=HERE, body_them="is Quellmark there")
    place[0], llm = where, Echo()
    llm_jobs.job_session_summary(_ctx(conn, llm=llm), {"chat_id": chat_id})
    [(system, said)] = llm.sent
    assert "Zorbina" not in said and "Quellmark" not in said and "[NAME_1] called" in said and "is [NAME_2] there" in said
    assert "[NAME" not in system  # the app's own words stay
    model, summary = conn.execute("SELECT model, payload->>'summary' FROM findings WHERE kind = 'summary'").fetchone()
    assert "Zorbina called" in summary and "is Quellmark there" in summary and "[NAME" not in summary  # the words are back
    assert model == "local-reader+stand-ins"  # as before, so no summary is made again for this
    llm.sent.clear()
    llm_jobs.job_topics(_ctx(conn, llm=llm), {"person_id": pid})
    [(_system, said)] = llm.sent
    assert "zorbina" not in said.lower() and "[NAME_1] called" in said
    assert conn.execute("SELECT payload->>'name' FROM findings WHERE kind = 'topic'").fetchall() == [("zorbina calls",)]


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_a_question_and_what_is_read_for_it_neither(conn, place, where):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, _pid = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    conn.execute("UPDATE findings SET payload = payload || '{\"summary\": \"Quellmark had lunch.\"}' WHERE kind = 'summary'")
    _index(conn, _sessions(conn, chat_id))
    conn.commit()
    place[0], said = where, []
    llm = AskLLM(lambda user: said.append(user) or {"answer": re.search(r"\S+ had lunch", user).group(0), "refs": ["S1"]})
    qid = ask.ask(conn, "about 0: did Zorbina call?")
    llm_jobs.job_ask(_ctx(conn, llm=llm), {"question_id": qid})
    [user] = said
    assert "Zorbina" not in user and "Quellmark" not in user and "did [NAME_1] call?" in user
    assert ask.get(conn, qid)["answer"].startswith("Quellmark had lunch")


@needs_db
def test_a_model_that_moves_while_a_job_runs_gets_none(conn, wire):  # noqa: F811
    _seed(conn, name="Ana")
    ctx = _llm_ctx(conn)
    assert gate.reader_place(ctx.c) == "lan"  # and that is remembered for a minute
    wire.at["local-reader"] = AWAY
    wire.happens = lambda path: httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
        {"summary": "[NAME_1] called, not [NAME_7]", "mood": "warm", "topics": []})}}]}) if path == ASK else None
    res, _route, model = ctx.run("session_summary", "", "Zorbina called", [])
    [sent] = wire.prompts()
    assert "[NAME_1] called" in sent and "Zorbina" not in wire.bodies() and model == "local-reader+stand-ins"
    assert res["summary"] == "Zorbina called, not [NAME_7]"  # a number that stands for nothing stays


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_a_stand_in_that_somebody_typed_isnt_taken_for_the_checks_own(conn, place, where):
    _seed(conn, name="Ana")
    place[0], llm = where, Echo()
    res, _route, _model = _ctx(conn, llm=llm).run("session_summary", "", "he wrote [NAME_1] to Zorbina", [])
    assert llm.sent[0][1] == "he wrote [NAME_1] to [NAME_2]" and res["summary"] == "he wrote [NAME_1] to Zorbina"


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_nothing_is_sent_when_the_check_cant_run(conn, place, monkeypatch, where):
    _seed(conn, name="Ana")
    llm = Echo()

    def broken(*a, **kw):
        raise RuntimeError("no list of words")
    ctx = _ctx(conn, llm=llm)
    ctx.run("session_summary", "", "Zorbina called", [])  # at home it isn't needed
    assert llm.sent == [["", "Zorbina called"]]
    monkeypatch.setattr(anonymiser, "caps_spans", broken)
    place[0] = where
    with pytest.raises(RuntimeError, match="no list of words"):
        ctx.run("session_summary", "", "Zorbina called", [])
    assert len(llm.sent) == 1


@needs_db
@pytest.mark.parametrize("own_reads, sent", [("names", "Ana met Zorbina"), ("stand_ins", "Person_001 met Zorbina")])
def test_on_your_network_the_text_is_as_before(conn, place, own_reads, sent):
    _seed(conn, name="Ana")
    llm = Echo()
    res, _route, _model = _ctx(conn, llm=llm, c=_cfg(analysis__own_model_reads=own_reads)).run("session_summary", "", "Ana met Zorbina", [])
    assert re.sub(r"Person_\d+", "Person_001", llm.sent[0][1]) == sent and res["summary"] == "Ana met Zorbina"
