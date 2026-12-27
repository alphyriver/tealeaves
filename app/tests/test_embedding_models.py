"""Another model behind the embedding alias (#390): its vectors are never compared with the earlier model's, for a
question, a job that picks conversations by meaning, or a connected AI client's search, and the index is made again.

The gateway and model server are replaced by what they say; needs DATABASE_URL (see conftest.py).
"""
import json
import os
import threading

import pytest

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
    assert model_behind(None, served, "local-embed") == ("local-embed", None)        # the gateway doesn't say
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
    assert model_behind(routes, {"models": {"embedder": {}}}, "local-embed")[1] is None


def test_the_client_tells_a_gateway_that_is_down_from_one_that_doesnt_say(monkeypatch):
    import httpx
    from tealeaves import runs
    from tealeaves.llm import LLM, ModelServerDown
    request = httpx.Request("GET", "http://gateway/model/info")
    monkeypatch.setattr(runs, "model_server_models", lambda c: {"models": {"bge-m3:latest": "abc", "mine": "def"}})
    monkeypatch.setattr(runs, "read_routes", lambda c: [{"alias": "local-embed", "model": "ollama/bge-m3"}])
    assert LLM(_cfg()).embed_identity() == ("ollama/bge-m3", "abc")
    assert LLM(_cfg(llm__model_server__ids={"local-embed": "mine"})).embed_identity() == ("ollama/bge-m3", "def")

    def answers(error):
        def read(c):
            raise error
        monkeypatch.setattr(runs, "read_routes", read)
        return LLM(_cfg()).embed_identity()
    refused = httpx.HTTPStatusError("no", request=request, response=httpx.Response(403, request=request))
    assert answers(refused)[0] == "local-embed" and answers(ValueError("a web page"))[0] == "local-embed"
    broken = httpx.HTTPStatusError("no", request=request, response=httpx.Response(502, request=request))
    for error in (broken, httpx.ConnectError("refused")):
        with pytest.raises(ModelServerDown):
            answers(error)
    monkeypatch.undo()
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, json=["x"], request=request))
    assert LLM(_cfg(llm__model_server__kind="other")).embed_identity() == ("local-embed", None)


# ---------------------------------------------------------------- after a change of model

@needs_db
def test_no_old_vector_or_cached_query_is_used_after_the_model_changes(conn, chat):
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
    llm_jobs.job_ask(_ctx(conn, llm=new), {"question_id": qid})
    q = ask.get(conn, qid)
    assert q["read"] == [] and q["fit"] == {"closest": 0, "read": 0, "not_indexed": 4}
    conn.commit()
    client = _client()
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
def test_an_index_made_in_part_searches_only_the_new_part(conn, chat):
    from tealeaves import ask, embedding
    from tealeaves.analysis import llm_jobs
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
    embedding.check(conn, _cfg(analysis__embeddings=False))
    assert seen == [] and _waiting(conn) == []
    worker.loop("cpu", threading.Event(), once=True)
    conn.commit()
    assert _waiting(conn) == [(55,)] and seen == ["closed"]

    def down(self):
        raise ModelServerDown("down")
    monkeypatch.setattr(Embedder, "embed_identity", down)
    embedding.check(conn, _cfg())   # asked again next time; nothing changes meanwhile
    assert embedding.name(conn, embedding.current(conn)) == NEW[0]


@needs_db
def test_the_dashboards_role_cant_read_the_models(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'embedding_models', 'SELECT')").fetchone()[0] is False
