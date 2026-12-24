"""#38: Claude rates the politeness of each side of English conversations through the MCP work queue, from the
pseudonymised conversation, and the politeness word list (Danescu-Niculescu-Mizil et al. 2013) is checked against
it: a word list stays descriptive until the two can be compared, then agrees or disagrees per side. The privacy test
uses test_check_jobs' person with a distinctive name and a nickname."""
import json
import os
from datetime import timedelta

import pytest

pytest.importorskip("psycopg")

from test_check_jobs import SECRETS, T0, _archive, _as, _caller, _cfg  # noqa: E402

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
ONLY_POLITENESS = {"check_labels": "none", "check_short": "none", "check_pairs": "none", "check_traits": "none",
                   "check_politeness": "mcp"}
# Your messages, from plain to very polite: each level adds a strategy from the word list
LEVELS = ["the train leaves at nine", "hello, the train leaves at nine", "thanks, the train leaves at nine",
          "hello, thanks so much, the train leaves at nine",
          "hello, thanks so much, sorry, the train leaves at nine",
          "hello, thanks so much, sorry, could you please check when the train leaves"]


@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Tasks go out only while the privacy gate is open (#3)."""


@pytest.fixture()
def keys(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from test_check_jobs import BASE_YAML, _routes
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(BASE_YAML + "analysis:\n" + _routes(**ONLY_POLITENESS)
                                          + "  outside:\n    require_preview: never\n")
    return tmp_path


def _levels_archive(conn, n=6):
    """n conversations of six messages: your three at politeness level k, theirs at level n-1-k, all in English."""
    from tealeaves import config as cfg
    from tealeaves.importers.common import word_count
    me = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Test Owner', true) RETURNING id"
                      ).fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana Example', true) RETURNING id"
                       ).fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'p', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    sessions = []
    for k in range(n):
        start = T0 + timedelta(days=k)
        ids = []
        for j in range(6):
            mine = j % 2 == 0
            body = LEVELS[k if mine else n - 1 - k]
            ids.append(conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body,
                                         word_count) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (chat, f"{k}-{j}", me if mine else pid, mine, start + timedelta(minutes=j), body,
                 word_count(body))).fetchone()[0])
        sessions.append(conn.execute(
            """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                     gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, 6, 1, 'h') RETURNING id""",
            (chat, start, start + timedelta(minutes=6), ids[0], ids[-1])).fetchone()[0])
    conn.commit()
    return sessions


def _rate(conn, bid, rating):
    """Claude's rating of every item in a batch: rating(session id) -> (yours, theirs)."""
    from tealeaves import checks
    for iid, sid in conn.execute("SELECT id, session_id FROM check_items WHERE batch_id = %s ORDER BY position",
                                 (bid,)).fetchall():
        me, them = rating(sid)
        checks.record_reviewer(conn, bid, iid, {"politeness_me": me, "politeness_them": them}, "reviewer-test",
                             "check_politeness.v1", None)


# ---------------------------------------------------------------- no database

def test_the_answer_schema_holds_each_side_from_1_to_5():
    import jsonschema
    from tealeaves import check_jobs
    schema = check_jobs.SCHEMAS["check_politeness"]
    jsonschema.validate({"politeness_me": 1, "politeness_them": 5}, schema)
    for bad in ({"politeness_me": 0, "politeness_them": 3}, {"politeness_me": 3, "politeness_them": 6},
                {"politeness_me": 3}, {"politeness_me": 2.5, "politeness_them": 3}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)
    assert check_jobs.KINDS["check_politeness"].value({"politeness_me": 4, "politeness_them": 2}) == \
        {"politeness_me": 4, "politeness_them": 2}


# ---------------------------------------------------------------- with the database

