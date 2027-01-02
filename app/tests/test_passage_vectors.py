"""The index by meaning of messages (#295): what is sent to the search model, what is stored, when it starts, and that it goes with
the messages it was made from. The gateway and the model server are replaced by what they say. Invented chats only. Needs
DATABASE_URL (see conftest.py)."""
import json
import re
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from test_cov_llm_jobs import _cfg, _ctx, needs_db
from test_models_on_your_network import AWAY, HOME, wire  # noqa: F401
from test_search_index import TAKES_OUT, Archive, _gone, complete

from tealeaves import chats, config as cfg, db, embedding, jobs, models, passage_vectors as pv, people_actions, readiness, search_index as si, worker
from tealeaves import llm as llm_mod
from tealeaves.privacy import forget, gate

pytestmark = [needs_db, pytest.mark.real_reader_place]
FIRST, SECOND = "ollama/bge-m3", "ollama/another-embedder"


@pytest.fixture()
def net(wire, monkeypatch):  # noqa: F811
    """The gateway and an Ollama at home. card: where that has the model, None while it isn't loaded. meets(texts): called
    before an answer to an embedding request, which it can give itself."""
    wire.model, wire.card, wire.asked, wire.meets = FIRST, True, [], lambda texts: None
    plain = wire.__call__

    def answer(request):
        path = request.url.path
        if path == "/model/info" and wire.info is None:
            return httpx.Response(200, json={"data": [{"model_name": "local-embed", "litellm_params": {
                "model": wire.model, "api_base": wire.at["local-embed"]}}]})
        if path.endswith("/api/ps"):
            wire.sent.append(("GET", str(request.url), ""))
            loaded = {"name": f"{wire.model.split('/')[1]}:latest", "size": 600, "size_vram": 600 if wire.card else 0}
            return httpx.Response(200, json={"models": [loaded] if wire.card is not None else []})
        if path == "/v1/embeddings":
            texts = json.loads(request.content)["input"]
            if texts == [*pv.ORDINARY]:  # made once, and no message
                return plain(request)
            wire.asked += texts
            if (own := wire.meets(texts)) is not None:
                return own
        return plain(request)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: (request.read(), answer(request))[1])
    monkeypatch.setattr(models, "has_search", lambda conn, c: True)
    return wire


@pytest.fixture()
def archive(conn):
    a = Archive(conn)
    complete(conn)
    return a


def run(conn, goes_first=None):
    ctx = _ctx(conn, llm=llm_mod.LLM(_cfg(), conn), c=_cfg())
    ctx.goes_first = goes_first or ctx.goes_first
    return pv.job(ctx, {})


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def stored(conn) -> int:
    return one(conn, "SELECT count(*) FROM passage_vectors WHERE vector IS NOT NULL")


def waiting(conn) -> int:
    return one(conn, "SELECT count(*) FROM jobs WHERE type = %s AND status = 'pending'", pv.JOB)


def sent(net) -> set[str]:
    return set(re.findall(r"\bc\d+d\d+n\d+\w+", "\n".join(net.asked)))


def passages(conn) -> int:
    return one(conn, "SELECT count(*) FROM passages")


# ---------------------------------------------------------------- what is sent and stored

def test_each_passage_gets_a_vector_from_its_messages_alone(archive, conn, net):
    assert run(conn) == {"embedded": passages(conn)} and stored(conn) == passages(conn) > 5
    assert sent(net) == {w for (b,) in conn.execute("SELECT body FROM messages") for w in b.split()[1:]}
    assert all(re.fullmatch(r"hello \w+", line) for text in net.asked for line in text.split("\n"))  # no name, date or title
    assert one(conn, "SELECT bool_and(bits = binary_quantize(vector)::bit(1024)) FROM passage_vectors")
    net.asked.clear()
    assert run(conn) == {"embedded": 0} and net.asked == [] and waiting(conn) == 0


