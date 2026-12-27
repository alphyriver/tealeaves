"""Labels the local model writes about people (issue #33).

Its ratings came with 2-3 word quotes, the same quote behind several traits, and confidence up to 0.9; the
MCP then returned evidence as bare session ids nothing could look up, and an empty values list.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves.analysis.llm_jobs import _clean_labels

SAMPLE = "(S1) honestly I think we should book the earlier train\\n(S2) haha ok fine, see you there at nine"
REFS = {"S1": 11, "S2": 12, "S3": 13}


def rating(evidence, quote, confidence=0.95, score=4):
    return {"score": score, "confidence": confidence, "evidence": evidence, "quote": quote}


def test_confidence_is_capped_by_how_many_sessions_back_it():
    res = {"big_five": {"openness": rating(["S1"], "I think we should book"),
                        "conscientiousness": rating(["S1", "S2"], "book the earlier train"),
                        "extraversion": rating(["S1", "S2", "S3"], "see you there at nine")}}
    out, _ = _clean_labels(res, REFS, False, SAMPLE)
    b5 = out["big_five"]
    assert (b5["openness"]["confidence"], b5["conscientiousness"]["confidence"],
            b5["extraversion"]["confidence"]) == (0.5, 0.7, 0.9)
    assert b5["openness"]["quote"] == "I think we should book"


def test_weak_quotes_lose_their_quote_and_most_confidence():
    res = {"communication_style": {
        "warmth": rating(["S1", "S2", "S3"], "haha ok"),                                  # too short
        "directness": rating(["S1", "S2", "S3"], "we must leave right now please"),       # not in the messages
        "verbosity": rating(["S1", "S2", "S3"], "honestly I think we should"),
        "formality": rating(["S1", "S2", "S3"], "Honestly, I think we should!"),          # reused
    }}
    out, _ = _clean_labels(res, REFS, False, SAMPLE)
    cs = out["communication_style"]
    for k in ("warmth", "directness", "formality"):
        assert cs[k]["confidence"] == 0.4 and "quote" not in cs[k], k
    assert cs["verbosity"]["confidence"] == 0.9 and cs["verbosity"]["quote"] == "honestly I think we should"
    assert cs["warmth"]["score"] == 4  # the rating stays; only its weight drops


def test_empty_lists_are_left_out():
    out, _ = _clean_labels({"values": [], "interests": []}, REFS, False, SAMPLE)
    assert "values" not in out and "interests" not in out


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_mcp_labels_say_what_each_evidence_session_was(conn):
    from psycopg.types.json import Jsonb

    from tealeaves.mcp_server.server import Read, _labels
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana', true) RETURNING id").fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'd1', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    started = datetime.now(timezone.utc) - timedelta(days=12)
    sid = conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                               message_count, gap_hours, content_hash)
                          VALUES (%s, %s, %s, 1, 2, 2, 6, 'h') RETURNING id""",
                       (chat, started, started + timedelta(hours=1))).fetchone()[0]

    def finding(kind, payload, session=None, person=None):
        conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, payload, session_id,
                                              person_id) VALUES (%s, %s, 'local', 'm', '2', %s, %s, %s)""",
                     (kind, f"{kind}|x", Jsonb(payload), session, person))
    finding("summary", {"summary": "Planned a trip to the coast."}, session=sid)
    finding("label", {"big_five": {"openness": {"score": 4, "confidence": 0.5, "evidence": [sid]}}, "values": []},
            person=pid)
    out = _labels(conn, "label", pid, Read())
    assert out["evidence_sessions"] == {str(sid): {"days_ago": 12, "summary": "Planned a trip to the coast."}}
    assert "values" not in out["ratings"]
