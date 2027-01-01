"""Another model behind the embedding alias (#390): its vectors are never compared with the earlier model's, for a
question, a job that picks conversations by meaning, or a connected AI client's search, and the index is made again.

The gateway and model server are replaced by what they say; needs DATABASE_URL (see conftest.py).
"""
import json
import os
import threading

import pytest

from conftest import checks_that_run
from test_ask import _axis, _client, _index, _sessions
from test_cov_llm_jobs import _cfg, _ctx, _seed, _summarise, FakeLLM

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
OLD, NEW = ("ollama/bge-m3", "aaaa"), ("openai/another-embedder", None)


class Embedder(FakeLLM):
    """Says which model is behind the alias, and gives every text the first axis, or the vector it is told."""

    def __init__(self, model=OLD, vector=None):
        super().__init__({"ask": lambda user: {"answer": "Lunch at the market.", "refs": ["S1"]}})
        self.model, self.vector, self.asked = model, vector or _axis(0), []

    def embed_identity(self):
        return self.model

    def embed_on_your_network(self):
        pass

    def embed(self, texts):
        self.asked += texts
        return [self.vector for _ in texts]


@pytest.fixture
def chat(conn):
    from tealeaves.analysis import retrieval
    retrieval._query_cache.clear()
    chat_id, pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id, pid, _sessions(conn, chat_id)


def _models(conn):
    return dict(conn.execute("""SELECT e.ref_id, m.name FROM embeddings e
                                LEFT JOIN embedding_models m ON m.id = e.embedding_model_id""").fetchall())


def _waiting(conn):
    return conn.execute("SELECT priority FROM jobs WHERE type = 'embed_sessions' AND status = 'pending'").fetchall()


# ---------------------------------------------------------------- what the gateway and the model server say

def test_the_model_behind_an_alias_and_its_revision():
    from tealeaves.runs import model_behind
    routes = [{"alias": "local-embed", "model": "ollama/bge-m3"}, {"alias": "local-reader", "model": "ollama/other"}]
    served = {"kind": "ollama", "models": {"bge-m3:latest": "790764642607", "other:latest": "ffff"}}
    assert model_behind(routes, served, "local-embed") == ("ollama/bge-m3", "790764642607")
    assert model_behind(routes, None, "local-embed") == ("ollama/bge-m3", None)      # the server didn't answer
    assert model_behind(None, served, "local-embed") == (None, None)                 # the gateway doesn't say
    assert model_behind(routes[1:], served, "local-embed") == (None, None)           # nor when its list lacks the alias
    two = routes + [{"alias": "local-embed", "model": "openai/second"}]              # one alias over two servers
    assert model_behind(two, None, "local-embed")[0] == "ollama/bge-m3 and openai/second"
    # Another server names its weights in fields; its settings, such as the context size, aren't part of a revision.
    routes = [{"alias": "local-embed", "model": "openai/embedder"}]
    said = {"preset": {"hf-repo": "org/embedder", "ctx-size": "8192"}, "context_length": 8192}
    first = model_behind(routes, {"models": {"embedder": said}}, "local-embed")[1]
    said = {"preset": {"hf-repo": "org/embedder", "ctx-size": "512"}, "context_length": 512, "meta": {"size": 1}}
    assert first and model_behind(routes, {"models": {"embedder": said}}, "local-embed")[1] == first
    meta = {"meta": {"n_params": 5, "size": 9, "n_ctx_train": 512}}
    assert model_behind(routes, {"models": {"served": meta}}, "local-embed", "served")[1] not in (None, first)
    for odd in ({}, {"meta": "text", "preset": ["x"]}, None):
        assert model_behind(routes, {"models": {"embedder": odd}}, "local-embed") == ("openai/embedder", None)


