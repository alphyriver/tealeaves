"""Ask cites the summary text it actually read (#278). A summary written again from the same messages, by another
reader model or prompt, is a new revision of that conversation's summary: the vector made from the old text is left
out of searches and made again, an answer whose summaries changed while it was written is asked again, and an answer
whose summaries were written again later says so. Invented names only. Needs DATABASE_URL; skipped without it.
"""
import json
import os

import pytest

from test_ask import AskLLM, _client, _ctx  # noqa: F401  (fixtures below)
from test_ask import chat  # noqa: F401
from test_cov_llm_jobs import FakeLLM, _cfg

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

HOW = {"reader": ("other-reader", "session_summary.v1"), "prompt": ("local-reader", "session_summary.v9")}


def _rewrite(conn, sid, how, text="They moved the walk to Sunday."):
    """Write a conversation's summary again, as another reader model (or prompt version) does: a new row for the same
    session, and the old one marked superseded by it."""
    model, version = HOW[how]
    old_id, pid, chat_id = conn.execute(
        """SELECT id, person_id, chat_id FROM findings
           WHERE kind = 'summary' AND session_id = %s AND superseded_by IS NULL""", (sid,)).fetchone()
    new_id = conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
           VALUES ('summary', %s, %s, %s, %s, 'local', %s, %s, %s) RETURNING id""",
        (f"session_summary|session:{sid}|once|{model}|{version}", pid, chat_id, sid, model, version,
         json.dumps({"summary": text, "topics": []}))).fetchone()[0]
    conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (new_id, old_id))
    return new_id


class EmbedLLM(FakeLLM):
    """Embeds every text along axis 0, and records what it embedded."""

    def __init__(self):
        super().__init__()
        self.embedded = []

    def embed(self, texts):
        self.embedded += texts
        return [[1.0] + [0.0] * 1023 for _ in texts]


@pytest.mark.parametrize("how", ["reader", "prompt"])
def test_summaries_written_again_while_an_answer_is_written_ask_again(conn, chat, how):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    _chat_id, _pid, sids = chat
    qid = ask.ask(conn, "about 1")
    first_job = ask.get(conn, qid)["job_id"]
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (first_job,))

    def rewrite_meanwhile(user):
        for sid in sids:
            _rewrite(conn, sid, how)
        return {"answer": "Lunch at the market.", "refs": ["S1"]}
    out = llm_jobs.job_ask(_ctx(conn, llm=AskLLM(rewrite_meanwhile)), {"question_id": qid})
    assert out == {"skipped": "a conversation it read changed while it was being answered; asked again"}
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0
    q = ask.get(conn, qid)
    assert q["state"] == "waiting" and q["job_id"] != first_job


@pytest.mark.parametrize("how", ["reader", "prompt"])
def test_the_indexer_makes_the_vector_again_for_a_summary_written_again(conn, chat, how):
    from tealeaves.analysis import llm_jobs
    _chat_id, _pid, sids = chat
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=EmbedLLM()), {}) == {"embedded": 0}   # all current
    new = _rewrite(conn, sids[1], how)
    llm = EmbedLLM()
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=llm), {}) == {"embedded": 1}   # only the changed one
    assert llm.embedded == ["They moved the walk to Sunday."]
    assert conn.execute("SELECT finding_id FROM embeddings WHERE ref_id = %s", (sids[1],)).fetchone()[0] == new
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=EmbedLLM()), {}) == {"embedded": 0}


def test_a_vector_made_from_an_older_summary_is_left_out_of_searches(conn, chat, monkeypatch):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "ASK_INDEXES", 0)   # of those a question indexes itself (#429), none here
    _chat_id, _pid, sids = chat
    _rewrite(conn, sids[2], "reader")   # not indexed again yet
    qid = ask.ask(conn, "about 2")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(), c=_cfg(analysis__ask_sessions=4)), {"question_id": qid})
    q = ask.get(conn, qid)
    assert sids[2] not in q["read"] and len(q["read"]) == 3


def test_a_message_edit_drops_the_vector_and_the_new_summary_is_indexed(conn, chat):
    from tealeaves.analysis import llm_jobs
    from tealeaves.analysis.sessions import build_sessions
    chat_id, _pid, sids = chat
    conn.execute("""UPDATE messages SET body = 'Lunch moved to one.', edited_at = now() WHERE id = (
                        SELECT max(id) FROM messages WHERE chat_id = %s AND sent_at <= (
                            SELECT ended_at FROM sessions WHERE id = %s))""", (chat_id, sids[0]))
    build_sessions(conn, chat_id, 6)
    assert conn.execute("SELECT count(*) FROM embeddings WHERE ref_id = %s", (sids[0],)).fetchone()[0] == 0
    new = _rewrite(conn, sids[0], "prompt", text="Lunch moved to one.")
    assert llm_jobs.job_embed_sessions(_ctx(conn, llm=EmbedLLM()), {}) == {"embedded": 1}
    assert conn.execute("SELECT finding_id FROM embeddings WHERE ref_id = %s", (sids[0],)).fetchone()[0] == new


def test_an_answer_records_the_summaries_it_read_and_says_when_they_are_written_again(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    _chat_id, _pid, sids = chat
    qid = ask.ask(conn, "about 1")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(), c=_cfg(analysis__ask_sessions=2)), {"question_id": qid})
    conn.commit()
    q = ask.get(conn, qid)
    used = conn.execute("SELECT input_ref->'summary_ids' FROM findings WHERE kind = 'answer'").fetchone()[0]
    current = dict(conn.execute("""SELECT session_id, id FROM findings WHERE kind = 'summary'
                                   AND superseded_by IS NULL AND session_id = ANY(%s)""", (q["read"],)).fetchall())
    assert used == [current[s] for s in q["read"]] and q["outdated"] == 0
    page = _client().get(f"/ask/{qid}").text
    assert 'data-key="outdated"' not in page

    _rewrite(conn, q["read"][0], "reader")
    conn.commit()
    assert ask.get(conn, qid)["outdated"] == 1
    page = _client().get(f"/ask/{qid}").text
    assert 'data-key="outdated"' in page and "based on an earlier version of one of the summaries it read" in page
    # Not indexed yet: asking again now would leave that conversation out, so the page doesn't offer it.
    assert "The new version isn't indexed yet, so asking again would miss it for now." in page
    assert "Ask again" not in page
    llm_jobs.job_embed_sessions(_ctx(conn, llm=EmbedLLM()), {})
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert 'action="/ask"' in page and "Ask again for an answer from the current summaries." in page
    assert "They moved the walk to Sunday." in page   # the citation shows the current summary, never a kept old one
    _rewrite(conn, q["read"][1], "prompt")
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert "based on earlier versions of 2 of the summaries it read" in page
    assert "One of the new versions isn't indexed yet, so asking again would miss it for now." in page


def test_an_answer_saved_before_revisions_were_recorded_says_nothing_about_them(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 1")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    conn.execute("UPDATE findings SET input_ref = input_ref - 'summary_ids' WHERE kind = 'answer'")
    _rewrite(conn, ask.get(conn, qid)["read"][0], "reader")
    assert ask.get(conn, qid)["outdated"] == 0


def test_the_upgrade_keeps_vectors_made_after_their_summary_and_drops_older_ones(conn, chat):
    """Migration 046's backfill, run again on rows as an older release left them."""
    from pathlib import Path

    import tealeaves
    _chat_id, _pid, sids = chat
    conn.execute("UPDATE embeddings SET finding_id = NULL")
    conn.execute("UPDATE embeddings SET created_at = now() - interval '10 years' WHERE ref_id = %s", (sids[3],))
    sql = (Path(tealeaves.__file__).parent / "migrations" / "046_embedding_summary_revision.sql").read_text()
    conn.execute(sql[sql.index("UPDATE embeddings"):])
    rows = dict(conn.execute("SELECT ref_id, finding_id FROM embeddings WHERE scope = 'session'").fetchall())
    assert all(rows[s] is not None for s in sids[:3]) and rows[sids[3]] is None