def test_newest_first_in_parts_that_go_on_after_a_stop(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "PART", 2)
    monkeypatch.setattr(pv, "BATCH", 1)
    everything = passages(conn)
    assert run(conn) == {"embedded": 2} and "d20n0ben" in net.asked[0] and waiting(conn) == 1
    newest = "SELECT min(t.started_at) FROM passages t JOIN passage_vectors v ON v.passage_id = t.id"
    assert one(conn, newest) >= one(conn, "SELECT max(t.started_at) FROM passages t WHERE NOT EXISTS (SELECT 1 FROM passage_vectors v WHERE v.passage_id = t.id)")
    while waiting(conn):
        conn.execute("DELETE FROM jobs")
        run(conn)
    assert stored(conn) == everything and len(net.asked) == everything  # none of them twice


def test_any_other_job_for_a_model_goes_first(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "BATCH", 1)
    mine = jobs.enqueue(conn, pv.JOB, {}, priority=pv.PRIORITY)
    conn.commit()
    net.meets = lambda texts: jobs.enqueue(conn, "session_summary", {"chat_id": 1}, priority=90) and None
    leave = tuple(jobs.GPU_TYPES - {pv.JOB})
    row = jobs.claim(conn, "gpu", leave)
    worker._run("gpu", conn, _cfg(), *row)
    assert stored(conn) == 1 and conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (mine,)).fetchone() == ("pending", 0)
    assert jobs.claim(conn, "gpu")[1] == "session_summary"
    # One that the worker leaves alone now doesn't stop it, and a second thread for the reading model never takes it
    assert jobs.goes_first(conn, mine, ("session_summary",)) is None and pv.JOB not in jobs.CHAT_TYPES


def test_a_long_message_is_sent_in_part(archive, conn, net):
    archive.say(archive.with_ada, archive.ada, 0, day=40, text="kayak " * 5_000)
    from tealeaves.analysis.sessions import build_sessions
    build_sessions(conn, archive.with_ada, 3)
    conn.commit()
    si.build(conn)
    run(conn)
    assert max(map(len, net.asked)) == pv.SENT


def test_requests_stay_small(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "REQUEST", 300)
    sizes = []
    net.meets = lambda texts: sizes.append(sum(map(len, texts)))
    run(conn)
    assert stored(conn) == passages(conn) and len(sizes) > 2 and max(sizes) <= 300


# ---------------------------------------------------------------- only on your network

@pytest.mark.parametrize("at", [AWAY, "", "http://embedder.internal:8080/v1"])
def test_nothing_is_sent_while_the_model_is_outside_or_its_place_unknown(archive, conn, net, at):
    net.at["local-embed"], net.model = at, "openai/bge-m3"  # an Ollama without an address is the one beside the gateway
    cfg.set_state(conn, pv.CARD, True)
    out = run(conn)
    assert out["embedded"] == 0 and "nothing was sent" in out["skipped"] and net.asked == [] and stored(conn) == 0


def test_nor_from_the_moment_it_is(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "BATCH", 1)
    net.meets = lambda texts: net.at.update({"local-embed": AWAY})
    out = run(conn)
    assert "outside your network" in out["skipped"] and len(net.asked) == 1 and stored(conn) == 1
    gate.record_embedding(conn, _cfg())
    pv.check(conn, _cfg())
    assert waiting(conn) == 0 and pv.state(conn, _cfg()) is None
    net.at["local-embed"], net.meets = HOME, lambda texts: None
    gate.record_embedding(conn, _cfg())
    pv.check(conn, _cfg())
    assert waiting(conn) == 1


# ---------------------------------------------------------------- what is kept out, deleted or changed

def test_what_was_kept_out_before_isnt_sent(archive, conn, net):
    people_actions.act(conn, "exclude", [archive.ada])
    conn.execute("UPDATE chats SET skipped_reason = 'too large' WHERE id = %s", (archive.with_ben,))
    conn.commit()
    si.build(conn)
    run(conn)
    assert sent(net) and not {w for w in sent(net) if w.endswith("ada") or w.startswith((f"c{archive.with_ada}d", f"c{archive.with_ben}d"))}


@pytest.mark.parametrize("act", [lambda a: people_actions.act(a.conn, "exclude", [a.ada]), lambda a: chats.keep_out(a.conn, a.group)])
def test_nor_what_is_kept_out_midway(archive, conn, net, monkeypatch, act):
    monkeypatch.setattr(pv, "BATCH", 1)
    gone = {"n": 0}

    def meets(texts):
        gone["n"] += 1
        if gone["n"] == 1:
            act(archive)
            conn.commit()
            net.asked.clear()
    net.meets = meets
    everything = passages(conn)
    run(conn)
    left_out = {w for w in sent(net) if w.endswith("ada")} if passages(conn) and one(conn, "SELECT excluded FROM persons WHERE id = %s", archive.ada) \
        else {w for w in sent(net) if w.startswith(f"c{archive.group}d")}
    assert sent(net) and not left_out and passages(conn) < everything


