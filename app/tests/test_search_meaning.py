"""The search by meaning (#295): what it finds and what it must not, its way through the worker, and its part of the page. The search
model is a made-up one that knows a few words by their subject (means). Invented chats only. Needs DATABASE_URL (see conftest.py)."""
import logging
import re
import threading
import time
import uuid

import httpx
import pytest

from test_models_on_your_network import AWAY, HOME, wire  # noqa: F401
from test_passage_vectors import SECOND, net, one, passages, run, stored  # noqa: F401
from test_cov_llm_jobs import _cfg, needs_db
from test_search import client, flat, signed_in, talks  # noqa: F401  (fixtures)

from tealeaves import chats, db, embedding, jobs, models, passage_vectors as pv, people_actions, search, search_asks, search_index as si, worker
from tealeaves import llm as llm_mod
from tealeaves.privacy import forget

pytestmark = [needs_db, pytest.mark.real_reader_place]

SUBJECTS = [("film", "movie", "cinema"), ("dentist", "tooth"), ("kayak", "paddle"), ("anything",)]


def means(text: str) -> list[float]:
    """A direction for each subject that is in the text, the stronger the more words there are of it."""
    out = [-0.1] * 1024
    for n, words in enumerate(SUBJECTS, 1):
        if many := sum(w in text for w in words):
            out[64 * n:64 * n + 64] = [float(many)] * 64
    return out


def answer(texts):
    return httpx.Response(200, json={"data": [{"index": i, "embedding": means(t)} for i, t in enumerate(texts)]})


@pytest.fixture()
def model(net):  # noqa: F811
    net.meets = answer
    return net


def index(conn):
    """The index by meaning as it is once the worker is done."""
    for _ in range(20):
        if not run(conn)["embedded"]:
            return
    raise AssertionError("it goes on")


def close(conn, typed, person=None, **kw):
    conn.rollback()
    found = search.close(conn, means(typed), embedding.current(conn), person, **kw)
    conn.rollback()
    return {name: [c.best for c in them] for name, them in found.items()}


@pytest.fixture()
def film(talks, conn, model):  # noqa: F811
    """Ada wrote of a movie, and nobody of a film."""
    mid, = talks.talk(talks.with_ada, "that movie in the old cinema")
    talks.talk(talks.with_ben, "a tooth hurts")
    index(conn)
    return mid


@pytest.fixture()
def working(monkeypatch):
    """The worker's thread for it, at work."""
    monkeypatch.setattr(search_asks, "IDLE", 0.1)
    monkeypatch.setattr(search_asks, "AGAIN", 0.1)
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    stop = threading.Event()
    thread = threading.Thread(target=search_asks.watch, args=(stop,))
    thread.start()
    yield thread
    stop.set()
    thread.join(20)


def asks(conn) -> int:
    conn.rollback()
    return one(conn, "SELECT count(*) FROM search_asks")


def given(page) -> str | None:
    """The ask that a page goes on waiting for."""
    return (re.findall(r'data-ask="([^"]*)"', page.text) or [None])[0]


def later(web, page, **more):
    shown = ",".join(re.findall(r'data-conversation="(\d+)"', page.text))
    return web.post("/search/meaning", data={"ask": given(page) or "", "shown": shown, **more})


def until(there, seconds=10):
    end = time.monotonic() + seconds
    while not (got := there()):
        assert time.monotonic() < end
        time.sleep(0.02)
    return got


# ---------------------------------------------------------------- the text and the closeness

def test_what_is_said_in_five_conversations_isnt_read(talks, conn, model):  # noqa: F811
    for n in range(5):
        talks.talk(talks.with_ada, "Haha OK" if n % 2 else "haha ok", f"kayak {n}")
        if n < 4:
            talks.talk(talks.with_ben, "only four times", f"paddle {n}")
    index(conn)
    sent = "\n".join(model.asked)
    assert "kayak 4" in sent and "haha ok" not in sent.lower() and sent.count("only four times") == 4


def test_nor_does_a_chat_that_is_kept_out_count_as_four_more(talks, conn, model):  # noqa: F811
    for n in range(4):
        talks.talk(talks.with_ben, "see you there")
        talks.talk(talks.with_ada, "see you there")
    chats.keep_out(conn, talks.with_ben)
    conn.commit()
    si.build(conn)
    assert pv.repeated(conn, ["see you there"]) == set()
    conn.execute("UPDATE chats SET excluded = false, skipped_reason = NULL")
    assert pv.repeated(conn, ["see you there", "See You there", "x" * 81, ""]) == {"see you there", "See You there"}


def test_said_very_often_it_is_looked_up_in_part(talks, conn, monkeypatch):  # noqa: F811
    for n in range(6):
        talks.talk(talks.with_ada, "ok")
    monkeypatch.setattr(pv, "LOOKED", 4)
    assert pv.repeated(conn, ["ok"]) == set()
    monkeypatch.setattr(pv, "LOOKED", 5)
    assert pv.repeated(conn, ["ok"]) == {"ok"}


