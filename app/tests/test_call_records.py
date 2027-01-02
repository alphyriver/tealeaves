"""The record of a call from a connected app: what it asked for, and no words that it sent (mcp_server/tokens.py). All names are
made up. Needs DATABASE_URL (see conftest.py).
"""
import json
import logging
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_app_searches import people  # noqa: E402, F401 - a fixture
from test_cov_mcp_server import _call, _rollup, secrets  # noqa: E402, F401 - a fixture

from tealeaves.mcp_server import server, tokens  # noqa: E402

SECRET = "Zorbina Vexmar's operation"


@pytest.fixture()
def app(conn):
    tid, _v = tokens.create(conn, "laptop", list(tokens.TOOLS))
    conn.commit()
    return tokens.Caller(tid, "laptop", tuple(tokens.TOOLS))


def _args(conn) -> dict:
    return conn.execute("SELECT args FROM mcp_calls ORDER BY id DESC LIMIT 1").fetchone()[0]


def _everything(conn) -> str:
    """Every row of every table, as text."""
    tables = [t for t, in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    return "\n".join(str(r[0]) for t in tables for r in conn.execute(f'SELECT x::text FROM "{t}" x'))


def test_no_argument_of_any_tool_is_kept_as_text(conn, secrets, app, caplog):  # noqa: F811
    """Each argument that each tool has, with text in it, in a call that is recorded, whatever comes of it."""
    from tealeaves.mcp_server.server import server as mcp
    params = {t.name: list(t.parameters["properties"]) for t in mcp._tool_manager.list_tools()}
    assert set(params) == {*tokens.TOOLS, tokens.MESSAGES_TOOL} and {p for ps in params.values() for p in ps} <= tokens._ARGS
    for tool, names in params.items():
        for value in (SECRET, [SECRET], {SECRET: SECRET}, 81234567, "81234567", "1990-04-01"):
            tokens.record_call(conn, app, tool, {**dict.fromkeys(names, value), SECRET: value}, "ok")
            said = json.dumps(_args(conn))
            assert not re.search("orbina|operation|1234|1990", said), (tool, said)
            assert set(json.loads(said)) == {*names, "other"}


def test_a_searchs_words_are_nowhere_afterwards(people, conn, app, caplog):  # noqa: F811
    before = _everything(conn)
    conn.commit()
    typed = "quibbling wimbleton operation"
    with caplog.at_level(logging.DEBUG):
        assert not _call("search", {"query": typed}, app).is_error
        _call("list_people", {"cursor": typed, "made_up": typed}, app)
        for tool, args in (("search", {"query": {"a": typed}}), ("check_list", {"kind": typed}),
                           ("check_submit", {"task": typed, "answer": {typed: typed}, "model": typed})):
            with pytest.raises(Exception):
                _call(tool, args, app)
    assert "wimbleton" not in before + _everything(conn) + caplog.text
    assert conn.execute("SELECT args FROM mcp_calls ORDER BY id LIMIT 1").fetchone()[0] == {"query": {"characters": len(typed)}}


SENT = "qwibblezap"


@pytest.fixture()
def as_in_a_container(monkeypatch):
    """Log records made as logs.setup() has them."""
    from tealeaves import logs
    monkeypatch.setattr(logging, "_logRecordFactory", logs._record)


@pytest.mark.parametrize("method, params", [
    ("tools/call", {"name": SENT, "arguments": {SENT: SENT}}), ("tools/call", {"name": f"http://{SENT}:p@x/{SENT}", "arguments": {}}),
    ("tools/call", {"name": "search", "arguments": {"query": {SENT: SENT}}}), ("tools/call", {"name": "list_people", "arguments": {SENT: SENT}}),
    ("resources/read", {"uri": f"http://{SENT}/{SENT}"}), ("resources/read", {"uri": f"{SENT}:{SENT}"}), ("resources/subscribe", {"uri": f"http://{SENT}"}),
    ("prompts/get", {"name": SENT, "arguments": {SENT: SENT}}), (f"{SENT}/x", {"a": SENT}), ("logging/setLevel", {"level": SENT}),
    ("completion/complete", {"ref": {"type": "ref/prompt", "name": SENT}, "argument": {"name": SENT, "value": SENT}}),
    ("completion/complete", {"ref": {"type": "ref/resource", "uri": f"x://{SENT}"}, "argument": {"name": SENT, "value": SENT}}),
    ("subscriptions/listen", {"x": SENT}), ("initialize", {"protocolVersion": SENT, "clientInfo": SENT}),
    ("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": SENT, "version": SENT}}),
    (f"notifications/{SENT}", {"a": SENT}), ("notifications/progress", {"progressToken": SENT}), ("notifications/cancelled", {"requestId": SENT})])