@needs_db
def test_each_sides_word_list_score_is_the_mean_of_its_english_messages(conn):
    from tealeaves import checks
    from tealeaves.analysis import wording
    sessions = _levels_archive(conn)
    got = checks.politeness_scores(conn, sessions[1])
    assert got["politeness_me"]["messages"] == got["politeness_them"]["messages"] == 3
    assert got["politeness_me"]["score"] == pytest.approx(wording.politeness(wording.strategies(LEVELS[1])))
    mine = [checks.politeness_scores(conn, s)["politeness_me"]["score"] for s in sessions]
    assert mine == sorted(mine) and len(set(mine)) == len(mine)  # the levels really do rise
    conn.execute("UPDATE messages SET body = '我们明天一起去吃饭吧' WHERE is_me AND sent_at::date = %s",
                 ((T0 + timedelta(days=2)).date(),))
    assert checks.politeness_scores(conn, sessions[2])["politeness_me"] == {"score": None, "messages": 0}


@needs_db
def test_a_batch_takes_english_conversations_where_both_sides_wrote(conn):
    from tealeaves import checks
    with pytest.raises(checks.CheckError, match="English messages or more"):
        checks.create_politeness_batch(conn)
    arch = _archive(conn)  # three long conversations, three of two messages
    bid = checks.create_politeness_batch(conn, seed=1)
    batch = checks.get_batch(conn, bid)
    assert batch["reviewer"] and batch["kind"] == "politeness" and batch["unit"] == "conversations"
    assert batch["title"] == "The reviewing model's labels: politeness in 3 conversations"
    rows = conn.execute("SELECT session_id, person_ids, subject FROM check_items WHERE batch_id = %s",
                        (bid,)).fetchall()
    assert {r[0] for r in rows} == set(arch["sessions"]) and all(r[1] == [arch["pid"]] for r in rows)
    assert checks.unit_words(batch) == "0 of 3 conversations rated"


@needs_db
def test_outside_rates_over_mcp_from_the_conversation_and_no_real_name_is_served(conn, keys):
    from tealeaves import check_jobs, checks
    from tealeaves.analysis import llm_jobs
    from tealeaves.mcp_server import server
    _archive(conn)
    out = check_jobs.start(conn, _cfg(analysis__routes=ONLY_POLITENESS))
    assert out["check_politeness"].startswith("batch ")
    conn.commit()
    caller = _caller(conn)
    listed = _as(caller, server.work_list)["batches"]
    assert [(b["kind"], b["to_label"]) for b in listed] == [("politeness rating", 3)]
    got = _as(caller, server.work_next, kind="politeness rating", limit=3)
    assert len(got["tasks"]) == 3
    task = got["tasks"][0]
    assert set(task) == {"task", "kind", "instructions", "answer_schema", "conversation"}
    assert task["instructions"] == llm_jobs.fill(llm_jobs.load_prompt("check_politeness")[1], owner="Self")
    assert json.dumps(task["answer_schema"], sort_keys=True) == \
        json.dumps(check_jobs.SCHEMAS["check_politeness"], sort_keys=True)
    text = json.dumps(got, ensure_ascii=False).lower()
    for secret in SECRETS:
        assert secret.lower() not in text
    with pytest.raises(server.Refused, match="answer_schema"):
        _as(caller, server.work_submit, task["task"], {"politeness_me": 6, "politeness_them": 3})
    for t in got["tasks"]:
        _as(caller, server.work_submit, t["task"], {"politeness_me": 4, "politeness_them": 3}, model="example-reviewer-1")
    answer, by, model, version = conn.execute(
        "SELECT answer, labelled_by, label_model, prompt_version FROM check_items LIMIT 1").fetchone()
    assert answer == {"politeness_me": 4, "politeness_them": 3}
    assert (by, model) == ("reviewer", "example-reviewer-1") and version.endswith("v1")
    assert checks.get_batch(conn, listed[0]["batch"])["finished"]
    logged = " ".join(w for (w,) in conn.execute("SELECT what FROM outbound_log").fetchall()).lower()
    assert not any(s.lower() in logged for s in SECRETS)


