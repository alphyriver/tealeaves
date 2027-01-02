"""What a connected app's search compares with: each summary as an app may read it (app_index.py). All names are made up.
Needs DATABASE_URL (see conftest.py).
"""
import json
import math
import os
import random
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_app_searches import SEARCHED, SWEPT, Model, _vector, people, prepared  # noqa: E402, F401 - a fixture
from test_cov_mcp_server import _finding, _person, _token, secrets  # noqa: E402, F401 - a fixture

from tealeaves import app_index, config as cfg, embedding, worker  # noqa: E402
from tealeaves.llm import NotOnYourNetwork  # noqa: E402
from tealeaves.mcp_server import server, tokens  # noqa: E402
from tealeaves.privacy import anonymiser  # noqa: E402

QUERIES = ("hiking boots", "soup", "a dentist", "the ridge after the walk", "rent", "garden winter", "flat")


def _rows(conn) -> dict:
    """{session: (words, whether it has a vector)}"""
    return {s: (w, v) for s, w, v in conn.execute("SELECT session_id, words, vector IS NOT NULL FROM app_summaries")}


def _closeness(query: str, text: str) -> float:
    a, b = _vector(query), _vector(text)
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a)) / math.sqrt(sum(x * x for x in b))


def _summary_of(conn, name: str) -> tuple[int, int]:
    return conn.execute("SELECT session_id, id FROM findings WHERE kind = 'summary' AND superseded_by IS NULL AND payload->>'summary' LIKE %s",
                        (f"%{name}%",)).fetchone()


def _index(conn) -> tuple[int, bool]:
    return app_index.prepare(conn, cfg.Config.load(conn), Model())


@pytest.mark.parametrize("other", ["Wimbleton Ostrabek", "Kettlewick Drabsley", "Zo Xu", "Анфиса Квармина", "林小燕"])
def test_the_answer_rests_on_the_text_with_stand_ins(people, conn, other):  # noqa: F811
    """The same chats with another display name: the same answers."""
    before = {q: server.search(q) for q in QUERIES}
    assert all(out["total"] == 7 for out in before.values())
    conn.execute("UPDATE persons SET display_name = %s, nicknames = '{}' WHERE display_name = 'Zorbina Vexmar'", (other,))
    conn.execute("DELETE FROM handles WHERE username IS NOT NULL")
    conn.execute("""UPDATE findings SET payload = jsonb_set(payload, '{summary}', to_jsonb(replace(payload->>'summary', 'Zorbina Vexmar', %s)))""", (other,))
    for sid, text in conn.execute("SELECT session_id, payload->>'summary' FROM findings").fetchall():
        conn.execute("UPDATE embeddings SET vector = %s::vector WHERE ref_id = %s", (json.dumps(_vector(text)), sid))
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    prepared(conn)
    assert {q: server.search(q) for q in QUERIES} == before


def test_closeness_is_that_of_the_text_as_it_is_shown(people):  # noqa: F811
    for q in QUERIES:
        matches = server.search(q)["matches"]
        q = SEARCHED[-1]
        assert [m["closeness"] for m in matches] == [pytest.approx(_closeness(q, m["summary"]), abs=6e-4) for m in matches]
        assert [m["closeness"] for m in matches] == sorted((m["closeness"] for m in matches), reverse=True)


def test_without_vectors_it_says_so(people, conn, monkeypatch):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    with pytest.raises(server.Refused) as e:
        server.search("soup")
    assert str(e.value) == server.PREPARING
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")
    with pytest.raises(server.Refused) as e:
        server.search("soup")
    assert str(e.value) == server.NOT_INDEXED and _index(conn) == (0, False)


def test_while_some_are_missing_the_answer_says_so(people, conn, monkeypatch):  # noqa: F811
    sid, _fid = _summary_of(conn, "Zorbina")
    assert "prepared" not in server.search("soup")["notes"]
    conn.execute("DELETE FROM app_summaries WHERE session_id = %s", (sid,))
    conn.commit()
    out = server.search("blisters after the walk")
    assert out["total"] == 6 and sid not in {m["session"] for m in out["matches"]} and "still being prepared" in out["notes"]
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")
    assert "Indexing conversations is off" in server.search("soup")["notes"]