def test_a_passage_of_nothing_else_is_done_without_a_vector(talks, conn, model):  # noqa: F811
    for _ in range(5):
        talks.talk(talks.with_ada, "haha ok")
    index(conn)
    assert one(conn, "SELECT count(*) FROM passage_vectors WHERE vector IS NULL AND bits IS NULL AND closeness IS NULL") == 5
    assert stored(conn) == passages(conn) - 5
    now = pv.state(conn, _cfg())
    assert now["done"] == now["total"] and not now["asks"]
    model.asked.clear()
    assert run(conn) == {"embedded": 0} and not model.asked


def test_the_closeness_is_the_mean_of_the_five_nearest_ordinary_questions(talks, conn, model):  # noqa: F811
    talks.talk(talks.with_ada, "kayak")
    conn.commit()
    resolved = embedding.resolve(conn, llm_mod.LLM(_cfg(), conn))
    likeness = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4]

    def at(cosine):
        return [cosine, (1 - cosine ** 2) ** 0.5] + [0.0] * 1022
    pv.store_ordinary(conn, resolved, [at(x) for x in likeness] + [at(0.0)] * 14)
    pid = one(conn, "SELECT min(id) FROM passages")
    pv._store(conn, resolved, {pid: [2.0] + [0.0] * 1023})
    assert one(conn, "SELECT closeness FROM passage_vectors WHERE passage_id = %s", pid) == pytest.approx(0.7, abs=0.001)


def test_the_ordinary_questions_are_asked_once_for_each_model(talks, conn, model):  # noqa: F811
    asked = lambda: sum(body.count(pv.ORDINARY[0]) for _, _, body in model.sent)  # noqa: E731
    index(conn)
    talks.talk(talks.with_ada, "kayak")
    index(conn)
    assert asked() == 1 and len(pv.ORDINARY) == 20 == one(conn, "SELECT count(*) FROM ordinary_questions")
    model.model = SECOND
    index(conn)
    assert asked() == 2 and one(conn, "SELECT count(DISTINCT embedding_model_id) FROM ordinary_questions") == 2


def test_a_vector_of_zeros_counts_as_none(talks, conn, model):  # noqa: F811
    talks.talk(talks.with_ada, "zero")
    model.meets = lambda texts: httpx.Response(200, json={"data": [
        {"index": i, "embedding": [0.0] * 1024 if t == "zero" else means(t)} for i, t in enumerate(texts)]})
    index(conn)
    assert stored(conn) == passages(conn) - 1


def test_a_line_is_looked_up_once_in_a_part_and_the_messages_each_time(talks, conn, model, monkeypatch):  # noqa: F811
    for n in range(6):
        talks.talk(talks.with_ada, "see you", f"about {n}")
    gone, = talks.talk(talks.with_ben, "only here")
    conn.commit()
    monkeypatch.setattr(pv, "BATCH", 2)
    asked, real = [], pv.repeated
    monkeypatch.setattr(pv, "repeated", lambda c, bodies: (asked.extend(bodies), real(c, bodies))[1])

    def deletes(texts):
        with db.tx() as c:
            c.execute("UPDATE messages SET body = 'another text' WHERE id = %s", (gone,))
    model.meets = lambda texts: deletes(texts) or answer(texts)
    order = pv._missing
    monkeypatch.setattr(pv, "_missing", lambda c, model, n: sorted(order(c, model, n)))  # that one last
    run(conn)
    assert asked.count("see you") == 1 and len(asked) == len(set(asked))
    sent = "\n".join(model.asked)
    assert "see you" not in sent and "about 5" in sent and "only here" not in sent  # its text changed since, and it waits for the index of words


# ---------------------------------------------------------------- what is found

def test_a_match_by_meaning_alone(film, talks, conn):  # noqa: F811
    assert talks.fitting("film") == [] and close(conn, "film")["others"][0] == film
    assert len(close(conn, "film")["others"]) > 1  # there is always something: that is why it is never said to fit


def test_one_that_is_close_to_anything_comes_after(talks, conn, model):  # noqa: F811
    vague, = talks.talk(talks.with_ada, "movie and anything")
    exact, = talks.talk(talks.with_ben, "movie at home with a tooth")
    conn.commit()
    found = embedding.resolve(conn, llm_mod.LLM(_cfg(), conn))
    pv.store_ordinary(conn, found, [means("anything")] * 20)
    index(conn)
    assert close(conn, "film")["others"][:2] == [exact, vague]
    conn.execute("UPDATE passage_vectors SET closeness = 0 WHERE closeness IS NOT NULL")
    conn.commit()
    assert set(close(conn, "film")["others"][:2]) == {exact, vague}


