"""Retrieval for the long jobs (#87): an even spread through a window, the closest conversations by embedding
plus a spread, what each job records about how it chose, and the regression check's trait and topic comparisons.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_spread_keeps_order_and_ends():
    from tealeaves.analysis.retrieval import spread
    items = list(range(10))
    assert spread(items, 4) == [0, 3, 6, 9]
    assert spread(items, 1) == [5] and spread(items, 0) == [] and spread(items, 20) == items


def test_settings_and_words():
    from tealeaves.analysis import retrieval
    assert retrieval.on({}) is False and retrieval.on({"analysis.retrieval": True}) is True
    assert retrieval.limit({}) == 200 and retrieval.limit({"analysis.retrieval_sessions": 3}) == 10
    assert retrieval.limit({"analysis.retrieval_sessions": "x"}) == 200
    assert retrieval.words({"how": "all"}) == ""
    assert retrieval.words({"how": "retrieval", "read": 4, "of": 9, "by_match": 2, "spread": 2}) == \
        "read 4 of 9 conversations: 2 closest to what the job looks for, 2 spread over the window"


class _Vectors:
    embed_alias = "local-embed"

    def __init__(self):
        self.asked = []

    def embed_identity(self):
        return "ollama/bge-m3", "aaaa"

    def embed_on_your_network(self):
        pass

    def embed(self, texts):
        self.asked += texts
        return [[1.0] + [0.0] * 1023 for _ in texts]


def _sessions_with_vectors(conn, n=10, close=(2, 7), without=(5,)):
    """n summarised conversations; those in close point the same way as the query, those in without have no
    embedding."""
    from test_checks import T0, _chat, _msg, _people, _session
    from datetime import timedelta
    me, ana, _ = _people(conn)
    chat = _chat(conn, ana, "r")
    out = []
    for k in range(n):
        start = T0 + timedelta(days=k)
        ids = [_msg(conn, chat, me, ana, k * 10 + j, "words here", at=start + timedelta(minutes=j)) for j in range(2)]
        sid = _session(conn, chat, ids, start)
        out.append((sid, start))
        if k not in without:
            vec = [1.0] + [0.0] * 1023 if k in close else [0.0, 1.0] + [0.0] * 1022
            fid = conn.execute(  # a vector is made from the conversation's summary, and records it (#278)
                """INSERT INTO findings (kind, job_key, chat_id, session_id, route, model, prompt_version, payload)
                   VALUES ('summary', %s, %s, %s, 'local', 'local-reader', 'v1', '{"summary": "words"}')
                   RETURNING id""", (f"session_summary|session:{sid}", chat, sid)).fetchone()[0]
            conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector, finding_id) VALUES ('session', %s, "
                         "'local-embed', %s::vector, %s)", (sid, json.dumps(vec), fid))
    conn.commit()
    return out


@needs_db
def test_choose_takes_the_closest_and_a_spread(conn):
    from tealeaves.analysis import retrieval
    retrieval._query_cache.clear()
    sessions = _sessions_with_vectors(conn)
    llm = _Vectors()
    chosen, note = retrieval.choose(conn, llm, "person_labels", sessions, 4)
    ids = [s[0] for s in chosen]
    assert note == {"how": "retrieval", "read": 4, "of": 10, "by_match": 2, "spread": 2}
    assert sessions[2][0] in ids and sessions[7][0] in ids
    assert ids == sorted(ids, key=lambda i: [s[0] for s in sessions].index(i))  # still in time order
    assert chosen[0] == sessions[0] and chosen[-1] == sessions[-1]  # the spread reaches both ends
    retrieval.choose(conn, llm, "person_labels", sessions, 4)
    assert len(llm.asked) == 1  # the job's question is embedded once
    all_of_them, note = retrieval.choose(conn, llm, "open_loops", sessions[:3], 4)
    assert all_of_them == sessions[:3] and note == {"how": "all", "read": 3, "of": 3}


@needs_db
def test_jobs_record_how_they_chose(conn):
    from test_cov_llm_jobs import _cfg, _ctx, _seed, _summarise
    from tealeaves.analysis import llm_jobs, retrieval
    retrieval._query_cache.clear()
    chat_id, pid = _seed(conn, sessions=12)
    _summarise(conn, chat_id)
    llm_jobs.job_embed_sessions(_ctx(conn), {})
    c = _cfg(analysis__retrieval=True, analysis__retrieval_sessions=10)
    res = llm_jobs.job_person_labels(_ctx(conn, c=c), {"person_id": pid})
    assert res["fit"].startswith("read 10 of 12 conversations: 5 closest to what the job looks for, 5 spread")
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'label'").fetchone()[0]
    assert ref["fit"]["chosen"]["read"] == 10 and len(ref["session_ids"]) == 10
    res = llm_jobs.job_open_loops(_ctx(conn, c=c), {"person_id": pid})
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'open_loop' LIMIT 1").fetchone()
    assert ref is None or ref[0]["fit"]["chosen"]["of"] == 12
    res = llm_jobs.job_self_profile(_ctx(conn, c=c), {})
    assert "read 10 of 12 conversations" in res["fit"]
    # off, the newest are read as before, and nothing is recorded about choosing
    llm_jobs.job_person_labels(_ctx(conn), {"person_id": pid})
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'label' AND superseded_by IS NULL").fetchone()[0]
    assert "chosen" not in ref["fit"] and len(ref["session_ids"]) == 12


@needs_db
def test_regression_compares_trait_ratings_and_topics(conn):
    from test_regression import _finding, _run
    from tealeaves import regression as rg
    base, cand = _run(conn, "person_labels", pin=True), _run(conn, "person_labels")
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Example') RETURNING id").fetchone()[0]
    _finding(conn, base, "label", {"big_five": {"openness": {"score": 4}, "agreeableness": {"score": 2},
                                                "neuroticism": {"score": True}, "x": "y"}}, person=pid)
    _finding(conn, cand, "label", {"big_five": {"openness": {"score": 5}, "agreeableness": {"score": 1}}}, person=pid)
    _finding(conn, base, "topic", {"name": "food"}, person=pid)
    _finding(conn, base, "topic", {"name": "work"}, person=pid)
    _finding(conn, cand, "topic", {"name": "food"}, person=pid)
    _finding(conn, cand, "topic", {"name": None}, person=pid)
    f = rg.compare_findings(conn, [base], [cand], {})
    assert f["traits"] == {"compared": 2, "people": 1, "spearman": 1.0, "mean_gap": 1.0}
    assert f["topics"] == {"people": 1, "overlap": 0.5}
    text = rg.format_text(rg.check(conn, str(base), str(cand)))
    assert "Trait ratings: rank agreement 1.00 over 2 ratings of 1 people, off by 1 on average" in text
    assert "Topics: 50% of names in common, averaged over 1 people" in text
    assert rg.trait_agreement(conn, [base], [999]) == {"compared": 0}
    assert rg.topic_overlap(conn, [base], [999]) == {"people": 0}


@needs_db
def test_regression_page_shows_trait_and_topic_comparisons(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from test_regression import _finding, _run
    from tealeaves import regression as rg
    from tealeaves.api.app import app
    base, cand = _run(conn, "person_labels", pin=True), _run(conn, "person_labels")
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Example') RETURNING id").fetchone()[0]
    for run, scores in ((base, (4, 2)), (cand, (5, 1))):
        _finding(conn, run, "label", {"big_five": {"openness": {"score": scores[0]},
                                                   "agreeableness": {"score": scores[1]}}}, person=pid)
        _finding(conn, run, "topic", {"name": "food"}, person=pid)
    rid = rg.save(conn, rg.check(conn, str(base), str(cand)))
    conn.commit()
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    page = TestClient(app).get(f"/regression/{rid}").text
    assert "The same people's trait ratings agree by rank 1.00 (1 is the same order) over 2 ratings of 1 person, " \
           "off by 1.0 on average." in page
    assert "Topic names in common: 100" in page and "averaged over 1 person." in page