def test_a_text_that_is_asked_for_alone_is_read_again(archive, conn, net):
    """The request failed, and someone is kept out before its texts are sent one by one."""
    def meets(texts):
        if len(texts) > 1:
            people_actions.act(conn, "exclude", [archive.ada])
            conn.commit()
            net.asked.clear()
            return httpx.Response(500, json={"error": "unsupported value: NaN"})
    net.meets = meets
    run(conn)
    assert sent(net) and not {w for w in sent(net) if w.endswith("ada")}


@pytest.mark.parametrize("name", TAKES_OUT)
def test_its_vectors_go_with_what_goes(archive, conn, net, name):
    act, which = TAKES_OUT[name]
    gone = _gone(archive, which)
    run(conn)
    holds = "SELECT count(*) FROM passages t JOIN passage_vectors v ON v.passage_id = t.id WHERE tsvector_to_array(t.words) && %s::text[]"
    assert one(conn, holds, list(gone)) > 0
    act(archive)
    conn.commit()
    assert one(conn, holds, list(gone)) == 0 and stored(conn) == passages(conn)


def test_a_new_splitting_takes_them_too(archive, conn, net, monkeypatch):
    run(conn)
    monkeypatch.setattr(si, "MESSAGES", 4)
    conn.execute("DELETE FROM passage_sessions")
    conn.commit()
    si.build(conn)
    left = stored(conn)
    assert left < passages(conn)
    run(conn)
    assert stored(conn) == passages(conn)


@pytest.mark.parametrize("act", [
    lambda a: forget.forget(a.conn, a.ada), lambda a: chats.delete(a.conn, a.with_ada),
    lambda a: a.conn.execute("UPDATE messages SET body = 'changed' WHERE id = %s", (a.message(a.group, a.ben),))])
def test_no_vector_for_what_went_while_the_model_read_it(archive, conn, net, act):
    before = {i for (i,) in conn.execute("SELECT id FROM passages")}

    def meets(texts):
        act(archive)
        conn.commit()
    net.meets = meets
    run(conn)
    after = {i for (i,) in conn.execute("SELECT id FROM passages")}
    assert after < before and {i for (i,) in conn.execute("SELECT passage_id FROM passage_vectors")} == after


def test_it_waits_for_a_forget_that_isnt_done(archive, conn, net):
    """The Forget took the passages out and hasn't ended: the vectors aren't stored beside it, and none is left after it."""
    started, out = threading.Event(), []

    def work():
        with db.connect() as other:
            out.append(run(other))

    def meets(texts):
        forget.forget(conn, archive.ada)
        started.set()
    net.meets = meets
    job = threading.Thread(target=work)
    job.start()
    assert started.wait(20)
    job.join(1)
    assert job.is_alive()
    conn.commit()
    job.join(20)
    assert stored(conn) == passages(conn) == out[0]["embedded"]


def test_a_conversation_that_changed_waits_for_the_index_of_words(archive, conn, net):
    conn.execute("DELETE FROM passage_sessions WHERE session_id IN (SELECT id FROM sessions WHERE chat_id = %s)", (archive.group,))
    conn.commit()
    run(conn)
    assert sent(net) and not {w for w in sent(net) if w.startswith(f"c{archive.group}d")}


# ---------------------------------------------------------------- the model

def test_another_model_starts_it_again_and_no_old_vector_counts(archive, conn, net):
    run(conn)
    first = embedding.current(conn)
    net.model = SECOND
    embedding.check(conn, _cfg())
    pv.check(conn, _cfg())
    assert waiting(conn) == 1 and pv.state(conn, _cfg())["done"] == 0
    run(conn)
    assert conn.execute("SELECT DISTINCT embedding_model_id FROM passage_vectors").fetchall() == [(embedding.current(conn),)] != [(first,)]
    assert stored(conn) == passages(conn)