def test_a_name_learned_later_makes_it_again(people, conn):  # noqa: F811
    """"Blisters" turns out to be someone: their summary is prepared again before it is found."""
    sid, _fid = _summary_of(conn, "blisters")
    assert "blisters" in _rows(conn)[sid][0]
    conn.execute("UPDATE persons SET nicknames = nicknames || 'Blisters'::text WHERE display_name = 'Ada Mark'")
    conn.commit()
    out = server.search("walk")
    assert out["total"] == 6 and sid not in {m["session"] for m in out["matches"]} and sid not in _rows(conn)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'prepare_for_apps' AND status = 'pending'").fetchone()[0] == 1
    assert prepared(conn) == 1
    out = {m["session"]: m for m in server.search("walk")["matches"]}
    assert "blisters" not in out[sid]["summary"] and out[sid]["closeness"] == pytest.approx(_closeness("walk", out[sid]["summary"]), abs=6e-4)


def test_what_a_check_finds_in_the_answer_is_prepared_again(people, conn, monkeypatch):  # noqa: F811
    said = {"items": [{"text": "ridge", "kind": "place"}]}
    monkeypatch.setattr(Model, "complete_json", lambda self, _job, messages, **k: said if "ridge" in messages[-1]["content"] else {"items": []})
    anonymiser._sweep_cache_clear()
    out = server.search("walk")
    assert "ridge" not in json.dumps(out) and out["total"] == 7
    assert [m["closeness"] for m in out["matches"]] == [pytest.approx(_closeness("walk", m["summary"]), abs=6e-4) for m in out["matches"]]
    assert not any("ridge" in words for words, _v in _rows(conn).values())


def test_an_answer_that_keeps_changing_isnt_given(people, conn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_index, "take", lambda *a: None)
    monkeypatch.setattr(Model, "complete_json", lambda self, _job, messages, **k: {"items": [{"text": "ridge", "kind": "place"}]})
    monkeypatch.setattr(app_index, "fresh", lambda *a, **k: None)
    anonymiser._sweep_cache_clear()
    with pytest.raises(server.Refused, match="Ask again"):
        server.search("walk")
    monkeypatch.setattr(app_index, "take", lambda *a: 1 / 0)
    with pytest.raises(server.Refused, match="isn't answering"):
        server.search("walk")


def test_what_the_extra_check_hasnt_read_gets_no_vector(people, conn, monkeypatch):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    monkeypatch.setattr(anonymiser, "_sweep_cached", lambda llm, text: (_ for _ in ()).throw(anonymiser.SweepFailed("it is down")))
    assert _index(conn) == (0, False) and SEARCHED == []
    assert set(_rows(conn).values()) == {(None, False)}
    with pytest.raises(server.Refused):
        server.search("soup")
    monkeypatch.undo()
    assert not app_index._due(conn, "bge-m3", 9)   # its turn comes again, after the others'
    conn.execute("UPDATE app_summaries SET tried_at = now() - interval '2 hours'")
    assert len(app_index._due(conn, "bge-m3", 9)) == 7


def test_one_that_cant_be_read_doesnt_hold_up_the_others(people, conn, monkeypatch):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    real = anonymiser.Anonymiser.pseudonymise

    def fails(self, payload, *a, **k):
        if any("soup" in str(x) for x in payload):
            raise anonymiser.PresidioFailed("no")
        return real(self, payload, *a, **k)
    monkeypatch.setattr(anonymiser.Anonymiser, "pseudonymise", fails)
    assert _index(conn) == (6, False)
    sid, _fid = _summary_of(conn, "soup")
    assert {s for s, (_w, there) in _rows(conn).items() if not there} == {sid}


def test_only_while_an_app_may_search(people, conn):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.execute("UPDATE mcp_tokens SET scope = ARRAY['list_people']")
    conn.commit()
    assert _index(conn) == (0, False)
    app_index.queue(conn, cfg.Config.load(conn))
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    tokens.create(conn, "another", ["search"])
    c = cfg.Config.load(conn)
    assert not app_index.wanted(conn, cfg.Config(cfg._deep_merge(c.data, {"mcp": {"enabled": False}}), c.env))
    app_index.queue(conn, c)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1 and _index(conn) == (7, False)