def test_the_client_tells_a_gateway_that_is_down_from_one_that_doesnt_say(monkeypatch):
    import httpx
    from tealeaves import runs
    from tealeaves.llm import LLM, ModelServerDown
    request = httpx.Request("GET", "http://gateway/model/info")
    monkeypatch.setattr(runs, "model_server_models", lambda c: {"models": {"bge-m3:latest": "abc", "mine": "def"}})
    monkeypatch.setattr(runs, "read_routes", lambda c, timeout: [{"alias": "local-embed", "model": "ollama/bge-m3"}])
    assert LLM(_cfg()).embed_identity() == ("ollama/bge-m3", "abc")
    assert LLM(_cfg(llm__model_server__ids={"local-embed": "mine"})).embed_identity() == ("ollama/bge-m3", "def")

    def answers(error):
        def read(c, timeout):
            raise error
        monkeypatch.setattr(runs, "read_routes", read)
        return LLM(_cfg()).embed_identity()
    refused = httpx.HTTPStatusError("no", request=request, response=httpx.Response(403, request=request))
    assert answers(refused) == answers(ValueError("a web page")) == answers(httpx.ReadTimeout("slow")) == (None, None)
    broken = httpx.HTTPStatusError("no", request=request, response=httpx.Response(502, request=request))
    assert answers(broken) == (None, None)   # the embedding call shows whether it is down
    with pytest.raises(ModelServerDown):
        answers(httpx.ConnectError("refused"))
    monkeypatch.undo()
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, json=["x"], request=request))
    assert LLM(_cfg(llm__model_server__kind="other")).embed_identity() == (None, None)
    listed = {"data": [{"model_name": "local-embed", "litellm_params": {"model": "ollama/bge-m3"}}]}
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, json=listed, request=request))
    assert LLM(_cfg(llm__model_server__kind="other")).embed_identity() == ("ollama/bge-m3", None)


def test_a_slow_list_of_models_is_waited_for_and_then_not_as_long_again(monkeypatch):
    import httpx
    from tealeaves import llm
    waited = []

    def slow(url, headers, timeout, **way):
        waited.append(timeout)
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(httpx, "get", slow)
    client = llm.LLM(_cfg())
    assert client.embed_identity() == client.embed_identity() == (None, None)
    assert waited == [llm.ROUTES_TIMEOUT, llm.ROUTES_AGAIN_TIMEOUT] and waited[0] > 3


# ---------------------------------------------------------------- after a change of model

@needs_db
def test_no_old_vector_or_cached_query_is_used_after_the_model_changes(conn, chat, monkeypatch):
    """The issue's own test: the alias keeps its name while the model behind it changes."""
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs, retrieval
    _chat_id, _pid, sids = chat
    old = Embedder()
    llm_jobs.job_embed_sessions(_ctx(conn, llm=old), {})
    sessions = [(s, None) for s in sids]
    assert retrieval.choose(conn, old, "person_labels", sessions, 3)[1]["by_match"] == 1
    asked = len(old.asked)
    retrieval.choose(conn, old, "person_labels", sessions, 3)
    assert len(old.asked) == asked   # the query's vector was kept
    assert _waiting(conn) == []

    new = Embedder(NEW, vector=_axis(6))
    assert retrieval.choose(conn, new, "person_labels", sessions, 3)[1]["by_match"] == 0
    assert new.asked == [retrieval.QUERIES["person_labels"]]   # asked of the new model, not taken from the old one's
    assert _waiting(conn) == [(55,)]   # and the index is made again without an import or a restart
    qid = ask.ask(conn, "lunch")
    monkeypatch.setattr(llm_jobs, "ASK_INDEXES", 0)   # the summaries that a question doesn't index itself (#429)
    llm_jobs.job_ask(_ctx(conn, llm=new), {"question_id": qid})
    q = ask.get(conn, qid)
    assert q["read"] == [] and q["fit"] == {"closest": 0, "read": 0, "not_indexed": 4}
    conn.commit()
    client = _client()
    answer = client.get(f"/ask/{qid}").text
    assert "Nothing was read." in answer and "Widen the dates" not in answer and "Ask again once they are." in answer
    with monkeypatch.context() as m:   # indexing off: no page says that it is under way
        m.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")
        page, answer = client.get("/ask").text, client.get(f"/ask/{qid}").text
        assert "Indexing is off" in page and "being indexed again" not in page
        assert "Indexing is off" in answer and "Ask again once" not in answer
    page = " ".join(client.get("/ask").text.split())
    assert "0 of 4 summarised conversations can be searched so far. The embedding model changed" in page
    assert "4 summarised conversations that this question allows weren't indexed yet" in client.get(f"/ask/{qid}").text

    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=new), {}) == {"embedded": 4}
    assert set(_models(conn).values()) == {NEW[0]}
    assert retrieval.choose(conn, new, "person_labels", sessions, 3)[1]["by_match"] == 1
    qid = ask.ask(conn, "lunch")
    llm_jobs.job_ask(_ctx(conn, llm=new), {"question_id": qid})
    assert len(ask.get(conn, qid)["read"]) == 4 and ask.get(conn, qid)["fit"]["not_indexed"] == 0
    conn.commit()
    assert "embedding model changed" not in client.get("/ask").text