def test_a_model_that_changes_while_it_is_asked_gives_no_vector(archive, conn, net):
    embedding.resolve(conn, llm_mod.LLM(_cfg(), conn))
    net.meets = lambda texts: setattr(net, "model", SECOND)
    assert run(conn) == {"embedded": 0} and stored(conn) == 0 and waiting(conn) == 1


def test_a_model_of_another_size_is_refused(archive, conn, net):
    net.meets = lambda texts: httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0] * 768} for i in range(len(texts))]})
    with pytest.raises(llm_mod.LLMError, match="768 numbers"):
        run(conn)
    assert stored(conn) == 0


@pytest.mark.parametrize("bad", [httpx.Response(500, json={"error": "unsupported value: NaN"}), httpx.Response(400, json={"error": "too large"})])
def test_a_text_that_the_model_cant_take_doesnt_hold_up_the_others(archive, conn, net, bad):
    net.meets = lambda texts: bad if any("d20n0ben" in t for t in texts) else None
    run(conn)
    assert stored(conn) == passages(conn) - 1 == one(conn, "SELECT count(*) FROM passage_vectors") - 1
    net.asked.clear()
    assert run(conn) == {"embedded": 0} and net.asked == []  # nor is it tried for ever


def test_a_number_that_isnt_one_counts_as_none(archive, conn, net):
    net.meets = lambda texts: httpx.Response(200, text=json.dumps({"data": [
        {"index": i, "embedding": [float("nan") if "d20n0ben" in t else 1.0] * 1024} for i, t in enumerate(texts)]}))
    run(conn)
    assert stored(conn) == passages(conn) - 1


@pytest.mark.parametrize("bad", [httpx.Response(500, json={"error": "broken"}), httpx.Response(429, json={"error": "limit"})])
def test_a_model_that_takes_nothing_fails_the_job(archive, conn, net, bad):
    net.meets = lambda texts: bad
    with pytest.raises(llm_mod.LLMError):
        run(conn)
    assert one(conn, "SELECT count(*) FROM passage_vectors") == 0


def test_nor_one_that_breaks_while_they_are_asked_one_by_one(archive, conn, net):
    net.meets = lambda texts: httpx.Response(500, json={"error": "broken"}) if len(texts) > 1 else httpx.Response(429, json={"error": "limit"})
    with pytest.raises(llm_mod.LLMError):
        run(conn)
    assert one(conn, "SELECT count(*) FROM passage_vectors") == 0


def _vectors(texts, number=1.0):
    return [{"index": i, "embedding": [number] * 1024} for i in range(len(texts))]


@pytest.mark.parametrize("change", [lambda v: [], lambda v: v[:1] + v[2:], lambda v: v + [{"index": len(v), "embedding": [1.0] * 1024}]])
def test_an_answer_with_another_number_of_vectors_fails_the_job(archive, conn, net, monkeypatch, change):
    monkeypatch.setattr(pv, "PART", 3)
    net.meets = lambda texts: httpx.Response(200, json={"data": change(_vectors(texts))})
    with pytest.raises(llm_mod.OddAnswer):
        run(conn)
    assert len(net.asked) == 3 and waiting(conn) == 0 and one(conn, "SELECT count(*) FROM passage_vectors") == 0


def test_vectors_in_another_order_go_to_their_own_passages(archive, conn, net):
    of = {}

    def meets(texts):
        of.update({t: float(i + 1) for i, t in enumerate(texts)})
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [of[t]] * 1024} for i, t in enumerate(texts)][::-1]})
    net.meets = meets
    run(conn)
    ids = [i for (i,) in conn.execute("SELECT id FROM passages")]
    texts = pv._texts(conn, ids)
    assert len(ids) > 5 and {i: json.loads(v)[0] for i, v in conn.execute("SELECT passage_id, vector::text FROM passage_vectors")} == {i: of[texts[i]] for i in ids}


def test_a_part_that_stored_nothing_isnt_followed_at_once(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "PART", 2)
    monkeypatch.setattr(pv, "_store", lambda conn, model, made: 0)
    assert run(conn) == {"embedded": 0}
    assert waiting(conn) == 1 and one(conn, "SELECT run_after > now() + interval '1 minute' FROM jobs WHERE type = %s", pv.JOB)


