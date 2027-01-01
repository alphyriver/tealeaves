"""Text for your own model gets the check for capitalised words that could be a name, as an outside model's does, whenever that
model isn't known to be on your network (#575). Zorbina and Quellmark are invented, and nobody told the app about them.
Needs DATABASE_URL (see conftest.py)."""
import json
import re
from datetime import timedelta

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
    """Answers a summary with all that was said, without the day and time before each line (no model repeats them, and the
    weekday there would be a word like any other, #687), and a topic with the first name in it."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def complete_json(self, job_type, messages, schema, route="local", with_names=True):
        self.sent.append([m["content"] for m in messages])
        said = messages[1]["content"]
        if job_type == "topics":
            found = re.search(r"\[name_\d+\]|zorbina", said, re.IGNORECASE)
            return {"topics": [f"{found.group(0)} calls"], "sessions": [{"ref": "S1", "topics": [0]}]}
        return {"summary": re.sub(r"\[[^\]]*\d\d:\d\d\] ?", "", said), "mood": "warm", "topics": []}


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
    from tealeaves.analysis import llm_jobs
    _seed(conn, name="Ana")
    llm = Echo()

    def broken(*a, **kw):
        raise RuntimeError("no list of words")
    ctx = _ctx(conn, llm=llm)
    ctx.run("session_summary", "", "Zorbina called", [])  # at home it isn't needed
    assert llm.sent == [["", "Zorbina called"]]
    llm_jobs._prompt_words()  # reads them once: it goes by the same check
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


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_a_saved_follow_up_isnt_taken_for_the_apps_own_words(conn, place, where):
    """The model gets the follow-ups after its instructions, whose words stay as they are."""
    from test_follow_ups import NOW, TABLE, _chat, _checks, _have_read, _model, _run, _saved
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, ["Zorbina was here", "nice"])])
    _saved(conn, pid, text="Pay zorbina and Mark back for Quellmark")
    _have_read(conn, NOW - timedelta(days=5))
    at_home, away = _model(), _model()
    _run(conn, pid, at_home)
    conn.execute("DELETE FROM follow_up_reads WHERE message_id IN (SELECT id FROM messages WHERE sent_at > %s)", (NOW - timedelta(days=5),))
    conn.execute("DELETE FROM follow_up_read_to")
    place[0] = where
    _run(conn, pid, away)
    [whole], [sent] = _checks(at_home), _checks(away)
    whole, (system, user) = whole["messages"][0]["content"], (m["content"] for m in sent["messages"])
    assert "): Pay zorbina and Mark back for Quellmark" in whole
    instructions, saved = system.split("Follow-ups:\n")
    assert not re.search("zorbina|mark", saved + user, re.IGNORECASE) and re.search(r"\): Pay \[NAME_\d+\] and \[NAME_\d+\] back for \[NAME_", saved)
    assert "[NAME" not in instructions and len(instructions) > 500
    assert instructions.endswith(".\n\n") and whole.split("Follow-ups:\n")[0].endswith(".\n\n")


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_the_names_of_topics_are_checked_though_the_app_wrote_them_in_small_letters(conn, place, monkeypatch, where):
    import test_topic_groups as groups
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    names = ["zorbina calls", "o'quellmark's trips", "self care and a little zorbina", "work", "office", "travel"]
    monkeypatch.setattr(groups, "NAMES", names)
    monkeypatch.setattr(groups, "AXIS", dict(zip(names, groups.AXIS.values(), strict=True)))
    llm = groups.GroupingLLM(lambda lines: {"name": lines[0]})
    place[0] = where
    llm_jobs.job_topics(_ctx(conn, llm=llm, c=_cfg(analysis__topics_max=3)), {"person_id": pid})
    assert [re.sub(r"\d", "1", line) for line in sorted(llm.named[0], key=len)] == [
        "[NAME_1] calls", "o'[NAME_1]'s trips", "self care and a little [NAME_1]"] and llm.named[1] == ["office", "work"]
    # self is a word there and not you, and the group's name, its first line here, has the names back
    assert sorted(groups._topics(conn, pid)) == sorted(["travel", "office", names[0] if llm.named[0][0].endswith("calls") else names[1]
                                                        if llm.named[0][0].endswith("trips") else names[2]])


@needs_db
@pytest.mark.parametrize("where", PLACES)
def test_each_request_of_a_job_comes_out_as_it_would_alone(conn, place, where):
    """In another language many ordinary words aren't known, and one with a capital must not take them from every
    conversation after it."""
    _seed(conn, name="Ana")
    place[0], llm = where, Echo()
    ctx = _ctx(conn, llm=llm)
    for said in ("nanti makan kat rumah", "Nanti jumpa. Rumah dia", "nanti makan kat rumah"):
        ctx.run("session_summary", "", said, [])
    assert [user for _system, user in llm.sent] == ["nanti makan kat rumah", "[NAME_1] jumpa. [NAME_2] dia", "nanti makan kat rumah"]


GERMAN = " ".join(["Der Hund frisst Knochen im Garten hinter dem Haus."] * 700)
MALAY = " ".join(["Rumah besar dekat pasar, nanti makan. Pasar buka, rumah itu jauh. Nanti makan di rumah, besar dekat pasar."] * 400)


@needs_db
@pytest.mark.parametrize("said", [GERMAN, MALAY], ids=["German", "Malay"])
def test_a_text_is_packed_as_long_as_it_goes_out(conn, place, said):
    """[NAME_12] is longer than most words that it stands for. German writes every noun with a capital, and a word that isn't
    an English one goes in small letters too once it had a capital."""
    from tealeaves.analysis import budget, llm_jobs
    from tealeaves.llm import estimate_tokens
    chat_id, _pid = _seed(conn, sessions=1, name="Ana", body_me=said, body_them="ja")
    llm = Echo()
    place[0] = "outside"
    ctx = _ctx(conn, llm=llm)
    llm_jobs.job_session_summary(ctx, {"chat_id": chat_id})
    [(system, user)] = llm.sent
    room = budget.Budget(llm, "local", "session_summary", system).tokens
    assert "[NAME_2]" in user and 0.8 * room < estimate_tokens(user) <= room
    count = [_ctx(conn, llm=llm).budget("session_summary", "").count("Hund") for place[0] in ("outside", "lan")]
    assert count == [estimate_tokens("[NAME_12]"), estimate_tokens("Hund")]


def _packed_for_home(ctx, said):
    fits = ctx.budget("session_summary", "")
    return said[:next(n for n in range(len(said), 0, -100) if fits.fits(said[:n]))]


@needs_db
def test_a_text_packed_for_home_goes_out_when_the_margin_holds_its_stand_ins(conn, wire):  # noqa: F811
    _seed(conn, name="Ana")
    ctx = _llm_ctx(conn)
    said = _packed_for_home(ctx, ("I went out with Zorbina and we had a long and lovely day at the beach. " + "it was so warm there that nobody wanted to leave. " * 4) * 800)
    wire.at["local-reader"] = AWAY
    ctx.run("session_summary", "", said, [])
    ctx.run("session_summary", "", said, [])  # and so do the other prompts that the job packed before it knew
    assert len(wire.prompts()) == 2 and "Zorbina" not in wire.bodies()


@needs_db
def test_one_that_is_too_long_even_so_isnt_sent(conn, wire):  # noqa: F811
    from tealeaves.llm import PromptTooLong
    _seed(conn, name="Ana")
    ctx = _llm_ctx(conn)
    said = _packed_for_home(ctx, GERMAN)
    wire.at["local-reader"] = AWAY
    with pytest.raises(PromptTooLong, match="it was not sent"):
        ctx.run("session_summary", "", said, [])
    assert not wire.prompts()


def _moves(wire, answers, after, forgets):
    """Your own model answers with answers, one a request, and is outside your network after this many. forgets: the minute
    that its place is remembered for is over by then, so the job notices the move itself, before the model client does."""
    asked = []

    def happens(path):
        if path != ASK:
            return None
        asked.append(1)
        if len(asked) == after:
            wire.at["local-reader"] = AWAY
            if forgets:
                gate._forget_place()
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answers(len(asked)))}}]})
    wire.happens = happens
    return asked


@needs_db
@pytest.mark.parametrize("forgets", [False, True], ids=["the client refuses", "the job notices"])
def test_topics_packed_for_home_are_tried_again_and_not_stored_in_part(conn, wire, forgets):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=8)
    _summarise(conn, chat_id)
    conn.execute("UPDATE findings SET payload = payload || jsonb_build_object('summary', %s::text) WHERE kind = 'summary'",
                 (GERMAN[:12000],))
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('topic', %s, %s, 'local', 'local-reader', 'v0', '{"topic": "from before"}')""", (f"topics|person:{pid}|x", pid))
    conn.commit()
    asked = _moves(wire, lambda n: {"topics": [f"dogs {n}"], "sessions": [{"ref": f"S{max(1, n - 1)}", "topics": [0]}]}, 1, forgets)
    with pytest.raises(llm_jobs.PackedForHome):
        llm_jobs.job_topics(_llm_ctx(conn), {"person_id": pid})
    conn.rollback()

    def stored():
        return conn.execute("SELECT count(*), bool_or(payload::text LIKE '%%from before%%') FROM findings "
                            "WHERE kind = 'topic' AND superseded_by IS NULL", ()).fetchone()
    assert asked == [1] and stored() == (1, True)
    done = llm_jobs.job_topics(_llm_ctx(conn), {"person_id": pid})  # the next try packs them anew
    assert "errors" not in done and len(asked) == 9 and stored() == (8, False)