def test_what_fewer_checks_read_is_read_again_by_all_of_them(people, conn, monkeypatch):  # noqa: F811
    """On My own decision (#595) with the extra check off, an app can search. Back on Careful it is all made again first."""
    from tealeaves.privacy import gate
    swept, on = [], {"name_model", "extra_check"}
    monkeypatch.setattr(anonymiser, "_sweep_cached", lambda *a, _real=anonymiser._sweep_cached: swept.append(1) or _real(*a))
    monkeypatch.setattr(gate, "left_on", lambda c, way: frozenset(on))

    def put_on(level):
        cfg.set_ui_setting(conn, "mcp.privacy_level", level)
        conn.commit()
        swept.clear()
    put_on("own_decision")
    found = server.search("walk")["total"]   # every check is on, so nothing is another text
    on.remove("extra_check")
    swept.clear()
    with pytest.raises(server.Refused, match="still being prepared"):
        server.search("walk")
    assert prepared(conn) >= found and server.search("walk")["total"] >= found and swept == []
    put_on("careful")
    with pytest.raises(server.Refused, match="still being prepared"):
        server.search("walk")
    assert prepared(conn) >= found and swept and server.search("walk")["total"] >= found


def test_as_written_it_has_the_real_names(people, conn, monkeypatch):  # noqa: F811
    """But for those of people who are kept out or forgotten (#595), whose names no closeness shows either. No check is asked."""
    from tealeaves.privacy import forget, level
    swept, (sid, pid, stand_in) = [], _zorbina_in_anothers(conn)
    monkeypatch.setattr(anonymiser, "_sweep_cached", lambda *a, _real=anonymiser._sweep_cached: swept.append(1) or _real(*a))

    def put_on(value):
        cfg.set_ui_setting(conn, "mcp.privacy_level", value)
        conn.commit()

    def found():
        with pytest.raises(server.Refused, match="still being prepared"):
            server.search("dentist")
        prepared(conn)
        out = server.search("dentist")
        for m in out["matches"]:
            assert m["closeness"] == pytest.approx(_closeness("dentist", m["summary"]), abs=6e-4)
        return {m["session"]: m["summary"] for m in out["matches"]}[sid], out
    put_on("as_written")
    text, out = found()
    assert text == "a dentist for Quorlen Tibbsley and Zorbina Vexmar" and stand_in in out["names"] and swept == []
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (pid,))
    conn.commit()
    assert sid not in {m["session"] for m in server.search("dentist")["matches"]} and prepared(conn) == 1
    assert _rows(conn)[sid][0] == "a dentist for Quorlen Tibbsley and [NAME]"
    forget.forget(conn, pid)
    conn.commit()
    prepared(conn)
    assert {m["session"]: m["summary"] for m in server.search("dentist")["matches"]}[sid] == "a dentist for Quorlen Tibbsley and [NAME]"
    put_on("careful")
    text, out = found()
    assert "Quorlen" not in text and "names" not in out and swept
    assert level.of(cfg.Config.load(conn), "apps") == level.CAREFUL


def test_a_new_token_starts_it(people, conn):  # noqa: F811
    from test_apps_page import _client
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    _client().post("/apps/tokens", data={"name": "desk", "preset": "text", "expires": ""})
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'prepare_for_apps'").fetchone()[0] == 1


def test_another_search_model_reads_the_same_text(people, conn, monkeypatch):  # noqa: F811
    words = {s: w for s, (w, _v) in _rows(conn).items()}
    SWEPT.clear()
    monkeypatch.setattr(Model, "embed_identity", lambda self: ("ollama/other", "bbbb"))
    assert app_index.missing(conn, "bge-m3") is False
    embedding.resolve(conn, Model())
    assert app_index.missing(conn, "bge-m3") and prepared(conn) == 7 and SWEPT == []
    assert {s: w for s, (w, _v) in _rows(conn).items()} == words and server.search("soup")["total"] == 7


def test_nothing_is_sent_to_a_search_model_elsewhere(people, conn, monkeypatch):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    monkeypatch.setattr(Model, "embed", lambda self, texts: (_ for _ in ()).throw(NotOnYourNetwork("elsewhere")))
    assert _index(conn) == (0, False) and _rows(conn) == {}


def test_a_job_prepares_some_and_says_that_there_are_more(people, conn, monkeypatch):  # noqa: F811
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    monkeypatch.setattr(app_index, "AT_ONCE", 4)
    assert _index(conn) == (4, True) and _index(conn) == (3, False)


def test_the_marks_are_looked_at_once_for_each_change(people, conn, monkeypatch):  # noqa: F811
    looked = []
    real = app_index.Names.mark
    monkeypatch.setattr(app_index.Names, "mark", lambda self, text: (looked.append(text), real(self, text))[1])
    monkeypatch.setattr(app_index, "MARKS", 3)
    server.search("soup")
    assert looked == []
    conn.execute("UPDATE persons SET nicknames = nicknames || 'Somebody Else'::text WHERE display_name = 'Ada Mark'")
    conn.commit()
    assert server.search("soup")["total"] == 7 and len(looked) == 7
    server.search("walk")
    assert len(looked) == 7
    cfg.set_ui_setting(conn, "me.names", ["Kettlewick"])
    conn.commit()
    assert _index(conn) == (0, False) and len(looked) == 14   # the job does it as well
    server.search("walk")
    assert len(looked) == 14


