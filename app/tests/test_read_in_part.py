"""When a model read only part of a conversation, its result says so (#282): the counts kept on each finding and run,
and what the pages and the MCP tools say. The conversations are made up."""
import os
from datetime import timedelta

import pytest

pytest.importorskip("psycopg")

from test_cov_llm_jobs import NOW, FakeLLM, _ctx, _summarise  # noqa: E402
from test_cov_mcp_server import _token  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
PROMISE, CANCELLED = "I'll book the boat for Sunday", "forget the boat, it's called off"


def _long_chat(conn, said: dict[int, str], messages=201):
    """One conversation of `messages` messages a minute apart, with said[n] as message n, and its person."""
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    start = NOW - timedelta(days=2)
    msgs = [ParsedMessage(platform_message_id=str(n), sent_at=start + timedelta(minutes=n),
                          sender_platform_id="user1" if n % 2 else "user77", sender_name="Me" if n % 2 else "Ana",
                          body=said.get(n, f"small talk {n}")) for n in range(1, messages + 1)]
    _import(conn, "api", [ParsedChat(platform_chat_id="77", kind="direct", title="Ana", member_count=2,
                                     member_count_source="api", counterpart_platform_id="user77",
                                     counterpart_name="Ana", messages=msgs)])
    chat_id, pid = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = '77'").fetchone()
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    build_sessions(conn, chat_id, 3)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id, pid


def _reader(user: str) -> dict:
    """A stand-in for a careful model: it finds the promise, and drops it if it can read that it was called off."""
    if PROMISE not in user:
        return {"loops": []}
    return {"loops": [{"text": "book the boat", "owner": "Me", "session_ref": "S1", "kind": "promise",
                       "status": "dropped" if CANCELLED in user else "open"}]}


def _open_loops(conn, pid) -> dict:
    """Run the job as the worker does, with a run record of its result."""
    from tealeaves import runs
    from tealeaves.analysis import llm_jobs
    from tealeaves import config as cfg
    rid = runs.start(conn, "open_loops", cfg.Config.load(conn))
    res = llm_jobs.job_open_loops(_ctx(conn, llm=FakeLLM({"open_loops": _reader}), run_id=rid), {"person_id": pid})
    runs.finish(conn, rid, "done", res)
    conn.commit()
    return res


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return " ".join(TestClient(app).get(path).text.split())


def test_a_summary_of_a_long_conversation_keeps_what_it_read_and_the_pages_say_so(conn):
    chat_id, pid = _long_chat(conn, {})
    _ctx_, res = _summarise(conn, chat_id)
    ref, sid = conn.execute("SELECT input_ref, session_id FROM findings WHERE kind = 'summary'").fetchone()
    assert ref["read"] == {"original": 201, "selected": 200, "sent": 200}
    assert res["fit"] == "1 of 1 conversations read in part"
    assert res["read"] == {"conversations": 1, "in_part": 1, "original": 201, "selected": 200, "sent": 200}
    said = "from 200 of its 201 messages, without the middle"
    assert f"The summary was written {said}." in _page(f"/people/{pid}")
    assert f"written by your own model, {said}." in _page(f"/conversations/{sid}")
    # a summary from before the counts were kept says it from the messages it was made from
    conn.execute("UPDATE findings SET input_ref = input_ref - 'read' WHERE kind = 'summary'")
    conn.commit()
    assert f"The summary was written {said}." in _page(f"/people/{pid}")
    # messages that came in since weren't left out of the middle
    conn.execute("UPDATE sessions SET message_count = 206, content_hash = 'newer'")
    conn.commit()
    assert "The summary was written" not in _page(f"/people/{pid}")


def test_a_summary_of_a_whole_conversation_says_nothing(conn):
    chat_id, pid = _long_chat(conn, {}, messages=12)
    _c, res = _summarise(conn, chat_id)
    sid = conn.execute("SELECT id FROM sessions").fetchone()[0]
    assert "fit" not in res and res["read"]["in_part"] == 0
    assert "The summary was written from" not in _page(f"/people/{pid}")
    assert "written by your own model." in _page(f"/conversations/{sid}")


def test_a_cancellation_in_the_middle_leaves_the_promise_open_and_marked(conn):
    chat_id, pid = _long_chat(conn, {5: PROMISE, 100: CANCELLED})
    _summarise(conn, chat_id)
    res = _open_loops(conn, pid)
    assert res["read"] == {"conversations": 1, "in_part": 1, "original": 201, "selected": 120, "sent": 120}
    payload, ref = conn.execute("SELECT payload, input_ref FROM findings WHERE kind = 'open_loop'").fetchone()
    assert payload["status"] == "open" and ref["fit"]["sessions_shortened"] == 1
    assert ref["read"] == {"original": 201, "selected": 120, "sent": 120}
    said = ("The conversation was read in part: 120 of its 201 messages, without the middle. "
            "A later change there may be missing.")
    for path in (f"/people/{pid}", "/you", "/you/follow-ups"):
        assert said in _page(path), path
    assert "The one conversation searched was too long to read whole." in _page(f"/people/{pid}")


def test_a_promise_in_the_middle_is_not_found_and_the_person_page_says_what_was_not_read(conn):
    chat_id, pid = _long_chat(conn, {100: PROMISE})
    _summarise(conn, chat_id)
    assert _open_loops(conn, pid)["loops"] == 0
    page = _page(f"/people/{pid}")
    assert "Nothing left open was found." in page and "too long to read whole" in page
    conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (pid,))  # nothing is searched for any more
    conn.commit()
    assert "too long to read whole" not in _page(f"/people/{pid}")


def test_a_short_conversation_is_read_whole_and_nothing_is_said(conn):
    chat_id, pid = _long_chat(conn, {5: PROMISE, 60: CANCELLED}, messages=100)
    _summarise(conn, chat_id)
    assert _open_loops(conn, pid)["read"]["in_part"] == 0
    assert conn.execute("SELECT payload->>'status' FROM findings WHERE kind = 'open_loop'").fetchone()[0] == "dropped"
    page = _page(f"/people/{pid}")
    assert "read in part" not in page and "too long to read whole" not in page


def test_one_message_too_long_for_the_model_counts_as_read_in_part(conn):
    from test_token_budget import SmallLLM
    chat_id, pid = _long_chat(conn, {1: "word " * 4000}, messages=2)
    _summarise(conn, chat_id, llm=SmallLLM(2300))
    read = conn.execute("SELECT input_ref->'read' FROM findings WHERE kind = 'summary'").fetchone()[0]
    assert read == {"original": 2, "selected": 2, "sent": 2, "cut": True}
    assert "The summary was written from part of its text, as one message was too long." in _page(f"/people/{pid}")


def test_the_mcp_tools_give_the_messages_read(conn, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    from tealeaves.mcp_server import server
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, pid = _long_chat(conn, {5: PROMISE, 100: CANCELLED})
    _summarise(conn, chat_id)
    _open_loops(conn, pid)
    item = server.summaries()["summaries"][0]
    assert (item["messages"], item["messages_read"]) == (201, 200)
    loop = server.open_loops(_token(conn, pid))["loops"][0]
    assert (loop["conversation_messages"], loop["messages_read"]) == (201, 120)