def test_an_error_that_passes_leaves_no_passage_out(archive, conn, net):
    failed = []

    def meets(texts):
        if len(texts) > 1 or not failed and "d20n0ben" in texts[0]:
            failed.extend(texts if len(texts) == 1 else [])
            return httpx.Response(500, json={"error": "busy"})
    net.meets = meets
    run(conn)
    assert len(failed) == 1 and stored(conn) == passages(conn)


@pytest.mark.parametrize("vector", [[float("nan")] * 1024, ["0.5"] * 1024, "AACAPwAAgD8=", None])
def test_a_model_that_gives_no_usable_vector_fails_the_job(archive, conn, net, vector):
    net.meets = lambda texts: httpx.Response(200, text=json.dumps({"data": [{"index": i, "embedding": vector} for i in range(len(texts))]}))
    with pytest.raises(llm_mod.OddAnswer):
        run(conn)
    assert one(conn, "SELECT count(*) FROM passage_vectors") == 0


# ---------------------------------------------------------------- when it starts

def test_with_a_graphics_card_it_follows_the_index_of_words(archive, conn, net):
    worker.h_index_passages(conn, _cfg(), jobs.enqueue(conn, si.JOB), {})
    conn.commit()
    assert waiting(conn) == 1
    worker.loop("gpu", threading.Event(), once=True)
    assert stored(conn) == passages(conn) and pv.state(conn, _cfg()) == {
        "done": 5, "total": 5, "asks": False, "card": True, "stops": False, "takes": None}


@pytest.mark.parametrize("model, card", [(FIRST, False), ("openai/bge-m3", None)])
def test_without_one_nothing_starts_by_itself(archive, conn, net, model, card):
    net.model, net.card = model, card
    pv.queue(conn, _cfg())
    assert "Start" in run(conn)["skipped"] and set(net.asked) <= {pv.WORD} and stored(conn) == 0
    conn.execute("DELETE FROM jobs")
    for _ in range(2):
        pv.check(conn, _cfg())
        pv.queue(conn, _cfg())
    assert waiting(conn) == 0
    now = pv.state(conn, _cfg())
    assert now["asks"] and now["card"] is card and not now["stops"]


def test_a_card_that_is_put_in_later_starts_it(archive, conn, net):
    net.card = False
    run(conn)
    net.card = True
    pv.check(conn, _cfg())
    assert waiting(conn) == 1


def test_a_model_that_isnt_loaded_is_loaded_with_no_message(archive, conn, net):
    net.card = None
    net.meets = lambda texts: setattr(net, "card", False)
    run(conn)
    assert net.asked == [pv.WORD]


def test_start_and_stop_in_settings(archive, conn, net, monkeypatch):
    from tealeaves.api.app import app
    net.card = False
    run(conn)
    conn.commit()
    with TestClient(app) as web:
        page = web.get("/settings/models").text
        assert "Without a graphics card this can take many hours." in page and ">Start</button>" in page
        web.post("/settings/models/meaning", data={"on": "1"})
        assert waiting(conn) == 1 and ">Stop</button>" in web.get("/settings/models").text
        conn.commit()
        monkeypatch.setattr(pv, "BATCH", 1)
        net.meets = lambda texts: web.post("/settings/models/meaning", data={"on": "0"}) and None
        assert run(conn) == {"embedded": 1, "skipped": "it was stopped"}
        assert ">Start</button>" in web.get("/settings/models").text
        net.meets = lambda texts: None
        web.post("/settings/models/meaning", data={"on": "1"})
        conn.commit()
        run(conn)
        assert "All 5 conversations are indexed." in web.get("/settings/models").text


def test_another_model_needs_another_start(archive, conn, net):
    net.card = False
    run(conn)
    pv.start(conn, _cfg())
    run(conn)
    assert stored(conn) == passages(conn)
    net.model = SECOND
    embedding.check(conn, _cfg())
    conn.execute("DELETE FROM jobs")
    pv.check(conn, _cfg())
    assert waiting(conn) == 0 and pv.state(conn, _cfg())["asks"]