def test_two_dont_look_at_the_marks_at_once(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import db
    monkeypatch.setattr(app_index, "JOB_WAIT_S", 0.1)
    monkeypatch.setattr(app_index.fresh, "__defaults__", (0.1,))
    with db.tx() as other:
        other.execute("SELECT pg_advisory_xact_lock(hashtext('app_summaries'))")
        assert server.search("soup")["total"] == 7   # nothing changed, so nobody waits
        conn.execute("UPDATE persons SET nicknames = nicknames || 'Blisters'::text WHERE display_name = 'Ada Mark'")
        conn.commit()
        with pytest.raises(server.Refused, match="Ask again in a minute"):
            server.search("soup")
        assert _index(conn) == (0, False)
    assert server.search("soup")["total"] == 6


def test_a_name_learned_while_the_vector_is_made(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import db
    sid, _fid = _summary_of(conn, "blisters")
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    real, left = Model.embed, [1]

    def embed(self, texts):
        if left:
            left.pop()
            with db.tx() as other:
                other.execute("UPDATE persons SET nicknames = nicknames || 'Blisters'::text WHERE display_name = 'Ada Mark'")
        return real(self, texts)
    monkeypatch.setattr(Model, "embed", embed)
    _index(conn)
    assert len(_rows(conn)) == 6 and sid not in _rows(conn)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'prepare_for_apps' AND status = 'pending'").fetchone()[0] == 1
    assert _index(conn) == (1, False) and "blisters" not in _rows(conn)[sid][0]


@pytest.mark.parametrize("text", ["zorbina and VEXMAR, Zorbina-Vexmar; quorlen", "Žofie, z\u030cofie krell", "和陈美玲去 美玲", "do a, Do A and Ada", "@zorb_v77 x",
                                  "zor\u200bbina", "김민준 is 민준", "Анфиса", "Person_001 and Kim_2, kim 2, Al", ""])
def test_the_quick_reading_is_the_same_as_the_usual_one(people, conn, text):  # noqa: F811
    for name in ("김 민준", "Kim_2", "Al", "Rose.Hill", "!!!"):
        conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (name,))
    c = cfg.Config.load(conn)
    quick, usual = app_index.Names(conn, c), anonymiser.Anonymiser(conn, c, name_detector=None)
    assert quick.with_known_names(text) == usual.with_known_names(text) and quick.names_digest() == usual.names_digest()


def test_the_quick_reading_of_any_mixture(conn, secrets):  # noqa: F811
    """The two readings are compared on names put together at random."""
    r = random.Random(4)
    names = ["Al", "Žofie", "O'Brien", "Jean-Paul", "J.R. Ewing", "İpek", "Işıl", "Strauß", "Анна", "陈美玲", "김민준", "김 민준", "さくら", "Team_2", "Block 12",
             "Rose.Hill", "Mary\u200bAnn", "\u00adKim", "Ana", "Do A", "In-A", "call_me", "ΑΝΔΡΕΑΣ", "4Ever", "x2y", "Lệ", "สมชาย", "@nick", "(Tom)", "Will"]
    for n in names:
        conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (n,))
    c = cfg.Config.load(conn)
    quick, usual = app_index.Names(conn, c), anonymiser.Anonymiser(conn, c, name_detector=None)
    between = [" ", "", "-", "_", ".", "\u200b", "\u2014", "3", "\n", "和", "'s ", "@", "\u0301", "\xad", "x"]
    for _ in range(2000):
        text = ""
        for _word in range(r.randint(1, 5)):
            n = r.choice(names)
            text += r.choice([n, n.lower(), n.upper(), n.split()[0], n.replace(" ", r.choice(between)), anonymiser.apart(n), "\u200b".join(n), n[:-1]])
            text += r.choice(between)
        assert quick.with_known_names(text) == usual.with_known_names(text), ascii(text)