@needs_db
def test_agreement_per_side_needs_five_conversations_and_sets_the_word_lists_status(conn):
    from tealeaves import check_status as cs
    from tealeaves import checks
    assert cs.compute(conn)["politeness_words"] == {"status": "descriptive", "figure": None}
    sessions = _levels_archive(conn)
    level = {sid: k for k, sid in enumerate(sessions)}
    few = checks.create_politeness_batch(conn, n=4, seed=1)
    _rate(conn, few, lambda sid: (1 + level[sid] * 4 // 5, 1 + level[sid] * 4 // 5))
    res = checks.politeness_agreement(conn, few)
    assert res["conversations"] == 4 and all(s["rho"] is None and s["agree"] is None for s in res["sides"])
    assert cs.compute(conn)["politeness_words"]["status"] == "descriptive"  # too few to compare: still descriptive
    # six conversations: Claude follows the word list on your side, and goes the other way on theirs
    both = checks.create_politeness_batch(conn, n=6, seed=2)
    _rate(conn, both, lambda sid: (1 + level[sid] * 4 // 5, 1 + level[sid] * 4 // 5))
    sides = {s["key"]: s for s in checks.politeness_agreement(conn, both)["sides"]}
    assert sides["politeness_me"]["agree"] is True and sides["politeness_me"]["rho"] > 0.9
    assert sides["politeness_them"]["agree"] is False and sides["politeness_them"]["rho"] < -0.9
    s = cs.compute(conn)["politeness_words"]
    assert s["status"] == "disagree" and [c["field"] for c in s["figure"]["checks"]] == \
        ["politeness_me", "politeness_them"]
    assert {c["unit"] for c in s["figure"]["checks"]} == {"conversations"}
    conn.execute("UPDATE check_items SET answer = jsonb_set(answer, '{politeness_them}', "
                 "to_jsonb(6 - (answer->>'politeness_them')::int)) WHERE batch_id = %s", (both,))
    assert cs.compute(conn)["politeness_words"]["status"] == "agree"
    # both sides now have the same figure: the table names each side, so neither is dropped as a repeat
    fig = {r["key"]: r for r in cs.table(cs.compute(conn))}["politeness_words"]["figure"]
    assert fig.startswith("your messages: rank agreement ") and "; their messages: rank agreement " in fig
    cs.refresh(conn)
    line = cs.line(cs.latest(conn), cs.PERSON_SECTIONS["wording"])
    assert line["status"] == "agree"
    assert line["text"].startswith("Models agree on politeness in English messages. The word list against "
                                   "the reviewing model, via MCP (reviewer-test, as the client reported it), over 6 conversations.")
    assert line["text"].endswith("Values words and what the words are about are descriptive.")


@needs_db
def test_the_checks_page_shows_each_sides_agreement(conn, keys):
    from fastapi.testclient import TestClient
    from tealeaves import checks
    from tealeaves.api.app import app
    sessions = _levels_archive(conn)
    level = {sid: k for k, sid in enumerate(sessions)}
    client = TestClient(app)
    assert "The reviewing model's labels: politeness in 40 conversations" in client.get("/checks").text  # not started yet
    bid = checks.create_politeness_batch(conn, n=6, seed=1)
    _rate(conn, bid, lambda sid: (1 + level[sid] * 4 // 5, 3))
    conn.commit()
    page = client.get(f"/checks/{bid}").text
    assert "The reviewing model&#39;s ratings against the politeness word list" in page or \
        "The reviewing model's ratings against the politeness word list" in page
    assert "<td>Your messages</td>" in page and "<td>Agree</td>" in page
    assert "<td>Their messages</td>" in page and "No figure: the scores do not vary" in page  # all a 3
    assert "Rated by the reviewing model through the MCP server (reviewer-test" in page
    assert "Danescu-Niculescu-Mizil" in page and "6 of 6 conversations rated" in page