@needs_db
def test_many_nearer_vectors_of_the_old_model_dont_crowd_out_the_new_ones(conn, chat, tmp_path, monkeypatch):
    """The vector index picks its nearest few dozen before any filter applies. While the index is made again, those can
    all be the old model's, and the search would come back empty."""
    from cryptography.fernet import Fernet
    from tealeaves import db, embedding
    from tealeaves.analysis import llm_jobs, retrieval
    from tealeaves.mcp_server import server
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    _chat_id, _pid, sids = chat
    old, new = embedding.resolve(conn, Embedder()), Embedder(NEW, vector=_axis(0, lean=1.0))
    llm_jobs.job_embed_sessions(_ctx(conn, llm=new), {})
    for n in range(150):
        conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector, embedding_model_id)
                        VALUES ('session', %s, 'local-embed', %s::vector, %s)""", (9000 + n, json.dumps(_axis(0, n / 1e6)), old))
    conn.commit()
    new.vector, new.http = _axis(0), type("Http", (), {"close": lambda self: None})()   # a question as near as can be to the old ones
    planner = {"enable_seqscan": "off", "enable_sort": "off", "enable_bitmapscan": "off"}   # as with a large table
    monkeypatch.setenv("PGOPTIONS", " ".join(f"-c {k}={v}" for k, v in planner.items()))
    with db.connect() as own:
        assert "embeddings_hnsw" in str(own.execute(
            "EXPLAIN SELECT id FROM embeddings ORDER BY vector <=> %s::vector LIMIT 5", (json.dumps(_axis(0)),)).fetchall())
        assert retrieval.choose(own, new, "person_labels", [(s, None) for s in sids], 3)[1]["by_match"] == 1
    checks_that_run(monkeypatch)
    monkeypatch.setattr("tealeaves.llm.LLM", lambda c, conn=None: new)
    monkeypatch.setattr(server, "_gate", lambda conn, c, most: None)
    assert server.search(query="lunch")["total"] == 4


@needs_db
def test_another_alias_never_gets_the_recorded_model_of_the_one_before(conn, chat, monkeypatch):
    """analysis.models.embed names another alias, and the gateway doesn't say which model that is."""
    from tealeaves import ask, embedding
    from tealeaves.analysis import llm_jobs, retrieval
    _chat_id, _pid, sids = chat
    sessions = [(s, None) for s in sids]
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    first = embedding.current(conn)
    retrieval.choose(conn, Embedder(), "person_labels", sessions, 3)
    other = _real(monkeypatch, (401, b"{}"))
    other.embed_alias = "my-embed"
    monkeypatch.setenv("TEALEAVES__ANALYSIS__MODELS__EMBED", "my-embed")
    assert retrieval.choose(conn, other, "person_labels", sessions, 3)[1]["by_match"] == 0
    assert other.asked == [retrieval.QUERIES["person_labels"]]   # its own vector, not the cached one
    now = embedding.current(conn)
    assert now != first and embedding.name(conn, now) == "my-embed" and _waiting(conn) == [(55,)]
    assert embedding.being_replaced(conn, "my-embed")
    # A job that began before the change carries on, and doesn't make the model of its alias the current one again.
    assert embedding.vectors(conn, Embedder(), ["x"])[0] == first and embedding.current(conn) == now
    # Two aliases for one model share the record, and still not the query's vector.
    same = Embedder(OLD)
    same.embed_alias = "another-name"
    monkeypatch.setenv("TEALEAVES__ANALYSIS__MODELS__EMBED", "another-name")
    assert embedding.resolve(conn, same) == first == embedding.current(conn)
    retrieval.choose(conn, same, "person_labels", sessions, 3)
    assert same.asked == [retrieval.QUERIES["person_labels"]]
    same.embed_identity = lambda: (None, None)
    assert embedding.resolve(conn, same) == first
    # An answer's page counts a summary as indexed under the alias in use only.
    summaries = [r[0] for r in conn.execute("SELECT id FROM findings WHERE kind = 'summary' ORDER BY id")]
    assert ask.outdated(conn, "local-embed", sids, summaries[:1]) == (3, 0)
    assert ask.outdated(conn, "another-name", sids, summaries[:1]) == (3, 3)
    assert embedding.being_replaced(conn, "another-name")
    llm_jobs.job_embed_sessions(_ctx(conn, llm=same), {})
    assert not embedding.being_replaced(conn, "another-name")