def test_how_long_the_rest_takes_is_known_after_the_first_passages(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "PART", 4)
    monkeypatch.setattr(pv, "BATCH", 1)
    run(conn)
    assert pv.state(conn, _cfg())["takes"] is None  # three were timed
    monkeypatch.setattr(pv, "ESTIMATE", 3)
    left = passages(conn) - 4
    cfg.set_state(conn, pv.PACE, {"model": embedding.current(conn), "passages": 3, "seconds": 3 * 7200 / left})
    assert pv.state(conn, _cfg())["takes"] == "about 2 hours"
    cfg.set_state(conn, pv.PACE, {"model": embedding.current(conn), "passages": 4 * pv.PART + 2, "seconds": 18.0})
    conn.commit()
    pv._keep_pace(conn, embedding.current(conn), 1, 1.0)
    assert cfg.get_state(conn, pv.PACE) == {"model": embedding.current(conn), "passages": 10, "seconds": 10.0}


def test_a_job_that_failed_isnt_queued_again_until_something_changes(archive, conn, net):
    embedding.check(conn, _cfg())
    conn.execute("DELETE FROM jobs")
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) VALUES ('gpu', %s, 'x', 'failed', clock_timestamp())", (pv.JOB,))
    pv.check(conn, _cfg())
    assert waiting(conn) == 0
    net.model = SECOND
    embedding.check(conn, _cfg())
    pv.check(conn, _cfg())
    assert waiting(conn) == 1


def test_it_is_off_with_search_by_meaning(archive, conn, net):
    off = _cfg(analysis__embeddings=False)
    pv.check(conn, off)
    pv.queue(conn, off)
    assert waiting(conn) == 0 and pv.state(conn, off) is None
    assert pv.job(_ctx(conn, llm=llm_mod.LLM(off, conn), c=off), {})["embedded"] == 0 and net.asked == []


# ---------------------------------------------------------------- Status, and who may read it

def test_status_says_how_far_it_is(archive, conn, net, monkeypatch):
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)

    def row():
        part = next(p for p in readiness.parts(conn, _cfg(), {"kind": "none"}) if p["key"] == "meaning")
        return part["word"], part["text"]
    monkeypatch.setattr(pv, "PART", 2)
    run(conn)
    job = one(conn, "SELECT id FROM jobs WHERE type = %s", pv.JOB)
    conn.execute("UPDATE jobs SET status = 'running', started_at = now() WHERE id = %s", (job,))
    word, text = row()
    assert word == "Working" and re.fullmatch(r"\d of 5 conversations so far\.", text)
    jobs.finish(conn, job)
    monkeypatch.setattr(pv, "PART", 500)
    run(conn)
    assert row() == ("Ready", "New messages are added as they come in.")


def test_a_count_that_takes_long_is_kept_for_a_minute(archive, conn, net, monkeypatch):
    monkeypatch.setattr(pv, "_kept", {})
    embedding.resolve(conn, llm_mod.LLM(_cfg(), conn))
    monkeypatch.setattr(pv, "SLOW", -1)
    assert pv.state(conn, _cfg())["done"] == 0
    run(conn)
    assert pv.state(conn, _cfg())["done"] == 0
    monkeypatch.setattr(pv, "SLOW", 100)
    pv._kept.update({model: (0.0, found) for model, (_, found) in pv._kept.items()})  # the minute is over
    assert pv.state(conn, _cfg())["done"] == 5 and not pv._kept


@pytest.mark.parametrize("model, card, says", [(FIRST, False, "the processor"), ("openai/bge-m3", None, "Without a graphics card")])
def test_status_offers_the_start(archive, conn, net, model, card, says):
    net.model, net.card = model, card
    run(conn)
    part = next(p for p in readiness.parts(conn, _cfg(), {"kind": "none"}) if p["key"] == "meaning")
    assert (part["state"], part["href"]) == ("unset", "/settings/models#embeddings") and says in part["text"]


def test_the_dashboards_cant_read_it(conn):
    assert not one(conn, "SELECT has_table_privilege('grafana_ro', 'passage_vectors', 'SELECT, INSERT, UPDATE, DELETE')")


def test_the_backup_leaves_it_out():
    from pathlib import Path
    left_out = re.search(r"^LEFT_OUT=\((.*?)\)", (Path(pv.__file__).parents[1] / "postgres" / "backup.sh").read_text(), re.M)[1]
    assert "passage_vectors" in left_out.split()