def test_deleting_a_summary_deletes_its_vector(conn, chat):
    _chat_id, _pid, sids = chat
    conn.execute("DELETE FROM findings WHERE kind = 'summary' AND session_id = %s", (sids[0],))
    assert conn.execute("SELECT count(*) FROM embeddings WHERE ref_id = %s", (sids[0],)).fetchone()[0] == 0


def _indexing(conn):
    return conn.execute("SELECT priority FROM jobs WHERE type = 'embed_sessions' AND status = 'pending'").fetchall()


def test_writing_summaries_again_queues_their_indexing(conn):
    """Whatever asked for the rewrite (names or stand-ins in Settings, say): nothing else would index them, and Ask
    would find no conversation. With retrieval on it comes before the jobs that choose conversations by it (60)."""
    from test_cov_llm_jobs import _seed, _summarise
    chat_id, _pid = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    assert _indexing(conn) == [(95,)]
    conn.execute("DELETE FROM jobs")
    _summarise(conn, chat_id)   # nothing to write again
    assert _indexing(conn) == []
    conn.execute("DELETE FROM findings")
    _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False))
    assert _indexing(conn) == []
    conn.execute("DELETE FROM findings")
    _summarise(conn, chat_id, c=_cfg(analysis__retrieval=True))
    assert _indexing(conn) == [(55,)]


