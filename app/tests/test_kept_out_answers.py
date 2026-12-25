"""A chat kept out stops reaching connected apps at once (#307), before any job has run again: what was made from it
stays stored until then. The jobs then retire what they made from it. Invented names only.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import json
import os

import pytest

from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed, _summarise
from test_cov_mcp_server import _fake_embedder, _finding, _token, archive, secrets  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

WORDS = ("dinner", "thanks", "photos", "book a table", "patient")


def _keep_out(conn, pid, out=True):
    conn.execute("UPDATE chats SET excluded = %s, skipped_reason = %s WHERE counterpart_person_id = %s",
                 (out, "excluded" if out else None, pid))
    conn.commit()


def _read(conn, pid, *sids):
    """Record what the person's topics read, as the topics job does."""
    conn.execute("""UPDATE findings SET payload = payload || %s::jsonb WHERE kind = 'topic' AND person_id = %s""",
                 (json.dumps({"session_ids": list(sids)}), pid))
    conn.commit()


def _answers(who):
    from tealeaves.mcp_server import server as s
    return {"person_profile": s.person_profile(who), "self_profile": s.self_profile(), "open_loops": s.open_loops(),
            "topics": s.topics(), "summaries": s.summaries(), "search": s.search("dinner")["matches"]}


def test_nothing_made_from_a_chat_kept_out_is_answered(archive, conn, gate_open, monkeypatch):
    _fake_embedder(monkeypatch)
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector, finding_id) SELECT 'session', session_id, "
                 "'bge-m3', %s::vector, id FROM findings WHERE kind = 'summary'", (json.dumps([1.0] + [0.0] * 1023),))
    _read(conn, archive["ana"], archive["session"])
    who = _token(conn, archive["ana"])
    before = _answers(who)
    said = json.dumps(before)
    assert all(w in said for w in WORDS)  # so the check below can fail
    _keep_out(conn, archive["ana"])
    after = _answers(who)
    assert {k: [w for w in WORDS if w in json.dumps(v)] for k, v in after.items()} == {k: [] for k in after}
    assert after["person_profile"]["labels"] is None and after["self_profile"]["labels"] is None
    assert after["person_profile"]["topics"] == [] and after["topics"]["total"] == 0
    assert after["person_profile"]["open_loops"] == [] and after["self_profile"]["owes"] == []
    _keep_out(conn, archive["ana"], out=False)
    assert _answers(who) == before  # nothing was deleted, so allowing it again brings all of it back


def test_a_reading_of_two_chats_keeps_its_scores_but_no_words_when_one_is_kept_out(archive, conn, gate_open):
    """Your own profile reads every chat: with one of them kept out, no quote can be told apart from it."""
    from tealeaves.mcp_server import server as s
    chat, mid = conn.execute("""SELECT ch.id, min(m.id) FROM chats ch JOIN messages m ON m.chat_id = ch.id
                                WHERE ch.counterpart_person_id = %s GROUP BY 1""", (archive["ben"],)).fetchone()
    other = conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash) VALUES (%s, now(), now(), %s, %s, 1, 1, 'b') RETURNING id""",
        (chat, mid, mid)).fetchone()[0]
    _finding(conn, "summary", {"summary": "They planned a hike"}, archive["ben"], other)
    conn.execute("""UPDATE findings SET payload = %s, input_ref = %s WHERE kind = 'self_profile'""",
                 (json.dumps({"curiosity": {"value": 0.6, "evidence": [other], "quote": "tell me more"}}),
                  json.dumps({"session_ids": [other, archive["session"]]})))
    conn.commit()
    got = s.self_profile()["labels"]
    assert got["ratings"]["curiosity"]["quote"] == "tell me more"
    assert "hike" in got["evidence_sessions"][str(other)]["summary"]
    _keep_out(conn, archive["ana"])  # read, though not cited
    got = s.self_profile()["labels"]
    assert got["ratings"] == {"curiosity": {"value": 0.6, "evidence": [other]}}
    assert list(got["evidence_sessions"]) == [str(other)] and "summary" not in got["evidence_sessions"][str(other)]


@pytest.mark.parametrize("read", [None, [999_999]], ids=["never recorded", "grouped again since"])
def test_what_cant_be_looked_up_is_left_out_while_a_chat_is_kept_out(archive, conn, gate_open, read):
    from tealeaves.mcp_server import server as s
    if read:
        _read(conn, archive["ana"], *read)
    assert s.topics()["total"] == 2
    _keep_out(conn, archive["ben"])
    assert s.topics()["total"] == 2  # someone else's chat changes nothing
    _keep_out(conn, archive["ana"])
    assert s.topics()["total"] == 0


def _reading(user):
    return {"big_five": {}, "communication_style": {}}


@pytest.mark.parametrize("job, kind", [("person_labels", "label"), ("self_profile", "self_profile")])
def test_the_job_retires_a_reading_of_a_chat_kept_out_and_makes_it_again(conn, job, kind):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    run = {"person_labels": llm_jobs.job_person_labels, "self_profile": llm_jobs.job_self_profile}[job]
    c = _cfg(analysis__label_min_words=1)
    scope = {"person_id": pid} if job == "person_labels" else {}

    def current():
        return conn.execute("SELECT count(*) FROM findings WHERE kind = %s AND superseded_by IS NULL",
                            (kind,)).fetchone()[0]

    run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope)
    assert current() == 1
    quiet = _cfg(analysis__label_min_words=10**9)  # someone quiet lately keeps their last reading
    assert "skipped" in run(_ctx(conn, llm=FakeLLM({job: _reading}), c=quiet), scope) and current() == 1
    _keep_out(conn, pid)
    assert "skipped" in run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope) and current() == 0
    _keep_out(conn, pid, out=False)
    run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope)
    assert current() == 1


def test_keeping_a_chat_out_has_your_own_profile_read_again(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    chat_id, _pid = _seed(conn, sessions=1)
    TestClient(app).post(f"/chats/{chat_id}/exclude", follow_redirects=False)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'self_profile' AND status = 'pending'").fetchone()[0] == 1