@needs_db
def test_an_indexing_with_nothing_to_do_doesnt_say_that_the_model_server_is_back(conn, monkeypatch):
    from tealeaves import health, jobs, worker
    said = []
    monkeypatch.setattr(health, "mark_ok", lambda conn, *models: said.append("up"))
    for left, up in ((0, []), (2, ["up"])):
        jobs.enqueue(conn, "embed_sessions", {})
        conn.commit()

        def run(_conn, _c, llm, *_a, left=left, **_k):
            llm.answered |= {llm.embed_alias} if left else set()
            return {"embedded": left}

        monkeypatch.setattr(worker, "run_job", run)
        worker.loop("gpu", threading.Event(), once=True)
        assert said == up


@needs_db
def test_an_index_made_in_part_searches_only_the_new_part(conn, chat, monkeypatch):
    from tealeaves import ask, embedding
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "ASK_INDEXES", 0)
    _chat_id, _pid, sids = chat
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    new = embedding.resolve(conn, Embedder(NEW))
    conn.execute("UPDATE embeddings SET embedding_model_id = %s WHERE ref_id = ANY(%s)", (new, sids[:2]))
    conn.commit()
    assert ask.coverage(conn, "local-embed") == (2, 4, 0) and embedding.being_replaced(conn, "local-embed")
    qid = ask.ask(conn, "lunch")
    llm_jobs.job_ask(_ctx(conn, llm=Embedder(NEW)), {"question_id": qid})
    assert set(ask.get(conn, qid)["read"]) == set(sids[:2]) and ask.get(conn, qid)["fit"]["not_indexed"] == 2


@needs_db
def test_a_new_revision_of_the_same_model_is_another_model_and_a_missed_one_isnt(conn, chat):
    from tealeaves import embedding
    first = embedding.resolve(conn, Embedder(("ollama/bge-m3", None)))
    assert embedding.resolve(conn, Embedder(OLD)) == first          # the revision is learnt
    assert embedding.resolve(conn, Embedder(("ollama/bge-m3", None))) == first   # the server was busy
    second = embedding.resolve(conn, Embedder(("ollama/bge-m3", "bbbb")))
    assert second != first and embedding.current(conn) == second
    assert embedding.resolve(conn, Embedder(OLD)) == first and embedding.current(conn) == first   # and back again
    assert conn.execute("SELECT name, revision FROM embedding_models ORDER BY id").fetchall() == [
        ("ollama/bge-m3", "aaaa"), ("ollama/bge-m3", "bbbb")]


@needs_db
def test_vectors_made_while_the_model_changes_are_dropped(conn, chat):
    from tealeaves import embedding
    from tealeaves.llm import LLMError

    class Switching(Embedder):
        def embed(self, texts):
            self.model = self.then.pop(0) if self.then else self.model
            return super().embed(texts)
    llm = Switching()
    llm.then = []
    embedding.resolve(conn, llm)
    llm.then = [NEW]
    model, _vecs = embedding.vectors(conn, llm, ["x"])
    assert embedding.name(conn, model) == NEW[0] and llm.asked == ["x", "x"]
    llm.then = [OLD, NEW, OLD]
    with pytest.raises(LLMError, match="kept changing"):
        embedding.vectors(conn, llm, ["x"])


@needs_db
def test_a_model_with_another_number_of_dimensions_is_refused_before_anything_is_stored(conn, chat):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    before = conn.execute("SELECT id, embedding_model_id, created_at FROM embeddings ORDER BY id").fetchall()
    with pytest.raises(LLMError, match="another-embedder gives 768 numbers .* needs 1,024"):
        llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder(NEW, vector=[0.1] * 768)), {})
    conn.rollback()
    assert conn.execute("SELECT id, embedding_model_id, created_at FROM embeddings ORDER BY id").fetchall() == before


# ---------------------------------------------------------------- when the gateway or the model server answers badly

def _real(monkeypatch, answer, ids=None):
    """An embedder whose embed_identity is the real one, over a gateway that answers its list of models with answer."""
    import httpx
    from tealeaves import runs
    from tealeaves.llm import LLM
    request = httpx.Request("GET", "http://gateway/model/info")

    def get(url, headers=None, timeout=None, **way):
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, content=body, request=request)
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(runs, "model_server_models", lambda c: None)
    client, llm = LLM(_cfg()), Embedder()
    llm.embed_identity = client.embed_identity
    return llm


def _named(model):
    return 200, json.dumps({"data": [{"model_name": "local-embed", "litellm_params": {"model": model}}]}).encode()