@pytest.mark.parametrize("headers", [{}, {"Mcp-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call", "Mcp-Name": SENT}, {"Mcp-Session-Id": SENT}])
def test_nothing_that_an_app_sends_is_in_the_log(conn, secrets, caplog, as_in_a_container, method, params, headers):  # noqa: F811
    from starlette.testclient import TestClient
    from test_apps_page import MCP_HEADERS
    _tid, value = tokens.create(conn, "laptop", ["list_people", "search"])
    conn.commit()
    with caplog.at_level(logging.DEBUG, "mcp"), TestClient(server.build_app(), raise_server_exceptions=False) as mcp:
        ask = {"jsonrpc": "2.0", "method": method, "params": params} | ({} if method.startswith("notifications/") else {"id": SENT})
        mcp.post("/mcp", headers={**MCP_HEADERS, **headers, "Authorization": f"Bearer {value}"}, json=ask)
    assert SENT not in caplog.text and SENT not in "".join(str(r.args) + str(r.exc_text) for r in caplog.records if r.name.startswith("mcp"))


def test_a_line_of_the_mcp_library_keeps_its_own_words(caplog, as_in_a_container):
    log = logging.getLogger("mcp.server.test")
    with caplog.at_level(logging.INFO):
        log.info("Tool %r failed: %r", "list_people", SENT)
        log.info("%d of %-5.2f sessions for %s", 81234567, 1.5, SENT)
        log.info(f"Tool '{SENT}' failed")
        log.info(f"Error closing streams: {SENT}")
        log.info("100% done")
        log.info("%(name)s failed", {"name": SENT})
        log.info("StreamableHTTP session manager started")
    assert [r.getMessage() for r in caplog.records] == [
        "Tool list_people failed: (left out)", "(left out) of (left out) sessions for (left out)", "Tool ", "Error closing streams", "100% done",
        "a line that couldn't be read", "StreamableHTTP session manager started"]


def test_a_path_that_isnt_one_is_not_in_the_access_log():
    def line(path):
        r = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, '%s - "%s %s HTTP/%s" %d', ("10.0.0.1:5", "GET", path, "1.1", 404), None)
        assert server._known_paths(r)
        return r.getMessage()
    assert SENT not in line(f"/{SENT}") and line("/mcp") == '10.0.0.1:5 - "GET /mcp HTTP/1.1" 404'


def test_what_is_kept_says_what_the_call_was(people, conn, app):  # noqa: F811
    _rollup(conn, "person", conn.execute("SELECT max(id) FROM persons").fetchone()[0], 1, messages__sent=3, word_share=0.5)
    zorbina, quorlen = people["Zorbina Vexmar"], people["Quorlen Tibbsley"]
    for tool, args, line in (
            ("person_profile", {"person": zorbina, "window_days": 90}, f"person_profile, {zorbina}, window_days 90"),
            ("person_profile", {"person": "Person_987"}, "person_profile, person (10 characters)"),
            ("self_profile", {"compare_with": [zorbina, quorlen, "Zorbina"]},
             f"self_profile, compare_with {zorbina}, {quorlen}, (7 characters)"),
            ("get_metrics", {"metrics": ["messages", "word_share", "zorbina.sent"], "person": "Self", "period": "month"},
             "get_metrics, metrics messages, word_share, (12 characters), Self, period month"),
            ("open_loops", {"owner": "me", "status": "done", "cursor": "20", "person": "all"},
             "open_loops, owner me, status done, cursor 20, person all"),
            ("list_people", {"tracked_only": False, "limit": 5}, "list_people, tracked_only False, limit 5"),
            ("search", {"query": SECRET, "person": ""}, "search, query (26 characters)"),
            ("check_next", {"kind": "conversation labels", "batch": 3, "limit": 1}, "check_next, kind conversation labels, batch 3, limit 1"),
            ("check_submit", {"task": "C12.1", "answer": {"pick": "a"}, "model": "a model"},
             "check_submit, task C12.1, answer (13 characters), model (7 characters)"),
            ("list_people", {"zorbina": 1}, "list_people, something else (14 characters)")):
        tokens.record_call(conn, app, tool, args, "ok")
        kept = _args(conn)
        assert sorted(tokens.args_text(tool, kept).split(", ")) == sorted(line.split(", ")), kept
        assert tokens.kept_args(conn, kept, stored=True) == kept