def test_the_lists_are_short_and_leave_out_what_is_shown(talks, conn, model):  # noqa: F811
    for n in range(12):
        talks.talk(talks.with_ada, f"movie {n}")
        talks.talk(talks.with_ben, f"cinema {n}")
    index(conn)
    found = close(conn, "film", talks.ada)
    of = lambda ids: {c for (c,) in conn.execute("SELECT DISTINCT chat_id FROM messages WHERE id = ANY(%s)", (ids,))}  # noqa: E731
    assert len(found["theirs"]) == len(found["others"]) == 5 and talks.with_ada in of(found["theirs"]) and talks.with_ada not in of(found["others"])
    shown = [i for (i,) in conn.execute("SELECT id FROM sessions WHERE first_message_id = ANY(%s)", (found["theirs"],))]
    assert not set(close(conn, "film", talks.ada, without=shown)["theirs"]) & set(found["theirs"])


def test_someone_chosen_isnt_hidden_by_what_is_closer_elsewhere(talks, conn, model, monkeypatch):  # noqa: F811
    hers, = talks.talk(talks.with_ada, "a movie with a tooth")
    for n in range(12):
        talks.talk(talks.with_ben, f"movie {n}")
    index(conn)
    monkeypatch.setattr(search, "CANDIDATES", 10)
    assert hers in close(conn, "film", talks.ada)["theirs"]


@pytest.mark.parametrize("does", [lambda t: people_actions.act(t.conn, "exclude", [t.ada]), lambda t: chats.keep_out(t.conn, t.with_ada),
                                  lambda t: forget.forget(t.conn, t.ada), lambda t: chats.delete(t.conn, t.with_ada),
                                  lambda t: t.conn.execute("UPDATE chats SET skipped_reason = 'too large' WHERE id = %s", (t.with_ada,))])
def test_what_is_kept_out_or_gone_isnt_found(film, talks, conn, does):  # noqa: F811
    does(talks)
    conn.commit()
    assert film not in close(conn, "film")["others"]


def test_nor_what_is_kept_out_between_the_closest_and_their_messages(film, talks, conn, monkeypatch):  # noqa: F811
    reads = search._messages

    def and_out(of, c, ids):
        with db.tx() as other:
            chats.keep_out(other, talks.with_ada)
        return reads(of, c, ids)
    monkeypatch.setattr(search, "_messages", and_out)
    assert film not in close(conn, "film")["others"]


def test_in_a_group_nothing_of_someone_kept_out_is_shown(talks, conn, model):  # noqa: F811
    talks.talk(talks.group, (talks.ada, "the movie"), (talks.ben, "which cinema"))
    index(conn)
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    si.build(conn)
    index(conn)
    conn.commit()
    found = search.close(conn, means("film"), embedding.current(conn))["others"]
    said = [m.parts[0][0] for c in found for m in c.messages]
    assert "which cinema" in said and "the movie" not in said and "Ada Example" not in {m.who for c in found for m in c.messages}


def test_the_vectors_of_another_model_arent_used(film, conn):
    other = conn.execute("INSERT INTO embedding_models (name) VALUES ('another') RETURNING id").fetchone()[0]
    conn.commit()
    assert search.close(conn, means("film"), other) == {"others": []}


def test_the_messages_that_are_shown_say_something(talks, conn, model):  # noqa: F811
    for _ in range(5):
        talks.talk(talks.with_ben, "this is what everyone says all the time")
    ids = talks.talk(talks.with_ada, "this is what everyone says all the time", "movie", "a long movie", "the movie and the cinema", "and " * 100)
    index(conn)
    conn.commit()
    c = next(c for c in search.close(conn, means("film"), embedding.current(conn))["others"] if c.best in ids)
    assert [m.id for m in c.messages] == [ids[2], ids[3], ids[4]] and c.best == ids[4] and not c.fits
    assert c.messages[-1].parts == [(("and " * 100)[:search.CUT] + "\u2026", False)]


def test_it_stops_in_time(film, conn):
    with pytest.raises(search.TooLong):
        search.close(conn, means("film"), embedding.current(conn), began=time.monotonic() - search.SECONDS)
    assert one(conn, "SELECT current_setting('work_mem')") != "16MB"


# ---------------------------------------------------------------- the way through the worker

def test_the_notification_holds_only_an_id(film, conn, working, monkeypatch):
    with db.connect(autocommit=True) as listens:
        listens.execute(f"LISTEN {search_asks.CHANNEL}")
        made = search_asks.ask("a film", 7)
        heard, = listens.notifies(timeout=5, stop_after=1)
    assert heard.payload == made and str(uuid.UUID(made)) == made


def test_the_words_go_with_the_answer_and_the_row_once_it_is_read(film, conn, working):
    made = search_asks.ask("a film", 7)
    until(lambda: one(conn, "SELECT answered_at IS NOT NULL FROM search_asks") or conn.rollback())
    assert conn.execute("SELECT typed, vector IS NOT NULL FROM search_asks").fetchone() == (None, True)
    conn.rollback()
    model_id, vector = search_asks.wait(made, 7, time.monotonic() + 5)
    assert model_id == embedding.current(conn) and vector == pytest.approx(means("a film"), abs=0.001) and asks(conn) == 0
    assert search_asks.wait(made, 7, time.monotonic() + 5) is search_asks.GONE