@pytest.mark.parametrize("how", ["forget", "delete the chat", "a new summary"])
def test_both_kinds_go_together(people, conn, how):  # noqa: F811
    from tealeaves import chats
    from tealeaves.privacy import forget
    sid, fid = _summary_of(conn, "Zorbina")
    pid, chat = conn.execute("SELECT f.person_id, s.chat_id FROM findings f JOIN sessions s ON s.id = f.session_id WHERE f.id = %s", (fid,)).fetchone()
    assert sid in _rows(conn)
    if how == "forget":
        forget.forget(conn, pid)
    elif how == "delete the chat":
        chats.delete(conn, chat, keep_out=False)
    else:
        new = _finding(conn, "summary", {"summary": "sailed to the lighthouse"}, pid, sid)
        conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (new, fid))
        conn.commit()
        assert sid not in {m["session"] for m in server.search("walk")["matches"]}
        assert _index(conn) == (1, False) and _rows(conn)[sid] == ("sailed to the lighthouse", True)
        conn.execute("UPDATE findings SET superseded_by = id WHERE id = %s", (new,))
        conn.execute("UPDATE mcp_tokens SET revoked_at = now()")   # also with no app connected any more
        assert _index(conn) == (0, False)
    assert sid not in _rows(conn)
    if how != "a new summary":
        assert not conn.execute("SELECT 1 FROM embeddings WHERE ref_id = %s", (sid,)).fetchone()


def _ctx_with(conn, **k):
    from test_cov_llm_jobs import _ctx
    ctx = _ctx(conn, **k)
    ctx.llm, ctx.c = Model(), cfg.Config.load(conn)
    return ctx


def _waiting(conn, job_type: str) -> int:
    return conn.execute("SELECT count(*) FROM jobs WHERE type = %s AND status = 'pending'", (job_type,)).fetchone()[0]


def test_a_job_of_its_own_makes_them_after_your_own(people, conn, monkeypatch):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    conn.execute("DELETE FROM app_summaries")
    conn.execute("DELETE FROM embeddings")
    conn.commit()
    ctx = _ctx_with(conn)
    assert llm_jobs.job_embed_sessions(ctx, {}) == {"embedded": 7} and _waiting(conn, app_index.JOB) == 1
    conn.execute("DELETE FROM jobs")
    monkeypatch.setattr(app_index, "AT_ONCE", 5)
    assert llm_jobs.job_prepare_for_apps(ctx, {}) == {"prepared": 5} and _waiting(conn, app_index.JOB) == 1
    conn.execute("DELETE FROM jobs")
    assert llm_jobs.job_prepare_for_apps(ctx, {}) == {"prepared": 2} and _waiting(conn, app_index.JOB) == 0
    assert all("Zorbina" not in text for text in SEARCHED[7:]) and any("Zorbina" in text for text in SEARCHED[:7])
    conn.execute("DELETE FROM app_summaries WHERE session_id = (SELECT min(session_id) FROM app_summaries)")
    conn.commit()
    c = cfg.Config.load(conn)
    for starts in (lambda: worker._queue_indexing(conn, c), lambda: embedding.queue_missing(conn, c, "bge-m3")):
        conn.execute("DELETE FROM jobs")
        starts()
        assert _waiting(conn, app_index.JOB) == 1 and _waiting(conn, "embed_sessions") == 0


@pytest.mark.parametrize("other", ["ask", "session_summary", "embed_sessions"])
def test_every_other_job_goes_first(people, conn, monkeypatch, other):  # noqa: F811
    """It stops for one after the portion that your model is reading, which is stored, and waiting doesn't give it a better place."""
    from tealeaves import jobs
    conn.execute("DELETE FROM app_summaries")
    conn.execute("DELETE FROM jobs")
    monkeypatch.setattr(app_index, "PORTION", 40)   # one or two summaries each
    job = jobs.enqueue(conn, app_index.JOB, {}, priority=app_index.PRIORITY)
    conn.execute("UPDATE jobs SET created_at = now() - interval '1 day'")
    conn.commit()
    jobs.index_soon(conn)
    assert conn.execute("SELECT priority FROM jobs").fetchone()[0] == app_index.PRIORITY
    assert jobs.claim(conn, "gpu")[0] == job
    first = lambda: worker._goes_first(conn, job, models_only=False)  # noqa: E731
    monkeypatch.setattr(worker.gate, "network_place", lambda *a: "here")
    assert first() is None
    anonymiser._sweep_cache_clear()
    real = Model.complete_json

    def read(self, *a, **k):
        jobs.enqueue(conn, other, {}, priority=40)
        return real(self, *a, **k)
    monkeypatch.setattr(Model, "complete_json", read)
    SWEPT.clear()
    with pytest.raises(jobs.GaveWay):
        app_index.prepare(conn, cfg.Config.load(conn), Model(), first)
    assert len(SWEPT) == 1 and 1 <= len(_rows(conn)) <= 2