def _odd():
    import httpx
    return {"401": (401, b"{}"), "429": (429, b"{}"), "an empty list": (200, b'{"data": []}'),
            "a list of strings": (200, b'{"data": ["local-embed"]}'), "strings at the top": (200, b'["local-embed"]'),
            "null": (200, b'{"data": null}'), "no list": (200, b'{"error": "starting"}'), "a page": (200, b"<html>"),
            "odd parameters": (200, b'{"data": [{"model_name": "local-embed", "litellm_params": "x"}]}'),
            "another alias": (200, b'{"data": [{"model_name": "local-reader", "litellm_params": {"model": "x"}}]}'),
            "a timeout": httpx.ReadTimeout("slow"), "500": (500, b"{}"), "503": (503, b"down")}


@needs_db
@pytest.mark.parametrize("answer", _odd().values(), ids=_odd().keys())
def test_an_answer_that_doesnt_name_the_model_leaves_the_one_in_use(conn, chat, monkeypatch, answer):
    from tealeaves import ask, embedding
    from tealeaves.analysis import llm_jobs
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    recorded = conn.execute("SELECT * FROM embedding_models").fetchall()
    llm = _real(monkeypatch, answer)
    qid = ask.ask(conn, "lunch")
    llm_jobs.job_ask(_ctx(conn, llm=llm), {"question_id": qid})
    assert len(ask.get(conn, qid)["read"]) == 4 and ask.get(conn, qid)["fit"]["not_indexed"] == 0
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=llm), {}) == {"embedded": 0}
    embedding.resolve(conn, _real(monkeypatch, _named(OLD[0])))   # and once it answers again
    assert conn.execute("SELECT * FROM embedding_models").fetchall() == recorded and _waiting(conn) == []


@needs_db
def test_a_model_that_was_never_named_keeps_its_vectors_when_it_gets_a_name(conn, chat, monkeypatch):
    from tealeaves import embedding
    from tealeaves.analysis import llm_jobs
    llm_jobs.job_embed_sessions(_ctx(conn, llm=_real(monkeypatch, (401, b"{}"))), {})
    assert set(_models(conn).values()) == {"local-embed"}   # the alias, as nothing else is known
    first = embedding.current(conn)
    assert embedding.resolve(conn, Embedder(OLD)) == first and set(_models(conn).values()) == {OLD[0]}
    assert _waiting(conn) == [] and embedding.resolve(conn, Embedder(NEW)) != first and _waiting(conn) == [(55,)]


@needs_db
def test_an_upgrade_while_the_gateway_doesnt_name_the_model_goes_by_the_last_run(conn, chat, monkeypatch):
    from tealeaves import embedding
    _chat_id, _pid, sids = chat
    _index(conn, sids)
    _run(conn, OLD[0], 2)
    _run(conn, None, 1)
    conn.execute("UPDATE embeddings SET created_at = now() - interval '90 minutes'")
    conn.commit()
    embedding.resolve(conn, _real(monkeypatch, _odd()["another alias"]))
    assert set(_models(conn).values()) == {OLD[0]} and _waiting(conn) == []


@needs_db
def test_two_readers_at_the_same_moment_record_one_model(conn, chat):
    """The MCP server holds no key for the model server, so it may read no revision while the worker reads one."""
    from tealeaves import db, embedding
    with_revision, without = Embedder(OLD), Embedder((OLD[0], None))
    results, together = {}, threading.Barrier(2)

    def read(name, llm):
        real = llm.embed_identity

        def identity():
            together.wait(10)
            return real()
        llm.embed_identity = identity
        with db.connect() as own:
            results[name] = embedding.resolve(own, llm)
    readers = [threading.Thread(target=read, args=a) for a in (("worker", with_revision), ("mcp", without))]
    for r in readers:
        r.start()
    for r in readers:
        r.join(20)
    assert conn.execute("SELECT name, revision FROM embedding_models").fetchall() in ([OLD], [(OLD[0], None)])
    assert len(set(results.values())) == 1
    del with_revision.embed_identity, without.embed_identity
    conn.execute("DELETE FROM jobs")   # the first reading's: nothing was indexed yet
    for llm in (with_revision, without, with_revision):   # whoever came first, neither starts the index again
        assert embedding.resolve(conn, llm) == results["worker"]
    assert conn.execute("SELECT name, revision FROM embedding_models").fetchall() == [OLD] and _waiting(conn) == []