@pytest.mark.parametrize("typed", ['"a film"', 'old "a film"', "?! …", ""])
def test_a_phrase_or_no_word_asks_nothing(film, conn, typed, signed_in, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    monkeypatch.setattr(search_asks, "WAIT", 0)
    web = signed_in()
    assert not given(web.post("/search", data={"q": typed})) and asks(conn) == 0
    assert given(web.post("/search", data={"q": "film"})) and asks(conn) == 1
    conn.execute("DELETE FROM search_asks")
    conn.commit()
    assert search_asks.ask("a \x00film\ud800", 7) and one(conn, "SELECT typed FROM search_asks") == "a film"


def test_nor_where_nobody_could_answer(film, conn, monkeypatch):
    assert search_asks.ask("a film", 7) is None  # no worker
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    assert search_asks.ask("a film", 7)
    with monkeypatch.context() as m:
        m.setattr(models, "has_search", lambda conn, c: False)
        assert search_asks.ask("a film", 7) is None
    conn.execute("DELETE FROM passage_vectors WHERE bits IS NOT NULL")
    conn.commit()
    assert search_asks.ask("a film", 7) is None and asks(conn) == 1


def test_two_at_once_get_their_own(film, conn, working, model):
    def slow(texts):
        time.sleep(0.05)
        return answer(texts)
    model.meets = slow
    typed = {"film": 1, "dentist": 2, "kayak": 1}
    made = {t: search_asks.ask(t, account) for t, account in typed.items()}
    got = {t: search_asks.wait(made[t], typed[t], time.monotonic() + 10) for t in reversed(typed)}
    assert all(vector == pytest.approx(means(t), abs=0.001) for t, (_, vector) in got.items())


def test_another_account_gets_nothing_and_takes_nothing(film, conn, working):
    made = search_asks.ask("a film", 7)
    until(lambda: one(conn, "SELECT answered_at IS NOT NULL FROM search_asks") or conn.rollback())
    for other in (8, None):
        assert search_asks.read(conn, made, other) is search_asks.GONE and not search_asks.waits(conn, made, other)
    conn.rollback()
    assert search_asks.read(conn, "nonsense", 7) is search_asks.GONE and not search_asks.waits(conn, "nonsense", 7)
    assert search_asks.read(conn, made, 7)
    conn.commit()


@pytest.mark.parametrize("bad", [httpx.Response(500, json={"error": "can't read: zanzibarian"}), httpx.Response(200, text="zanzibarian"),
                                 httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.0] * 1024}]}),
                                 httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 1023 + [70_000.0]}]}),
                                 httpx.Response(200, json={"data": [{"index": 0, "embedding": [1e-9] * 1024}]}),
                                 httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 7}]}), "outside"])
def test_a_refusal_or_an_error_is_an_answer_without_a_vector_and_keeps_no_word(film, conn, working, model, bad, caplog, monkeypatch):
    connected = []
    real = db.connect
    monkeypatch.setattr(search_asks.db, "connect", lambda **kw: (connected.append(threading.current_thread() is working), real(**kw))[1])
    caplog.set_level(logging.DEBUG)
    if bad == "outside":
        model.at["local-embed"] = AWAY
    else:
        model.meets = lambda texts: bad
    model.asked.clear()
    before = one(conn, "SELECT count(*) FROM jobs")
    made = search_asks.ask("zanzibarian", 7)
    assert search_asks.wait(made, 7, time.monotonic() + 10) is None and asks(conn) == 0
    assert len(model.asked) == (bad != "outside") and working.is_alive()
    time.sleep(0.3)  # longer than AGAIN and IDLE
    # Each ask has one connection of its own (db.tx). Another one would be the thread's, connecting again
    assert sum(connected) <= 1 and len(model.asked) == (bad != "outside")
    assert "zanzibarian" not in "\n".join(logging.Formatter().format(r) for r in caplog.records)
    assert one(conn, "SELECT count(*) FROM jobs") == before
    model.at["local-embed"], model.meets = HOME, answer
    assert search_asks.wait(search_asks.ask("film", 7), 7, time.monotonic() + 10)


def test_it_never_waits_for_the_queue_and_survives_the_database(film, conn, working):
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', 'x', 'running')")
    conn.commit()
    assert search_asks.wait(search_asks.ask("film", 7), 7, time.monotonic() + 10)
    assert conn.execute("""SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
                           WHERE pid <> pg_backend_pid() AND datname = current_database() AND backend_type = 'client backend'""").fetchone()[0]
    conn.commit()
    assert search_asks.wait(search_asks.ask("film", 7), 7, time.monotonic() + 10) and working.is_alive()