def _zorbina_in_anothers(conn) -> tuple[int, int, str]:
    """Another person's summary that names Zorbina too: (conversation, Zorbina's id, their stand-in)"""
    sid, fid = _summary_of(conn, "Quorlen")
    conn.execute("""UPDATE findings SET payload = '{"summary": "a dentist for Quorlen Tibbsley and Zorbina Vexmar"}' WHERE id = %s""", (fid,))
    conn.execute("DELETE FROM app_summaries WHERE session_id = %s", (sid,))
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Zorbina Vexmar'").fetchone()[0]
    conn.commit()
    return sid, pid, conn.execute("SELECT token FROM pseudonyms WHERE person_id = %s", (pid,)).fetchone()[0]


def test_a_forgotten_name_counts_as_a_name_that_is_known(people, conn):  # noqa: F811
    """What was prepared while nothing looked for it is made again (#598), and the quick reading finds it as the usual one does."""
    from tealeaves.privacy import forgotten_names
    sid, fid = _summary_of(conn, "blisters")
    forgotten_names.forget_names(conn, "Blisterina Blisters", [], [])
    conn.commit()
    assert sid not in {m["session"] for m in server.search("walk")["matches"]} and prepared(conn) == 1
    words = _rows(conn)[sid][0]
    assert "blisters" not in words and "[NAME]" in words
    text = conn.execute("SELECT payload->>'summary' FROM findings WHERE id = %s", (fid,)).fetchone()[0]
    c = cfg.Config.load(conn)
    assert app_index.Names(conn, c).with_known_names(text) == anonymiser.Anonymiser(conn, c, name_detector=None).with_known_names(text)


@pytest.mark.parametrize("how", ["forget", "delete the chat"])
def test_a_stand_in_goes_with_its_person(people, conn, how):  # noqa: F811
    from tealeaves import chats
    from tealeaves.privacy import forget
    sid, pid, stand_in = _zorbina_in_anothers(conn)
    assert _index(conn) == (1, False) and stand_in in _rows(conn)[sid][0]
    conn.execute("UPDATE mcp_tokens SET revoked_at = now()")   # also with no app connected any more
    if how == "forget":
        forget.forget(conn, pid)
    else:
        chats.delete(conn, conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (pid,)).fetchone()[0])
    conn.commit()
    left = _rows(conn)
    assert sid not in left and len(left) == 5 and not any(stand_in in (words or "") for words, _v in left.values())


@pytest.mark.parametrize("when", ["complete_json", "embed"])
def test_someone_is_forgotten_while_it_is_prepared(people, conn, monkeypatch, when):  # noqa: F811
    from tealeaves import db
    from tealeaves.privacy import forget
    sid, pid, stand_in = _zorbina_in_anothers(conn)
    anonymiser._sweep_cache_clear()
    real, left = getattr(Model, when), [1]

    def meanwhile(self, *a, **k):
        if left:
            left.pop()
            with db.tx() as other:
                forget.forget(other, pid)
        return real(self, *a, **k)
    monkeypatch.setattr(Model, when, meanwhile)
    _index(conn)
    assert not left and sid not in _rows(conn) and _waiting(conn, app_index.JOB) == 1
    assert _index(conn) == (1, False) and stand_in not in _rows(conn)[sid][0]
    assert stand_in not in json.dumps(server.search("a dentist"))