def test_a_record_from_before_shows_no_text(people, conn):  # noqa: F811
    from test_apps_page import _client
    conn.execute("INSERT INTO mcp_calls (tool, args, status) VALUES ('search', %s, 'ok')", (json.dumps({"query": SECRET, "person": "all"}),))
    conn.commit()
    page = _client().get("/apps/calls").text
    assert "orbina" not in page and "search, query (26 characters), person all" in page


@pytest.mark.parametrize("how", ["forget", "delete the chat"])
def test_a_stand_in_goes_from_the_records_with_its_person(people, conn, app, how):  # noqa: F811
    from tealeaves import chats
    from tealeaves.privacy import forget
    gone, stays = people["Zorbina Vexmar"], people["Quorlen Tibbsley"]
    tokens.record_call(conn, app, "self_profile", {"compare_with": [gone, stays]}, "ok")
    tokens.record_call(conn, app, "summaries", {"person": gone}, "ok")
    pid = conn.execute("SELECT person_id FROM pseudonyms WHERE token = %s", (gone,)).fetchone()[0]
    if how == "forget":
        forget.forget(conn, pid)
    else:
        chat = conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (pid,)).fetchone()[0]
        chats.delete(conn, chat, keep_out=False)
        assert not conn.execute("SELECT 1 FROM persons WHERE id = %s", (pid,)).fetchone()
    first, second = (a for a, in conn.execute("SELECT args FROM mcp_calls ORDER BY id"))
    assert first == {"compare_with": [tokens.FORGOTTEN, stays]} and second == {"person": tokens.FORGOTTEN}
    assert tokens.args_text("summaries", tokens.kept_args(conn, second, stored=True)) == "summaries, someone forgotten"
    tokens.record_call(conn, app, "summaries", {"person": gone}, "ok")   # an app that still has it
    assert _args(conn) == {"person": {"characters": len(gone)}}


def test_the_records_from_before_lose_their_words(people, conn):  # noqa: F811
    """Migration 067, on records as they were made until then."""
    from importlib import resources
    sql = (resources.files("tealeaves.migrations") / "067_call_records.sql").read_text()
    zorbina = people["Zorbina Vexmar"]
    _rollup(conn, "all", None, 1, messages__sent=3)
    old = [{"query": SECRET, "person": zorbina}, {"person": "Person_987", "window_days": 90}, {"person": "Zorbina", "limit": 81234567},
           {"compare_with": [zorbina, "Zorbina", "Self"], "tracked_only": False}, {"metrics": ["messages", "zorbina"], "period": "week"},
           {"answer": {"why": SECRET}, "model": SECRET, "task": "C12.1"}, {SECRET: SECRET}, {"cursor": "20", "kind": "conversation labels"},
           {"owner": "me", "status": "open", "batch": 3, "person": None}, {}, {"query": {"characters": 26}},
           {"kind": SECRET, "cursor": SECRET, "owner": SECRET, "status": SECRET, "period": SECRET}]
    for args in old:
        conn.execute("INSERT INTO mcp_calls (tool, args, status, detail, size_bytes) VALUES ('search', %s, 'refused', 'why', 7)", (json.dumps(args),))

    def records():
        return conn.execute("SELECT args, to_jsonb(c) - 'args' FROM mcp_calls c ORDER BY id").fetchall()
    others = [rest for _a, rest in records()]
    conn.execute(sql)
    after = records()
    assert not re.search("orbina|operation|1234", json.dumps(after).replace(zorbina, "")) and [rest for _a, rest in after] == others
    n = len(SECRET)
    assert [a for a, _d in after[:5]] == [
        {"query": {"characters": n}, "person": zorbina}, {"person": {"characters": 10}, "window_days": 90},
        {"person": {"characters": 7}, "limit": {"characters": 8}},
        {"compare_with": [zorbina, {"characters": 7}, "Self"], "tracked_only": False},
        {"metrics": ["messages", {"characters": 7}], "period": "week"}]
    assert after[7][0] == old[7] and after[8][0] == old[8] and after[10][0] == old[10]
    assert all(tokens.kept_args(conn, a, stored=True) == a for a, _d in after)   # the page's own rule finds nothing more
    conn.commit()
    conn.execute(sql)
    assert records() == after