def test_the_worker_goes_on_without_the_thread(conn, monkeypatch):
    """One that ends is not among those the worker ends without."""
    ended, looked = threading.Event(), []
    monkeypatch.setattr(search_asks, "watch", lambda stop: ended.set())
    for name in ("loop", "watch_reader", "watch_gateway"):
        monkeypatch.setattr(worker, name, lambda *a, **kw: a[-1].wait() if isinstance(a[-1], threading.Event) else None)
    monkeypatch.setattr(worker.model_download, "watch", lambda stop: stop.wait())

    def looks(lock, state):
        looked.append(ended.wait(5))
        if len(looked) == 3:
            raise KeyboardInterrupt
        return lock
    monkeypatch.setattr(worker, "_keep_lock", looks)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    worker.main()
    assert len(looked) == 3 and ended.is_set()


def test_what_nobody_reads_goes_after_a_minute(film, conn):
    OLD(conn)
    with db.connect(autocommit=True) as c:
        search_asks.answer_all(c)
    assert conn.execute("SELECT typed, answered_at FROM search_asks").fetchall() == [("late", None)]  # which no page waits for any more


def OLD(conn):
    conn.execute("INSERT INTO search_asks (typed, asked_at) VALUES ('old', now() - interval '56 seconds'), ('late', now() - interval '40 seconds')")
    conn.commit()


def typed(conn) -> list[str]:
    conn.rollback()
    return [t for (t,) in conn.execute("SELECT typed FROM search_asks ORDER BY asked_at")]


def test_a_search_deletes_old_ones_too_while_no_worker_runs(film, conn):
    OLD(conn)
    assert search_asks.ask("a film", 7) is None and typed(conn) == ["late"]


def test_the_web_app_deletes_each_in_its_time_without_a_worker_or_another_search(film, conn, monkeypatch):
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)  # one that is stuck
    monkeypatch.setattr(search_asks, "_clears", threading.Lock())  # the thread of another test can still wait
    monkeypatch.setattr(search_asks, "KEPT", 0.5)
    assert search_asks.ask("a film", 7) and asks(conn) == 1
    until(lambda: asks(conn) == 0, 3)
    until(lambda: not search_asks._clears.locked())  # and the thread ends
    monkeypatch.setattr(search_asks, "KEPT", 55)
    OLD(conn)
    conn.execute("DELETE FROM search_asks WHERE typed = 'late'")
    conn.commit()
    search_asks.clear_in_time()  # as the web app starts
    until(lambda: asks(conn) == 0, 3)


def test_the_web_app_looks_as_it_starts(monkeypatch):
    from tealeaves.api import app
    began = []
    monkeypatch.setattr(app.db, "migrate", lambda: None)
    monkeypatch.setattr(app.search_asks, "clear_in_time", lambda: began.append(1))
    app.startup()
    assert began == [1]


def test_one_that_waited_behind_a_slow_one_is_looked_at_again(film, conn, model):
    """Neither asked once no page waits for it, nor there any longer than it may be."""
    for name in ("first", "second", "third"):
        conn.execute("INSERT INTO search_asks (typed, asked_at) VALUES (%s, now())", (name,))
        conn.commit()

    def slow(texts):  # as long as this, for the two behind it
        with db.tx() as c:
            c.execute("UPDATE search_asks SET asked_at = now() - CASE typed WHEN 'second' THEN interval '56 seconds' ELSE interval '31 seconds' END WHERE typed <> 'first'")
        return answer(texts)
    model.meets = slow
    model.asked.clear()
    with db.connect(autocommit=True) as c:
        search_asks.answer_all(c)
    assert model.asked == ["first"]
    assert conn.execute("SELECT typed, vector IS NOT NULL FROM search_asks ORDER BY asked_at").fetchall() == [(None, False), (None, True)]


def test_an_answer_that_comes_too_late_isnt_written(film, conn, model):
    conn.execute("INSERT INTO search_asks (typed) VALUES ('slow')")
    conn.commit()
    written = []

    def slow(texts):
        with db.tx() as c:
            c.execute("UPDATE search_asks SET asked_at = now() - interval '56 seconds'")
        return answer(texts)
    model.meets = slow

    class Seen:
        def __init__(self, c):
            self.c = c

        def execute(self, q, *a):
            r = self.c.execute(q, *a)
            if q.startswith("UPDATE"):
                written.append(r.rowcount)
            return r
    with db.connect(autocommit=True) as c:
        search_asks.answer_all(Seen(c))
    assert written == [0] and asks(conn) == 0


def test_signing_out_takes_the_accounts_own(film, conn, signed_in):  # noqa: F811
    web = signed_in()
    me = one(conn, "SELECT min(id) FROM accounts")
    conn.execute("INSERT INTO search_asks (typed, account_id) VALUES ('mine', %s), ('theirs', %s)", (me, me + 1000))
    conn.commit()
    web.post("/sign-out", follow_redirects=False)
    assert typed(conn) == ["theirs"]