@needs_db
def test_the_second_of_two_readers_waits_for_the_first(conn, chat):
    from tealeaves import db, embedding
    with db.connect() as first, db.connect() as second:
        first.execute("SELECT pg_advisory_xact_lock(%s)", (embedding.RECORD_LOCK,))
        row = embedding._record(first, *OLD)
        first.execute("UPDATE embedding_models SET current_since = now() WHERE id = %s", (row,))
        got = []
        waits = threading.Thread(target=lambda: got.append(embedding.resolve(second, Embedder((OLD[0], None)))))
        waits.start()
        waits.join(0.5)
        assert waits.is_alive() and got == []
        first.commit()
        waits.join(10)
        assert got == [row]
    # the row with the revision comes before one without
    bare = conn.execute("INSERT INTO embedding_models (name, current_since) VALUES (%s, now()) RETURNING id",
                        (OLD[0],)).fetchone()[0]
    assert embedding.find(conn, *OLD) == row != bare


@needs_db
def test_the_worker_queues_an_indexing_that_failed_for_good(conn, chat, monkeypatch):
    from tealeaves import embedding, jobs
    monkeypatch.setattr(Embedder, "http", type("Http", (), {"close": lambda self: None})(), raising=False)
    monkeypatch.setattr(embedding, "LLM", lambda c, conn=None: Embedder(NEW))
    embedding.resolve(conn, Embedder())
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]
    job = conn.execute("UPDATE jobs SET status = 'running' RETURNING id").fetchone()[0]
    embedding.check(conn, _cfg())   # the same model again: nothing changed, and that one is at work
    assert _waiting(conn) == []
    jobs.fail(conn, job, jobs.MAX_TRIES, "the model stopped")
    embedding.check(conn, _cfg())
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]

    def next_try(minutes):
        """Whether it is queued again this long after the newest failure."""
        conn.execute("""UPDATE jobs SET status = 'failed', finished_at = now() - %s * interval '1 minute'
                        WHERE status = 'pending'""", (minutes,))
        embedding.check(conn, _cfg())
        return _waiting(conn) == [(55,)]
    conn.execute("UPDATE embedding_models SET current_since = current_since - interval '9 days'")
    assert not next_try(9) and conn.execute("UPDATE jobs SET finished_at = now() - interval '11 minutes'").rowcount == 2
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]          # twice as long after the second
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) SELECT 'gpu', 'embed_sessions', 'k', 'failed',
                    now() - interval '2 days' FROM generate_series(1, 40)""")
    assert not next_try(23 * 60) and next_try(0) is False
    conn.execute("UPDATE jobs SET finished_at = now() - interval '25 hours'")
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]          # and at the latest after a day
    conn.execute("UPDATE jobs SET status = 'done' WHERE status = 'pending'")
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]          # one that went well starts the count again
    # What failed under the model before it doesn't make a new one wait.
    conn.execute("DELETE FROM jobs")
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) SELECT 'gpu', 'embed_sessions', 'k', 'failed',
                    now() - interval '10 minutes' FROM generate_series(1, 10)""")
    conn.execute("UPDATE embedding_models SET current_since = now() - interval '5 minutes' WHERE name = %s", (NEW[0],))
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) VALUES ('gpu', 'embed_sessions', 'k', 'failed', now())")
    embedding.check(conn, _cfg())
    assert _waiting(conn) == [(55,)]
    conn.execute("DELETE FROM jobs")
    conn.execute("DELETE FROM findings")   # nothing to index
    embedding.check(conn, _cfg())
    assert _waiting(conn) == []


@needs_db
def test_a_long_index_carries_on_at_the_priority_it_was_started_with(conn, chat, monkeypatch):
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "INDEX_AT_ONCE", 3)

    def index(priority, model):
        job = jobs.enqueue(conn, "embed_sessions", {}, priority=priority)
        conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (job,))
        ctx = _ctx(conn, llm=Embedder(model))
        ctx.job_id = job
        assert llm_jobs.job_embed_sessions(ctx, {}) == {"embedded": 3}
        left = _waiting(conn)
        conn.execute("DELETE FROM jobs")
        return left
    assert index(55, OLD) == [(55,)]
    conn.execute("DELETE FROM embeddings")
    assert index(95, OLD) == [(95,)]
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {}) == {"embedded": 1}   # the whole index
    assert index(95, NEW) == [(55,)]   # it is what found another model: the rest goes before the jobs that rank by it