def test_why_an_old_answer_was_refused_loses_its_quotes(conn):
    """Migration 067: what stays is the sentence of the app, and every other reason as it was."""
    from importlib import resources
    start = "the answer doesn't match answer_schema"
    for status, detail in (("refused", f"{start}: '{SECRET}' is not one of ['first', 'second']"), ("refused", "not in this token's scope"),
                           ("ok", f"{start}: kept"), ("refused", None)):
        conn.execute("INSERT INTO mcp_calls (tool, args, status, detail) VALUES ('check_submit', %s, %s, %s)",
                     (json.dumps({"query": {"characters": 123456}}), status, detail))
    conn.execute((resources.files("tealeaves.migrations") / "067_call_records.sql").read_text())
    kept = conn.execute("SELECT detail, args FROM mcp_calls ORDER BY id").fetchall()
    assert [d for d, _a in kept] == [start, "not in this token's scope", f"{start}: kept", None]
    assert all(a["query"]["characters"] <= 99_999 for _d, a in kept)   # a length has no more digits than any other number


def test_what_postgres_notes_about_the_records_is_as_new_as_they_are(conn):
    """Migration 067 looks at the table again once it is done: pg_stats shows values of a column as they were when it last looked."""
    from importlib import resources
    conn.execute("""INSERT INTO mcp_calls (tool, args, status, detail)
                    SELECT 'people', jsonb_build_object('query', %s || g), 'refused', 'the answer doesn''t match answer_schema: ' || %s || g
                      FROM generate_series(1, 300) g""", (SECRET, SECRET))
    for column in ("args", "detail"):  # as at the time of 067, whatever a later migration says of them
        conn.execute(f"ALTER TABLE mcp_calls ALTER {column} SET STATISTICS 100")
    conn.execute("ANALYZE mcp_calls")
    noted = """SELECT count(*) FROM pg_stats WHERE tablename = 'mcp_calls'
                AND concat(histogram_bounds::text, most_common_vals::text) LIKE '%%' || %s || '%%'"""
    assert conn.execute(noted, (SECRET,)).fetchone()[0] == 2
    conn.execute((resources.files("tealeaves.migrations") / "067_call_records.sql").read_text())
    assert conn.execute(noted, (SECRET,)).fetchone()[0] == 0


def test_the_update_is_quick_with_many_records_and_metrics(conn):
    """Each record is compared with the names of metrics, not with every value of each."""
    from importlib import resources
    conn.execute("""INSERT INTO metric_rollups (scope, period, period_start, metric, value)
                    SELECT 'all', 'day', date '1900-01-01' + g, 'messages.received', 1 FROM generate_series(1, 30000) g""")
    # Postgres looked when there were none, and hasn't since. It keeps what it saw in an earlier test until that is cleared.
    conn.execute("""SELECT pg_clear_attribute_stats('public', 'mcp_calls', attname, false) FROM pg_attribute
                     WHERE attrelid = 'mcp_calls'::regclass AND attnum > 0 AND NOT attisdropped""")
    conn.execute("ANALYZE mcp_calls")
    conn.execute("""INSERT INTO mcp_calls (tool, args, status)
                    SELECT 'get_metrics', jsonb_build_object('metrics', jsonb_build_array('messages', 'nothing' || g)), 'ok'
                      FROM generate_series(1, 10000) g""")
    conn.execute("SET LOCAL statement_timeout = '20s'")
    conn.execute((resources.files("tealeaves.migrations") / "067_call_records.sql").read_text())
    assert conn.execute("SELECT DISTINCT args->'metrics'->>0, args->'metrics'->1->>'characters' IS NOT NULL FROM mcp_calls").fetchall() == [
        ("messages", True)]