@needs_db
def test_a_summary_packed_for_home_is_packed_once_more(conn, wire):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    chat_id, _pid = _seed(conn, sessions=3, body_me=GERMAN, body_them="ja")
    asked = _moves(wire, lambda n: {"summary": f"dogs {n}", "mood": "warm", "topics": []}, 1, forgets=False)
    done = llm_jobs.job_session_summary(_llm_ctx(conn), {"chat_id": chat_id})
    assert done["summarised"] == 3 and "errors" not in done and len(asked) == 3
    assert conn.execute("SELECT model FROM findings WHERE kind = 'summary' ORDER BY id").fetchall() == [
        ("local-reader",), ("local-reader+stand-ins",), ("local-reader+stand-ins",)]
    assert conn.execute("SELECT count(*) FROM sessions WHERE summary_failed_at IS NOT NULL").fetchone() == (0,)


@needs_db
def test_the_name_of_a_group_isnt_left_out_for_it_either(conn, place, monkeypatch):
    from tealeaves.analysis import llm_jobs
    _chat, pid = _seed(conn, sessions=2)
    ctx = _ctx(conn, llm=Echo())
    monkeypatch.setattr(llm_jobs.embedding, "vectors", lambda conn, llm, names, **kw: ("m", [[1.0] + [0.0] * 1023 for _ in names]))
    monkeypatch.setattr(llm_jobs.topic_groups, "max_topics", lambda c: 1)

    def moved(*a, **kw):
        raise llm_jobs.PackedForHome("too long")
    monkeypatch.setattr(ctx, "run", moved)
    with pytest.raises(llm_jobs.PackedForHome):
        llm_jobs._group_topics(ctx, {"dogs": {1, 2}, "cats": {1}}, pid)