def test_someone_is_renamed_while_it_is_prepared(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import db
    sid, pid, stand_in = _zorbina_in_anothers(conn)
    anonymiser._sweep_cache_clear()
    real = Model.complete_json

    def meanwhile(self, *a, **k):
        with db.tx() as other:
            other.execute("UPDATE persons SET display_name = 'Wimbleton Ostrabek', nicknames = '{}' WHERE id = %s", (pid,))
        return real(self, *a, **k)
    monkeypatch.setattr(Model, "complete_json", meanwhile)
    _index(conn)
    assert sid not in _rows(conn) and _waiting(conn, app_index.JOB) == 1
    assert _index(conn)[0] >= 1 and stand_in not in _rows(conn)[sid][0]


def test_the_marks_are_looked_at_once_whatever_a_job_finds(people, conn, monkeypatch):  # noqa: F811
    """Each portion finds a name: the next search looks at the others, and no portion does."""
    from tealeaves import db
    conn.execute("DELETE FROM app_summaries WHERE session_id > (SELECT min(session_id) + 3 FROM app_summaries)")
    conn.commit()
    monkeypatch.setattr(app_index, "PORTION", 1)
    monkeypatch.setattr(app_index, "MARKS", 1000)
    real, found, looked, mark = Model.embed, [], [], app_index.Names.mark

    def embed(self, texts):
        found.append(1)
        with db.tx() as other:
            anonymiser.Anonymiser(other, cfg.Config.load(other)).token_for("person", "wobblethorn" + "abcdefg"[len(found)], "llm_sweep")
        return real(self, texts)
    monkeypatch.setattr(Model, "embed", embed)
    monkeypatch.setattr(app_index.Names, "mark", lambda self, text: (looked.append(text), mark(self, text))[1])
    before = {conn.execute("SELECT payload->>'summary' FROM findings WHERE session_id = %s", (s,)).fetchone()[0] for s in _rows(conn)}
    assert _index(conn) == (7 - len(before), False) and len(found) > 1 and not before & set(looked)
    monkeypatch.setattr(Model, "embed", real)
    looked.clear()
    assert server.search("walk")["total"] == 7 and len(looked) == 7


def test_names_that_are_again_what_they_were_are_looked_at_too(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import db
    sid, _pid, _stand_in = _zorbina_in_anothers(conn)
    rename = "UPDATE persons SET nicknames = %s WHERE display_name = 'Ada Mark'"
    with db.tx() as other:
        other.execute(rename, (["dentist"],))
    with monkeypatch.context() as m:
        m.setattr(app_index, "fresh", lambda *a: None)   # the name is learned after the job has looked
        _index(conn)
    assert "dentist" not in _rows(conn)[sid][0]
    conn.execute(rename, ([],))
    conn.commit()
    app_index.fresh(conn, cfg.Config.load(conn))
    assert sid not in _rows(conn)


def test_a_look_at_the_marks_keeps_no_forget_waiting(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import chats, db
    conn.execute("UPDATE persons SET nicknames = nicknames || 'Blisters'::text WHERE display_name = 'Ada Mark'")
    conn.commit()
    real, held = app_index.Names.mark, []

    def mark(self, text):
        if not held:
            with db.tx() as other:
                chats.hold_people(other, alone=True, wait_s=1)
                held.append(1)
        return real(self, text)
    monkeypatch.setattr(app_index.Names, "mark", mark)
    app_index.fresh(conn, cfg.Config.load(conn))
    assert held and len(_rows(conn)) == 6


def test_a_look_at_the_marks_holds_no_row_while_it_waits_for_another(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import db
    conn.execute("UPDATE persons SET nicknames = ARRAY['walked', 'keys'] WHERE display_name = 'Ada Mark'")
    conn.commit()
    first, last = sorted(_summary_of(conn, word)[0] for word in ("walked", "keys"))
    conn.commit()
    lock = "SELECT 1 FROM app_summaries WHERE session_id = %s FOR UPDATE NOWAIT"
    c, slept = cfg.Config.load(conn), []
    with db.tx() as other:
        other.execute(lock, (last,))
        with monkeypatch.context() as m, pytest.raises(app_index.Waiting):
            m.setattr(app_index.time, "sleep", lambda s: slept.append(other.execute(lock, (first,)).fetchone()))
            app_index.fresh(conn, c, 0.01)
    assert slept and len(_rows(conn)) == 7
    app_index.fresh(conn, c)
    assert {first, last}.isdisjoint(_rows(conn))


def test_one_that_couldnt_be_prepared_waits_for_a_forget(people, conn, monkeypatch):  # noqa: F811
    from tealeaves import chats, db
    sid, fid = _summary_of(conn, "soup")
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    monkeypatch.setattr(app_index, "JOB_WAIT_S", 0.1)
    with db.tx() as other:
        chats.hold_people(other, alone=True)
        app_index._not_now(conn, [(sid, fid, "")])
        assert _rows(conn) == {}
        conn.commit()
    app_index._not_now(conn, [(sid, fid, "")])
    assert _rows(conn) == {sid: (None, False)}


def test_what_a_search_keeps_has_nobody_who_is_gone(people, conn):  # noqa: F811
    sid, _fid = _summary_of(conn, "Quorlen")
    c = cfg.Config.load(conn)
    app_index.take(conn, c, Model(), {sid: "a dentist for Person_901"})
    assert "Person_901" not in _rows(conn)[sid][0]
    app_index.take(conn, c, Model(), {sid: "a dentist"})
    assert _rows(conn)[sid] == ("a dentist", True)


def test_a_text_is_cut_once_it_has_its_stand_ins(people, conn):  # noqa: F811
    stand_in = people["Zorbina Vexmar"]
    assert [app_index.cut(f"ab {stand_in} cd", n) for n in (2, 3, 4, 12, 13, 99)] == ["ab", "ab ", "ab ", "ab ", f"ab {stand_in}", f"ab {stand_in} cd"]
    _person(conn, "Gracebell Quandermole", tracked=True)
    _sid, fid = _summary_of(conn, "Quorlen")
    for before in (server.SUMMARY_CHARS - 5, server.EVIDENCE_CHARS - 5):
        text = ("garden boots and soup " * 80)[:before - 1] + " gracebell quandermole and more"
        conn.execute("UPDATE findings SET payload = %s WHERE id = %s", (json.dumps({"summary": text}), fid))
        conn.execute("DELETE FROM annotations")
        conn.execute("INSERT INTO annotations (kind, at, text) VALUES ('life_event', now(), %s)", (text,))
        conn.execute("DELETE FROM findings WHERE kind = 'label'")
        sid = conn.execute("SELECT session_id FROM findings WHERE id = %s", (fid,)).fetchone()[0]
        who = conn.execute("SELECT person_id FROM findings WHERE id = %s", (fid,)).fetchone()[0]
        _finding(conn, "label", {"warmth": {"score": 3, "evidence": [sid]}}, who)
        conn.execute("DELETE FROM app_summaries")
        conn.commit()
        prepared(conn)
        said = [next(m["summary"] for m in server.search("garden boots")["matches"] if m["session"] == sid),
                next(m["summary"] for m in server.summaries()["summaries"] if m["session"] == sid),
                server.life_events()["events"][0]["event"],
                server.person_profile(people["Quorlen Tibbsley"])["labels"]["evidence_sessions"][str(sid)]["summary"]]
        for shown, most in zip(said, [server.SUMMARY_CHARS] * 3 + [server.EVIDENCE_CHARS]):
            assert len(shown) <= most and "gra" not in shown and "Person" not in re.sub(r"Person_[0-9]{3,}", "", shown)


def test_the_fixed_words_of_an_answer_stay(people, conn):  # noqa: F811
    conn.execute("UPDATE persons SET nicknames = ARRAY['Week', 'Telegram'] WHERE display_name = 'Ada Mark'")
    conn.execute("INSERT INTO handles (platform, platform_user_id, person_id) SELECT 'elsewhere', 'x', id FROM persons WHERE display_name = 'Ada Mark'")
    conn.commit()
    assert server.get_metrics(["messages"], period="week")["period"] == "week"
    assert {tuple(p["platforms"]) for p in server.list_people()["people"]} == {("telegram",)}
    conn.execute("UPDATE persons SET nicknames = ARRAY['Done', 'Telegram'] WHERE display_name = 'Ada Mark'")
    for platform in ("telegram", "elsewhere"):
        conn.execute("DELETE FROM imports")
        conn.execute("INSERT INTO imports (source, platform, status, finished_at) VALUES ('api', %s, 'done', now())", (platform,))
        conn.commit()
        last = server.import_status()["last_import"]
        assert last["status"] == "done" and last.get("platform") == ("telegram" if platform == "telegram" else None)


def test_a_person_without_a_stand_in_yet_gets_one_that_stays(people, conn):  # noqa: F811
    sid, fid = _summary_of(conn, "Zorbina")
    conn.execute("DELETE FROM pseudonyms")
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    prepared(conn)
    stand_in = conn.execute("SELECT token FROM pseudonyms p JOIN findings f ON f.person_id = p.person_id WHERE f.id = %s", (fid,)).fetchone()[0]
    assert stand_in in _rows(conn)[sid][0] and server.search("walk")["total"] == 7


def test_a_search_says_so_while_what_a_check_found_is_looked_at_elsewhere(people, monkeypatch):  # noqa: F811
    def busy(*a):
        raise app_index.Waiting
    monkeypatch.setattr(app_index, "take", busy)
    monkeypatch.setattr(Model, "complete_json", lambda self, _job, messages, **k: {"items": [{"text": "ridge", "kind": "place"}]})
    anonymiser._sweep_cache_clear()
    with pytest.raises(server.Refused, match="Ask again in a minute"):
        server.search("walk")