@needs_db
@pytest.mark.parametrize("revision_now", ["bbbb", None])   # None: the model server didn't say, so the last run's holds
def test_an_upgrade_reads_the_runs_by_the_servers_own_name_for_the_model(conn, chat, monkeypatch, revision_now):
    """llm.model_server.ids: the server has the model under another name than the gateway routes to."""
    from tealeaves import config as cfg, embedding
    _chat_id, _pid, sids = chat
    _index(conn, sids)
    monkeypatch.setattr(cfg.Config, "load", classmethod(lambda cls, conn=None: _cfg(
        llm__model_server__ids={"local-embed": "mine"})))
    for revision, ago in (("aaaa", 4), ("bbbb", 1)):
        conn.execute("""INSERT INTO analysis_runs (kind, code_version, config_hash, config, models, started_at, status)
                        VALUES ('embed_sessions', 'v', 'h', '{}', %s, now() - %s * interval '1 hour', 'done')""",
                     (json.dumps({"litellm": [{"alias": "local-embed", "model": OLD[0]}],
                                  "model_server": {"kind": "openai", "models": {"mine": revision}}}), ago))
    conn.execute("UPDATE embeddings SET created_at = now() - interval '3 hours' WHERE ref_id = ANY(%s)", (sids[:3],))
    conn.commit()
    now = embedding.resolve(conn, Embedder((OLD[0], revision_now)))
    old = embedding.find(conn, OLD[0], "aaaa")
    assert now == embedding.find(conn, OLD[0], "bbbb") != old
    assert dict(conn.execute("SELECT ref_id, embedding_model_id FROM embeddings").fetchall()) == {
        **dict.fromkeys(sids[:3], old), sids[3]: now}


@needs_db
def test_whatever_goes_wrong_in_the_workers_look_is_logged_and_no_lost_database(conn, monkeypatch, caplog):
    import psycopg
    from tealeaves import embedding
    monkeypatch.setattr(Embedder, "http", type("Http", (), {"close": lambda self: None})(), raising=False)
    monkeypatch.setattr(embedding, "LLM", lambda c, conn=None: Embedder())

    def fails(error):
        def identity(self):
            raise error
        monkeypatch.setattr(Embedder, "embed_identity", identity)
        embedding.check(conn, _cfg())
    fails(TypeError("an answer of another shape"))
    assert "couldn't look which embedding model is in place: TypeError" in caplog.text
    with pytest.raises(psycopg.OperationalError):   # a database that is gone is the loop's to mend
        fails(psycopg.OperationalError("gone"))


# ---------------------------------------------------------------- vectors from before the upgrade

def _run(conn, model, hours_ago):
    conn.execute("""INSERT INTO analysis_runs (kind, code_version, config_hash, config, models, started_at, status)
                    VALUES ('embed_sessions', 'v', 'h', '{}', %s, now() - %s * interval '1 hour', 'done')""",
                 (json.dumps({"litellm": model and [{"alias": "local-embed", "model": model}]}), hours_ago))


@needs_db
def test_an_upgrade_with_the_same_model_indexes_nothing_again(conn, chat):
    from tealeaves import ask, embedding, worker
    from tealeaves.analysis import llm_jobs
    _chat_id, _pid, sids = chat
    _index(conn, sids)          # as an earlier version stored them: no model recorded
    _run(conn, OLD[0], 2)
    _run(conn, None, 1)         # the gateway didn't answer this run
    conn.commit()
    assert ask.coverage(conn, "local-embed") == (4, 4, 0)   # searchable before the worker has looked, too
    worker._queue_indexing(conn, _cfg())
    assert _waiting(conn) == []
    embedding.resolve(conn, Embedder())
    assert set(_models(conn).values()) == {OLD[0]} and _waiting(conn) == []
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {}) == {"embedded": 0}


@needs_db
def test_an_upgrade_tells_vectors_apart_by_the_run_that_made_them(conn, chat):
    """The model was changed before the upgrade, and the index was already mixed: the runs say which is which."""
    from tealeaves import embedding
    _chat_id, _pid, sids = chat
    _index(conn, sids)
    conn.execute("UPDATE embeddings SET created_at = now() - interval '3 hours' WHERE ref_id = ANY(%s)", (sids[:3],))
    _run(conn, OLD[0], 4)
    _run(conn, NEW[0], 1)
    conn.commit()
    embedding.resolve(conn, Embedder(NEW))
    assert _models(conn) == {sids[0]: OLD[0], sids[1]: OLD[0], sids[2]: OLD[0], sids[3]: NEW[0]}
    assert _waiting(conn) == [(55,)]


# ---------------------------------------------------------------- the worker's own look