@pytest.mark.parametrize("does", [lambda t: forget.forget(t.conn, t.ben), lambda t: chats.delete(t.conn, t.with_ben)])
def test_forget_and_delete_clear_them_in_their_transaction(film, talks, conn, does, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    assert search_asks.ask("a film", 7)
    does(talks)
    with db.connect() as other:
        assert one(other, "SELECT count(*) FROM search_asks") == 1
    assert search_asks.ask("another film", 7) is None  # not while it runs
    conn.commit()
    assert asks(conn) == 0


def test_one_that_a_forget_took_while_the_model_read_it_stays_gone(film, talks, conn, working, model):  # noqa: F811
    def meets(texts):
        with db.tx() as c:
            forget.forget(c, talks.ben)
        return answer(texts)
    model.meets = meets
    assert search_asks.wait(search_asks.ask("film", 7), 7, time.monotonic() + 10) is search_asks.GONE and asks(conn) == 0


def test_the_dashboards_and_a_role_for_every_table_cant_read_them(conn):
    for table in ("search_asks", "ordinary_questions"):
        assert not one(conn, "SELECT has_table_privilege('grafana_ro', %s, 'SELECT, INSERT, UPDATE, DELETE')", table)
    assert one(conn, "SELECT relpersistence FROM pg_class WHERE relname = 'search_asks'") == "u"


def test_the_backup_leaves_them_out():
    from pathlib import Path
    left_out = re.search(r"^LEFT_OUT=\((.*?)\)", (Path(pv.__file__).parents[1] / "postgres" / "backup.sh").read_text(), re.M)[1]
    assert {"search_asks", "ordinary_questions"} <= set(left_out.split())


# ---------------------------------------------------------------- the page

def test_the_page_has_both_at_once(film, talks, signed_in, conn, working):  # noqa: F811
    words, = talks.talk(talks.with_ben, "the film is out")
    index(conn)
    page = signed_in().post("/search", data={"q": "film"})
    said = flat(page.text)
    assert said.index("the film is out") < said.index("Close in meaning") < said.index("that movie in the old cinema")
    assert said.count("the film is out") == 1 and "closest are" not in said and not given(page) and asks(conn) == 0
    near = page.text[page.text.index('id="close-in-meaning"'):]
    assert f'href="/follow-ups/new?message={film}"' in near and "Read the conversation" in near and "<mark>" not in near


LINE = "The closest your search model found. They may not fit."


@pytest.mark.parametrize("q,says", [("film submarine canal", "Nothing has these words. The closest are:"), ("the big submarine", "These have only some of the words:")])
def test_what_the_words_found_is_the_same_with_it_and_without(film, talks, signed_in, conn, working, model, monkeypatch, q, says):  # noqa: F811
    talks.talk(talks.with_ben, "a submarine movie")
    talks.talk(talks.with_ada, "the big submarine")
    talks.talk(talks.with_ben, "big")
    index(conn)
    web = signed_in()

    def words(page):
        return page.text[page.text.index('<section aria-labelledby="with-anyone"'):].partition("</section>")[0]
    quick = web.post("/search", data={"q": q})
    assert says in flat(quick.text) and flat(quick.text).count(LINE) == 1
    shown = re.findall(r'data-conversation="(\d+)"', quick.text)
    assert len(shown) == len(set(shown)) > words(quick).count("data-conversation") > 0
    with monkeypatch.context() as m:
        m.setattr(search_asks, "WAIT", 0)
        model.meets = lambda texts: time.sleep(0.5) or answer(texts)
        late = web.post("/search", data={"q": q})
        assert given(late) and words(late) == words(quick) and LINE not in late.text
        filled = until(lambda: (r := later(web, late)).status_code == 200 and r)
        assert filled.text.count(LINE) == 1
        assert not set(re.findall(r'data-conversation="(\d+)"', filled.text)) & set(re.findall(r'data-conversation="(\d+)"', late.text))
    conn.execute("DELETE FROM passage_vectors")
    conn.commit()
    without = web.post("/search", data={"q": q})
    assert words(without) == words(quick) and "Close in meaning" not in without.text


OUT = [lambda t, c: people_actions.act(c, "exclude", [t.ada]), lambda t, c: chats.keep_out(c, t.with_ada),
       lambda t, c: forget.forget(c, t.ada), lambda t, c: chats.delete(c, t.with_ada)]


@pytest.mark.parametrize("again", ["", "1"])
@pytest.mark.parametrize("does", OUT)
def test_what_is_kept_out_or_deleted_during_the_wait_isnt_shown(film, talks, signed_in, conn, working, model, does, again):  # noqa: F811
    """Neither by its words nor by its meaning, in a search and in its repeat after Back."""
    talks.talk(talks.with_ada, "a film in Lisbon")
    talks.talk(talks.with_ben, "no film for me")
    index(conn)
    web = signed_in()
    before = web.post("/search", data={"q": "film", "person": str(talks.ada)}).text
    assert "Lisbon" in before and "old cinema" in before

    def meets(texts):
        with db.tx() as c:
            does(talks, c)
        return answer(texts)
    model.meets = meets
    after = web.post("/search", data={"q": "film", "person": str(talks.ada), "again": again})
    assert after.status_code == 200 and "Lisbon" not in after.text and "old cinema" not in after.text
    assert "me" in after.text and not given(after)


@pytest.mark.parametrize("does", OUT)
def test_nor_when_it_is_filled_in_later(film, talks, signed_in, conn, working, model, monkeypatch, does):  # noqa: F811
    monkeypatch.setattr(search_asks, "WAIT", 0)
    web = signed_in()

    def meets(texts):
        time.sleep(0.3)
        with db.tx() as c:
            does(talks, c)
        return answer(texts)
    model.meets = meets
    page = web.post("/search", data={"q": "film"})
    got = until(lambda: (r := later(web, page)).status_code != 202 and r)
    assert given(page) and "old cinema" not in got.text


def test_a_search_that_a_forget_met_isnt_kept(film, talks, signed_in, conn, working, model):  # noqa: F811
    def meets(texts):
        with db.tx() as c:
            forget.forget(c, talks.ada)
        return answer(texts)
    web = signed_in()
    account = str(one(conn, "SELECT min(id) FROM accounts"))
    web.post("/search", data={"q": "film", "account": account})
    conn.rollback()
    assert one(conn, "SELECT count(*) FROM recent_searches") == 1
    conn.rollback()
    model.meets = meets
    web.post("/search", data={"q": "ada", "account": account})
    conn.rollback()
    assert one(conn, "SELECT count(*) FROM recent_searches") == 0


def test_while_it_waits_others_have_the_places_and_the_connections(film, signed_in, conn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)  # which never answers
    monkeypatch.setattr(search_asks, "WAIT", 0.6)
    open_now, real, turned = [0], db.connect, []

    def connect(**kw):
        c = real(**kw)
        open_now[0] += 1
        close = c.close

        def closes():
            open_now[0] -= not c.closed
            close()
        c.close = closes
        return c
    real_turn, sleeps = search.turn, []
    web = signed_in()
    monkeypatch.setattr(db, "connect", connect)
    monkeypatch.setattr(search, "turn", lambda *a: (turned.append(1), real_turn(*a))[1])
    sleep = time.sleep

    class Clock:
        monotonic = staticmethod(time.monotonic)

        @staticmethod
        def sleep(s):
            if threading.current_thread().name != "searches":
                sleeps.append((open_now[0], len(turned)))
            sleep(s)
    monkeypatch.setattr(search_asks, "time", Clock)
    assert given(web.post("/search", data={"q": "film"}))
    assert sleeps and set(sleeps) == {(0, 0)} and turned


def test_only_a_few_wait_at_once_and_the_others_go_straight_on(film, signed_in, conn, working, model, monkeypatch):  # noqa: F811
    """With a model that hangs. One thread of the web app goes with each that waits."""
    go = threading.Event()
    model.meets = lambda texts: go.wait(20) and answer(texts)
    monkeypatch.setattr(search_asks, "WAIT", 15)
    web, first = signed_in(), []
    waits = [threading.Thread(target=lambda: first.append(web.post("/search", data={"q": "film"}))) for _ in range(search_asks.AT_ONCE)]
    for t in waits:
        t.start()
    until(lambda: not search_asks._waiting._value)
    began = time.monotonic()
    page = web.post("/search", data={"q": "film"})
    assert time.monotonic() - began < 5 and given(page) and "Conversations" in page.text and not first
    assert later(web, page).status_code == 202
    go.set()
    for t in waits:
        t.join(20)
    assert len(first) == search_asks.AT_ONCE == 8 and all("Close in meaning" in p.text for p in first)
    filled = until(lambda: (r := later(web, page)).status_code != 202 and r)
    assert filled.status_code == 200 and "Close in meaning" in filled.text and search_asks._waiting._value == 8


@pytest.mark.parametrize("step", ["ask", "wait"])
def test_an_error_there_leaves_the_words(film, talks, signed_in, conn, monkeypatch, caplog, step):  # noqa: F811
    talks.talk(talks.with_ben, "a film")
    monkeypatch.setattr(search_asks, "ask", lambda *a: "x")

    def breaks(*a):
        raise RuntimeError("film")
    monkeypatch.setattr(search_asks, step, breaks)
    page = signed_in().post("/search", data={"q": "film"})
    assert page.status_code == 200 and "<mark>film</mark>" in page.text and not given(page)
    said, = (r.getMessage() for r in caplog.records if "without its meaning" in r.getMessage())
    assert said == "a search went without its meaning: RuntimeError"


def test_with_a_person_there_are_two_lists(film, talks, signed_in, conn, working):  # noqa: F811
    said = flat(signed_in().post("/search", data={"q": "film", "person": str(talks.ada)}).text)
    near = said[said.index("Close in meaning"):]
    assert near.index("With Ada Example:") < near.index("that movie") < near.index("With other people:")


def test_a_phrase_finds_only_itself(film, signed_in, working):  # noqa: F811
    page = signed_in().post("/search", data={"q": '"a film"'})
    assert "Close in meaning" not in page.text and not given(page)


def test_a_slow_model_holds_nothing_up_and_fills_in_later(film, talks, signed_in, conn, working, model, monkeypatch):  # noqa: F811
    words, = talks.talk(talks.with_ben, "the film is out")
    index(conn)
    monkeypatch.setattr(search_asks, "WAIT", 0.3)
    go = threading.Event()

    def slow(texts):
        go.wait(20)
        return answer(texts)
    model.meets = slow
    web, other = signed_in(), signed_in("user")
    began = time.monotonic()
    page = web.post("/search", data={"q": "film"})
    assert time.monotonic() - began < 1.5 and "the film is out" in flat(page.text).replace("  ", " ") and "Close in meaning" not in page.text
    assert later(web, page).status_code == 202
    go.set()
    conn.commit()
    until(lambda: one(conn, "SELECT answered_at IS NOT NULL FROM search_asks") or conn.rollback())
    conn.rollback()
    assert later(other, page).status_code == 204  # not that account's
    answered = later(web, page)
    assert answered.status_code == 200 and answered.headers["cache-control"] == "no-store"
    assert "that movie in the old cinema" in answered.text and "the film is out" not in answered.text and "<html" not in answered.text
    assert asks(conn) == 0 and later(web, page).status_code == 204


def test_someone_kept_out_before_it_is_filled_in_isnt_there(film, talks, signed_in, conn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(search_asks, "WAIT", 0)
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    web = signed_in()
    page = web.post("/search", data={"q": "film", "person": str(talks.ada)})
    with db.connect(autocommit=True) as c:
        search_asks.answer_all(c)
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    answered = later(web, page, person=str(talks.ada))
    assert answered.status_code == 200 and "Ada Example" not in answered.text and "movie" not in answered.text


@pytest.mark.parametrize("bad", ["outside", "broken"])
def test_a_refused_or_broken_model_leaves_the_words_as_they_are(film, talks, signed_in, conn, working, model, bad):  # noqa: F811
    if bad == "outside":
        model.at["local-embed"] = AWAY
    else:
        model.meets = lambda texts: httpx.Response(500, json={"error": "broken"})
    page = signed_in().post("/search", data={"q": "film hello"})
    assert page.status_code == 200 and "Close in meaning" not in page.text and not given(page) and "Conversations" in page.text


def test_when_the_time_is_over_the_words_stand_alone(film, talks, signed_in, working, monkeypatch):  # noqa: F811
    talks.talk(talks.with_ben, "a film")

    def too_long(*a, **kw):
        raise search.TooLong
    monkeypatch.setattr(search, "close", too_long)
    page = signed_in().post("/search", data={"q": "film"})
    assert page.status_code == 200 and "<mark>film</mark>" in page.text and "Close in meaning" not in page.text


def test_while_others_search_it_is_asked_for_again(film, signed_in, conn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(search_asks, "WAIT", 0)
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    web = signed_in()
    page = web.post("/search", data={"q": "film"})
    with db.connect(autocommit=True) as c:
        search_asks.answer_all(c)

    def busy(*a):
        raise search.Busy
    with monkeypatch.context() as m:
        m.setattr(search, "turn", busy)
        assert later(web, page).status_code == 202
    assert later(web, page).status_code == 200


def test_how_far_back_it_looks_while_it_is_being_made(film, talks, signed_in, conn, working, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pv, "_reach", {})
    web = signed_in()
    conn.execute("DELETE FROM passage_vectors WHERE passage_id IN (SELECT id FROM passages WHERE started_at < '2026-06-01')")
    conn.commit()
    first = one(conn, "SELECT min(t.started_at) FROM passages t JOIN passage_vectors v ON v.passage_id = t.id")
    said = flat(web.post("/search", data={"q": "film"}).text)
    assert f"Close in meaning {LINE} Looks back to {first:%-d %b %Y} so far." in said
    # Not for a new message that isn't in it yet, as everything older is
    index(conn)
    assert pv.reach(conn, embedding.current(conn)) == first  # for a minute, as it takes a while with many messages
    pv._reach.clear()
    conn.execute("DELETE FROM passage_vectors WHERE passage_id = (SELECT id FROM passages ORDER BY started_at DESC LIMIT 1)")
    conn.commit()
    assert "so far." not in flat(web.post("/search", data={"q": "film"}).text)


def test_an_install_without_a_search_model_says_so_to_who_can_add_one(talks, signed_in, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "has_search", lambda conn, c: False)
    says = '<a href="/settings/models">Add a search model</a>'
    assert says in signed_in().post("/search", data={"q": "hello"}).text
    assert says not in signed_in("user").post("/search", data={"q": "hello"}).text
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    assert says not in client_again(talks.conn).post("/search", data={"q": "hello"}).text


def client_again(conn):
    from fastapi.testclient import TestClient
    from tealeaves import auth
    from tealeaves.api.app import app
    token = auth.start_session(conn, one(conn, "SELECT min(id) FROM accounts"), "a test")
    conn.commit()
    return TestClient(app, base_url="http://127.0.0.1", cookies={"tl_session": token})