def test_the_worker_queues_indexing_at_start_only_when_a_summary_needs_it(conn, chat):
    from tealeaves import worker
    worker._queue_indexing(conn, _cfg())
    assert _indexing(conn) == []
    conn.execute("UPDATE embeddings SET finding_id = NULL WHERE ref_id = %s", (chat[2][0],))   # as 046 leaves it
    worker._queue_indexing(conn, _cfg(analysis__embeddings=False))
    assert _indexing(conn) == []
    worker._queue_indexing(conn, _cfg())
    assert _indexing(conn) == [(95,)]


def test_coverage_and_retrieval_leave_out_a_vector_of_an_older_summary(conn, chat):
    from tealeaves.analysis import retrieval
    from tealeaves import ask
    _chat_id, _pid, sids = chat
    retrieval._query_cache.clear()
    assert tuple(ask.coverage(conn, "local-embed")) == (4, 4, 4)
    _rewrite(conn, sids[1], "reader")
    assert tuple(ask.coverage(conn, "local-embed")) == (3, 4, 4)
    for sid in (sids[0], *sids[2:]):
        _rewrite(conn, sid, "reader")
    llm = EmbedLLM()
    llm.embed_alias = "local-embed"
    _chosen, note = retrieval.choose(conn, llm, "person_labels", [(s, None) for s in sids], 3)
    assert note["by_match"] == 0   # no vector is of a current summary: all come from the spread


@pytest.mark.parametrize("gone", ["UPDATE persons SET excluded = true WHERE id = %(p)s",
                                  "UPDATE persons SET forgotten_at = now() WHERE id = %(p)s",
                                  "UPDATE chats SET excluded = true WHERE id = %(c)s",
                                  "UPDATE chats SET deleted_at = now() WHERE id = %(c)s"])
def test_an_answer_isnt_saved_when_what_it_read_is_excluded_meanwhile(conn, chat, gone):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, pid, _sids = chat
    qid = ask.ask(conn, "about 1")
    conn.execute("UPDATE jobs SET status = 'running'")

    def meanwhile(user):
        conn.execute(gone, {"p": pid, "c": chat_id})
        return {"answer": "Lunch at the market.", "refs": ["S1"]}
    out = llm_jobs.job_ask(_ctx(conn, llm=AskLLM(meanwhile)), {"question_id": qid})
    assert "asked again" in out["skipped"]
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0


def test_a_summary_job_that_fails_partway_still_queues_indexing(conn):
    from test_cov_llm_jobs import _seed, _summarise

    class FailsSecond(FakeLLM):
        def complete_json(self, *args, **kw):
            if len(self.calls) == 1:
                raise ValueError("no answer in the schema")
            return super().complete_json(*args, **kw)
    chat_id, _pid = _seed(conn, sessions=2)
    with pytest.raises(ValueError):
        _summarise(conn, chat_id, llm=FailsSecond())
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'summary'").fetchone()[0] == 1
    assert _indexing(conn) == [(95,)]