@needs_db
def test_the_worker_notices_another_model_by_itself(conn, chat, monkeypatch):
    from tealeaves import embedding, worker
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import ModelServerDown
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    conn.commit()
    seen = []

    class Http:
        def close(self):
            seen.append("closed")

    def build(c, conn=None):
        llm = Embedder(NEW)
        llm.http = Http()
        return llm
    monkeypatch.setattr(embedding, "LLM", build)
    embedding.check(conn, _cfg(analysis__embeddings=False))   # the change is seen, and nothing is indexed
    assert seen == ["closed"] and _waiting(conn) == [] and embedding.name(conn, embedding.current(conn)) == NEW[0]
    embedding.resolve(conn, Embedder())
    worker.loop("cpu", threading.Event(), once=True)
    conn.commit()
    assert _waiting(conn) == [(55,)] and seen == ["closed"] * 2

    def down(self):
        raise ModelServerDown("down")
    monkeypatch.setattr(Embedder, "embed_identity", down)
    embedding.check(conn, _cfg())   # asked again next time; nothing changes meanwhile
    assert embedding.name(conn, embedding.current(conn)) == NEW[0]


@needs_db
def test_the_dashboards_role_cant_read_the_models(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'embedding_models', 'SELECT')").fetchone()[0] is False

class Away(Embedder):
    """Behind an alias whose model isn't on your network now: the calls that ask say so, as LLM's do (#408)."""

    def __init__(self, model=NEW, error=None):
        from types import SimpleNamespace

        from tealeaves.llm import NotOnYourNetwork
        super().__init__(model)
        self.error, self.http = error or NotOnYourNetwork, SimpleNamespace(close=lambda: None)

    def embed_on_your_network(self):
        raise self.error("nothing was sent, because the model local-embed runs at an address outside your network")

    def embed(self, texts):
        self.embed_on_your_network()


def _refusals():
    from tealeaves.llm import NotOnYourNetwork, PlaceUnknown
    return NotOnYourNetwork, PlaceUnknown


@needs_db
@pytest.mark.parametrize("which", [0, 1])
def test_a_model_outside_your_network_takes_no_place_in_the_record(conn, chat, monkeypatch, which):
    """Nothing may be sent to it (#408), so the index that there is stays whole for when the alias is put back, and
    nothing waits for the worker to have noticed."""
    from tealeaves import embedding
    from tealeaves.analysis import llm_jobs
    error = _refusals()[which]
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    before, had = embedding.current(conn), _models(conn)
    away = Away(error=error)
    monkeypatch.setattr(embedding, "LLM", lambda c, conn=None: away)
    embedding.check(conn, _cfg())
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=away), {})["skipped"].startswith("nothing was sent")
    with pytest.raises(error):
        embedding.vectors(conn, away, ["a question"])
    conn.rollback()
    assert embedding.current(conn) == before and _models(conn) == had and _waiting(conn) == []
    assert conn.execute("SELECT count(*) FROM embedding_models").fetchone()[0] == 1
    # nor on the first look after the upgrade, when it would be given the vectors of the model from before
    conn.execute("UPDATE embeddings SET embedding_model_id = NULL")
    conn.execute("DELETE FROM embedding_models")
    conn.commit()
    embedding.check(conn, _cfg())
    assert embedding.current(conn) is None and set(_models(conn).values()) == {None}


@needs_db
def test_another_model_on_your_network_is_told_apart_before_the_worker_has_looked(conn, chat, monkeypatch):
    """The worker's record of where the model runs can be a minute old. Going by it, the new model's vectors would be
    taken for the old one's."""
    import time

    from tealeaves import config as cfg, embedding
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import gate
    c = _cfg()
    llm_jobs.job_embed_sessions(_ctx(conn, llm=Embedder()), {})
    before = embedding.current(conn)
    cfg.set_state(conn, gate.EMBED_KEY, {"place": "outside", "base_url": c.get("llm.base_url"), "alias": "local-embed",
                                         "at": time.time()})
    conn.commit()
    assert gate.embedding_refused(conn, c) == "outside"
    made_by, _ = embedding.vectors(conn, Embedder(NEW), ["a question"])
    assert made_by != before and embedding.current(conn) == made_by


@needs_db
def test_a_questions_page_doesnt_promise_an_index_while_nothing_is_sent(conn, chat, monkeypatch):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import gate
    qid = ask.ask(conn, "When was the last lunch?")
    monkeypatch.setattr(llm_jobs, "ASK_INDEXES", 0)
    llm_jobs.job_ask(_ctx(conn, llm=Embedder()), {"question_id": qid})
    conn.commit()
    client = _client()
    assert "Ask again once they are." in client.get(f"/ask/{qid}").text
    monkeypatch.setattr(gate, "embedding_refused", lambda conn, c: "outside")
    page = client.get(f"/ask/{qid}").text
    assert "Nothing goes to the embedding model now, so they can't be indexed." in page and "Ask again once" not in page
