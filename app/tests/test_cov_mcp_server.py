"""The MCP server's tools, scopes and limits (mcp_server/server.py, tokens.py).

Every tool's answer uses stand-ins (Person_001, Self) and never a real name, even where a finding's text holds
one; excluded people never show; a token can only list and call the tools in its scope, and failed calls are
recorded too; each token has its own rate limit; the server stays down when mcp.enabled is false.
Needs DATABASE_URL (see conftest.py).
"""
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone

import anyio
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NAMES = ("Ana Example", "Ben Example", "Cleo Example", "Test Owner")
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "MCP-Protocol-Version": "2025-06-18"}


@pytest.fixture(autouse=True)
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    return tmp_path


def _person(conn, name, **flags):
    cols = ", ".join(["display_name", *flags])
    marks = ", ".join(["%s"] * (1 + len(flags)))
    return conn.execute(f"INSERT INTO persons ({cols}) VALUES ({marks}) RETURNING id",
                        (name, *flags.values())).fetchone()[0]


def _today() -> date:
    """The day in the app's time zone, which is UTC in the tests: the machine's own can be another one (#662)."""
    return datetime.now(timezone.utc).date()


def _week(weeks_ago):
    today = _today()
    return today - timedelta(days=today.weekday()) - timedelta(weeks=weeks_ago)


def _rollup(conn, scope, pid, weeks_ago, period="week", **metrics):
    for metric, value in metrics.items():
        conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                        VALUES (%s, %s, %s, %s, %s, %s)""",
                     (pid, scope, period, _week(weeks_ago), metric.replace("__", "."), value))


def _finding(conn, kind, payload, person=None, session=None, confidence=None):
    return conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload, confidence)
           VALUES (%s, %s, %s, %s, 'local', 'local-reader', 'v1', %s, %s) RETURNING id""",
        (kind, f"{kind}|{person}|{session}", person, session, json.dumps(payload), confidence)).fetchone()[0]


@pytest.fixture()
def archive(conn):
    from tealeaves import config as cfg
    me = _person(conn, "Test Owner", tracked=True)
    cfg.set_state(conn, "me_person_id", me)
    ana = _person(conn, "Ana Example", tracked=True)
    ben = _person(conn, "Ben Example", tracked=True)
    cleo = _person(conn, "Cleo Example", tracked=True, excluded=True)
    now = datetime.now(timezone.utc)
    chats = {}
    for pid in (ana, ben, cleo):
        chats[pid] = conn.execute(
            """INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
               VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (f"d{pid}", pid)).fetchone()[0]
        ids = [conn.execute(
            """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
               VALUES (%s, %s, %s, %s, %s, 'hi') RETURNING id""",
            (chats[pid], f"{pid}-{i}", me if i % 2 else pid, bool(i % 2), now - timedelta(days=3, minutes=i))).fetchone()[0]
            for i in range(4)]
    sess = conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, 4, 1, 'h') RETURNING id""",
        (chats[ana], now - timedelta(days=10), now - timedelta(days=10), ids[0], ids[-1])).fetchone()[0]
    _finding(conn, "summary", {"summary": "Ana Example and Test Owner planned dinner"}, ana, sess)
    _finding(conn, "label", {"warmth": {"value": 0.8, "evidence": [sess], "quote": "thanks Ana Example"},
                             "humour": {}, "notes": "",
                             "traits": [{"name": "patient", "evidence": [sess, "not-an-id"]}]}, ana, confidence=0.7)
    _finding(conn, "self_profile", {"curiosity": {"value": 0.6, "evidence": [sess]}}, me, confidence=0.5)
    for name, count in (("dinner with Ana Example", 3), ("work", 5)):
        _finding(conn, "topic", {"name": name, "count": count,
                                 "last_seen": (now - timedelta(days=4)).isoformat()}, ana)
    _finding(conn, "open_loop", {"text": "Ana Example sends the photos", "owner": "them", "status": "open",
                                 "kind": "promise"}, ana, sess)
    _finding(conn, "open_loop", {"text": "book a table for Ana Example", "owner": "me", "status": "open",
                                 "kind": "plan"}, ana, sess)
    _finding(conn, "open_loop", {"text": "ask Ben Example about the trip", "owner": "me", "status": "done",
                                 "kind": "question"}, ben)
    _finding(conn, "open_loop", {"text": "Cleo Example owes a reply", "owner": "them", "status": "open",
                                 "kind": "question"}, cleo)
    # weekly rollups: two weeks for Ana, one for Ben, one for Cleo (excluded)
    _rollup(conn, "person", ana, 1, messages__sent=10, messages__received=20, words__sent=50, words__received=150,
            sessions=4, sessions_started_by_me=1, emoji__sent=5, formal__sent=2, informal__sent=8,
            scored__sent=10, sentiment_mean__sent=0.5, style_matching=0.9, questions__sent=2,
            turns__received=9, reply_latency_median__received=60)
    _rollup(conn, "person", ana, 2, messages__sent=10, words__sent=50, sessions=1, scored__sent=30,
            sentiment_mean__sent=-0.5, style_matching=0.4, turns__received=1, reply_latency_median__received=9000)
    _rollup(conn, "person", ben, 1, messages__sent=10, words__sent=200, emoji__sent=0, formal__sent=9,
            informal__sent=1, sessions=1, style_matching=0.5)
    _rollup(conn, "person", cleo, 1, messages__sent=30, words__sent=30)
    _rollup(conn, "all", None, 1, messages__sent=60, messages__received=40, sessions=6)
    _rollup(conn, "self", me, 1, messages__sent=60)
    _rollup(conn, "all", None, 0, period="day", messages__sent=3)
    conn.commit()
    return {"me": me, "ana": ana, "ben": ben, "cleo": cleo, "session": sess}


def _token(conn, pid):
    """The stand-in the server gives this person (made on first use)."""
    from tealeaves import config as cfg
    from tealeaves.privacy.anonymiser import Anonymiser
    tok = Anonymiser(conn, cfg.Config.load(conn)).person_token(pid)
    conn.commit()
    return tok


def _no_names(payload):
    text = json.dumps(payload, ensure_ascii=False)
    for name in NAMES:
        for part in name.split():
            if part != "Test" and part != "Example":
                assert part not in text, f"{part!r} leaked: {text[:300]}"
    return text


def test_person_profile_gives_metrics_labels_topics_and_loops_with_stand_ins(archive, conn, gate_open):
    from tealeaves.mcp_server.server import person_profile
    tok = _token(conn, archive["ana"])
    out = person_profile(tok, window_days=90)
    text = _no_names(out)
    assert out["person"] == tok and out["last_contact_days_ago"] == 3
    m = out["metrics"]
    assert m["messages.sent"] == 20 and m["sessions"] == 5
    assert m["initiation_ratio"] == round(1 / 5, 3)
    assert m["word_share"] == round(100 / 250, 3)
    assert m["emoji_rate.sent"] == round(100 * 5 / 100, 3)
    assert m["question_ratio.sent"] == round(2 / 20, 3)
    assert m["sentiment_mean.sent"] == round((0.5 * 10 - 0.5 * 30) / 40, 3)  # weighted by scored messages
    assert m["style_matching"] == round((0.9 * 4 + 0.4 * 1) / 5, 3)
    assert m["reply_latency_median.received"] == 60  # the week with 9 replies outweighs the one with 1
    labels = out["labels"]
    assert labels["overall_confidence"] == pytest.approx(0.7) and labels["made_by"] == "local"
    assert "humour" not in labels["ratings"] and "notes" not in labels["ratings"]  # empty ratings dropped
    assert labels["ratings"]["traits"][0]["name"] == "patient"
    ev = labels["evidence_sessions"][str(archive["session"])]
    assert ev["days_ago"] == 10 and "planned dinner" in ev["summary"]
    assert [t["topic"].split()[0] for t in out["topics"]] == ["work", "dinner"]  # busiest first
    assert out["topics"][0]["last_seen_days_ago"] == 4
    assert {lp["owed_by"] for lp in out["open_loops"]} == {"Self", "them"}
    assert all(lp["person"] == tok and lp["age_days"] == 10 for lp in out["open_loops"])
    assert "Person_" in text
    logged = conn.execute("SELECT destination, purpose FROM outbound_log").fetchall()
    assert logged == [("mcp", "mcp:person_profile")]


def test_a_person_with_no_labels_or_topics_yet(archive, conn):
    from tealeaves.mcp_server.server import person_profile
    out = person_profile(_token(conn, archive["ben"]), window_days=5000)  # capped at ten years
    assert out["labels"] is None and out["topics"] == [] and out["open_loops"] == []
    assert out["metrics"]["messages.sent"] == 10


@pytest.mark.parametrize("who", ["Person_999", "Self", "cleo"])
def test_person_profile_refuses_unknown_self_and_excluded(archive, conn, who):
    from tealeaves.mcp_server.server import person_profile
    token = _token(conn, archive["cleo"]) if who == "cleo" else who
    assert person_profile(token) == {"error": "unknown person token"}


def test_a_label_without_any_summary_says_so(archive, conn, gate_open):
    from tealeaves.mcp_server.server import person_profile
    conn.execute("DELETE FROM findings WHERE kind = 'summary'")
    conn.commit()
    out = person_profile(_token(conn, archive["ana"]))
    (ev,) = out["labels"]["evidence_sessions"].values()
    assert ev["summary"] == "not summarised yet"


def test_self_profile_compares_style_and_lists_what_self_owes(archive, conn, gate_open):
    from tealeaves.mcp_server.server import self_profile
    ana, ben = _token(conn, archive["ana"]), _token(conn, archive["ben"])
    out = self_profile(window_days=90)
    _no_names(out)
    shift = out["style_shift_by_contact"]
    assert set(shift) == {ana, ben}  # Cleo is excluded
    assert shift[ana]["msg_length"] == 5.0 and shift[ben]["msg_length"] == 20.0
    # averages over everyone in the window, Cleo's messages included in the baseline
    assert shift[ana]["msg_length_diff"] == round(5.0 - 330 / 60, 3)
    assert shift[ana]["formality"] == 0.2 and shift[ben]["formality"] == 0.9
    assert shift[ana]["formality_diff"] == round(0.2 - 11 / 20, 3)
    assert shift[ana]["style_matching"] == round((0.9 * 4 + 0.4) / 5, 3)
    assert "style_matching_diff" in shift[ben]
    (owed,) = out["owes"]  # Ben's question is done; the others are owed by them
    assert owed["text"] == f"book a table for {ana}" and owed["person"] == ana  # the name in the text is replaced
    assert all(o["owed_by"] == "Self" and o["status"] == "open" for o in out["owes"])
    assert out["metrics_all_chats_sent_side"] == {"messages.sent": 60, "sessions": 6}
    assert out["labels"]["ratings"]["curiosity"]["value"] == 0.6
    only_ben = self_profile(window_days=90, compare_with=[ben, "Person_404"])["style_shift_by_contact"]
    assert set(only_ben) == {ben}


def test_self_profile_reports_the_formality_model_once_it_agrees_better(archive, conn):
    """#18: the word list until the model's check agrees with the reviewing model better; then the model's all-time figures."""
    from psycopg.types.json import Jsonb
    from tealeaves.mcp_server.server import self_profile
    ana, ben = _token(conn, archive["ana"]), _token(conn, archive["ben"])
    assert "a word list" in self_profile(window_days=90)["style_notes"]
    for metric, status, rho in (("formality_words", "agree", 0.6), ("formality_model", "agree", 0.8)):
        conn.execute("INSERT INTO metric_status (metric, status, figure) VALUES (%s, %s, %s)",
                     (metric, status, Jsonb({"rater": "the reviewing model, via MCP", "checks": [{"rho": rho, "n": 6}]})))
    for pid, value, diff in ((archive["ana"], 0.3, -0.1), (archive["ben"], 0.7, 0.3)):
        for metric, v in (("formality_model", value), ("formality_model_diff", diff)):
            conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                            VALUES ('self_by_person', %s, 'all', '1970-01-01', %s, %s)""", (pid, metric, v))
    conn.commit()
    out = self_profile(window_days=90)
    shift = out["style_shift_by_contact"]
    assert (shift[ana]["formality"], shift[ana]["formality_diff"]) == (0.3, -0.1)
    assert (shift[ben]["formality"], shift[ben]["formality_diff"]) == (0.7, 0.3)
    assert "classifier model" in out["style_notes"] and "over all time" in out["style_notes"]


def test_style_shift_is_empty_without_messages_from_self(conn):
    from tealeaves import config as cfg
    from tealeaves.mcp_server.server import _style_shift
    from tealeaves.privacy.anonymiser import Anonymiser
    assert _style_shift(conn, Anonymiser(conn, cfg.Config.load(conn)), _today() - timedelta(days=30), None) == {}


def test_get_metrics_for_a_person_self_and_everyone(archive, conn):
    from tealeaves.mcp_server.server import get_metrics
    tok = _token(conn, archive["ana"])
    out = get_metrics(["messages"], person=tok, window_days=30)
    _no_names(out)
    assert set(out["series"]) == {"messages.sent", "messages.received"}  # a bare name means both directions
    assert out["series"]["messages.sent"] == [{"days_ago": (_today() - _week(w)).days, "value": 10.0}
                                              for w in (2, 1)]  # oldest first
    assert get_metrics(["messages.sent"], person="Self")["series"]["messages.sent"][0]["value"] == 60
    daily = get_metrics(["messages.sent"], person="all", period="day")
    assert daily["period"] == "day" and daily["series"]["messages.sent"][0]["days_ago"] == (_today() - _week(0)).days
    assert get_metrics(["sessions"], period="fortnight")["period"] == "week"
    assert get_metrics(["messages.sent"], person="Person_404") == {"error": "unknown person token"}
    assert get_metrics(["messages.sent"], person=_token(conn, archive["cleo"])) == {"error": "unknown person token"}


def test_open_loops_filters_and_never_shows_excluded_people(archive, conn, gate_open):
    from tealeaves.mcp_server.server import open_loops
    everything = open_loops(person="all", owner="any", status="any")
    text = _no_names(everything)
    assert len(everything["loops"]) == 3 and "owes a reply" not in text
    assert [lp["text"] for lp in open_loops(owner="me")["loops"]] == [
        lp["text"] for lp in everything["loops"] if lp["owed_by"] == "Self" and lp["status"] == "open"]
    ben = _token(conn, archive["ben"])
    (done,) = open_loops(person=ben, owner="nonsense", status="done")["loops"]
    assert done["person"] == ben and done["age_days"] is None and done["kind"] == "question"
    assert open_loops(person=ben, status="weird")["loops"] == []  # an unknown status means open
    assert open_loops(person="Person_404") == {"error": "unknown person token"}


def test_list_people_uses_stand_ins_only(archive, conn):
    from tealeaves.mcp_server.server import list_people
    out = list_people(tracked_only=False, limit=0)
    _no_names(out)
    assert len(out["people"]) == 1 and out["total"] == 2  # limit is at least 1; Cleo and Self never listed
    assert all(p["person"].startswith("Person_") for p in out["people"])


def test_model_sweep_catches_a_name_the_other_passes_missed(archive, conn, monkeypatch, gate_open):
    import tealeaves.llm
    from tealeaves.mcp_server.server import open_loops
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.llm_sweep_mcp', 'true', 'ui')")
    _finding(conn, "open_loop", {"text": "Zorvath Quillby will call", "owner": "them", "status": "open"},
             archive["ana"])
    conn.commit()

    closed = []

    class Sweep:
        def __init__(self, c, conn=None):
            self.http = type("Http", (), {"close": lambda self: closed.append(1)})()

        def complete_json(self, job_type, messages, schema=None, route=None, with_names=True):
            text = messages[-1]["content"]
            return {"items": [{"text": "Zorvath Quillby", "kind": "person"}] if "Zorvath" in text else []}

    monkeypatch.setattr(tealeaves.llm, "LLM", Sweep)
    text = json.dumps(open_loops())
    assert "Zorvath" not in text and "will call" in text and closed == [1]


def test_weighted_median_and_combine_edge_cases():
    from tealeaves.mcp_server.server import _combine, _weighted_median
    assert _weighted_median([(5.0, 1.0), (1.0, 1.0), (100.0, 1.0)]) == 5.0
    assert _weighted_median([(3.0, 1.0)]) == 3.0
    assert _combine([]) == {}
    w = date(2026, 1, 5)
    out = _combine([("messages.sent", w, 0.0), ("words.sent", w, 0.0), ("sessions", w, 0.0)])
    assert "initiation_ratio" not in out and "word_share" not in out and "question_ratio.sent" not in out


# ---- scopes, call records and auth ----

def _call(name, args, caller):
    from tealeaves.mcp_server import server, tokens

    async def go():
        mark = tokens.CURRENT.set(caller)
        try:
            return await server.server.call_tool(name, args)
        finally:
            tokens.CURRENT.reset(mark)

    return anyio.run(go)


def _list(caller):
    from tealeaves.mcp_server import server, tokens

    async def go():
        mark = tokens.CURRENT.set(caller)
        try:
            return [t.name for t in await server.server.list_tools()]
        finally:
            tokens.CURRENT.reset(mark)

    return anyio.run(go)


def test_a_token_lists_and_calls_only_its_scope(archive, conn):
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves.mcp_server import tokens
    tid, _v = tokens.create(conn, "phone", ["open_loops"])
    conn.commit()
    caller = tokens.Caller(tid, "phone", ("open_loops",))
    assert _list(caller) == ["open_loops"]
    assert _list(None) == []  # no caller, no tools
    for tool in tokens.TOOLS:
        if tool == "open_loops":
            continue
        with pytest.raises(ToolError, match="may not use"):
            _call(tool, {}, caller)
    with pytest.raises(ToolError):
        _call("delete_everything", {}, caller)  # not a tool: refused, not recorded
    with pytest.raises(ToolError):
        _call("open_loops", {}, None)
    res = _call("open_loops", {"person": "all"}, caller)
    assert not res.is_error
    rows = conn.execute("SELECT tool, status, detail FROM mcp_calls ORDER BY id").fetchall()
    refused = len(tokens.TOOLS) - 1
    assert [r[1] for r in rows] == ["refused"] * refused + ["ok"]
    assert all(r[2] == "not in this token's scope" for r in rows[:refused])
    assert "delete_everything" not in {r[0] for r in rows}


def test_a_failing_call_is_recorded_as_failed(archive, conn):
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves.mcp_server import tokens
    tid, _v = tokens.create(conn, "laptop", list(tokens.TOOLS))
    conn.commit()
    caller = tokens.Caller(tid, "laptop", tuple(tokens.TOOLS))
    with pytest.raises(ToolError):
        _call("person_profile", {"person": "Person_001", "window_days": "a lot"}, caller)
    row = conn.execute("SELECT tool, status, detail, size_bytes FROM mcp_calls").fetchone()
    assert row[:3] == ("person_profile", "failed", "ToolError") and row[3] is None


def test_a_call_record_that_cannot_be_written_is_logged_not_raised(monkeypatch, caplog):
    from tealeaves.mcp_server import server, tokens

    def broken(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(tokens, "record_call", broken)
    with caplog.at_level(logging.ERROR, logger="tealeaves.mcp_server.server"):
        server._record(None, "list_people", {}, "ok")
    assert "could not record an MCP call to list_people" in caplog.text


class _App:
    """An inner ASGI app that notes who the middleware let through."""

    def __init__(self):
        self.seen = []

    async def __call__(self, scope, receive, send):
        from tealeaves.mcp_server import tokens
        self.seen.append(tokens.CURRENT.get())


def _asgi(mw, path="/mcp", auth=None, kind="http", peer=None, forwarded=None):
    sent = []
    headers = [(b"authorization", auth.encode())] if auth else []
    headers += [(b"x-forwarded-for", forwarded.encode())] if forwarded else []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        sent.append(msg)

    anyio.run(mw, {"type": kind, "path": path, "headers": headers, "method": "POST", "client": (peer, 5000) if peer
                   else None, "query_string": b"", "server": ("t", 80), "scheme": "http", "root_path": ""},
              receive, send)
    return next((m["status"] for m in sent if m["type"] == "http.response.start"), None)


def test_auth_rate_limits_each_token_on_its_own(conn):
    from tealeaves.mcp_server import server, tokens
    a_id, a = tokens.create(conn, "a", ["get_metrics"])
    _b_id, b = tokens.create(conn, "b", ["get_metrics"])
    conn.commit()
    inner = _App()
    mw = server.TokenAuth(inner, server_token=lambda: "server-secret", per_minute=2)
    assert [_asgi(mw, auth=f"Bearer {a}") for _ in range(3)] == [None, None, 429]
    assert _asgi(mw, auth=f"bearer {b}") is None  # b has its own allowance; "bearer" in any case
    assert _asgi(mw, auth="Bearer server-secret") is None
    assert [c.id for c in inner.seen] == [a_id, a_id, _b_id, None]
    assert inner.seen[-1].scope == tokens.SERVER_TOOLS  # the server token keeps its first read tools: no new or check tool
    assert tokens.CURRENT.get() is None  # reset after each request
    # calls older than a minute no longer count
    mw.calls[a_id] = type(mw.calls[a_id])([0.0, 1.0])
    assert _asgi(mw, auth=f"Bearer {a}") is None and len(mw.calls[a_id]) == 1


def test_auth_turns_away_missing_and_unknown_tokens_but_not_health_checks(conn):
    from tealeaves.mcp_server import server
    inner = _App()
    mw = server.TokenAuth(inner, server_token=lambda: None, per_minute=5)
    assert _asgi(mw) == 401
    assert _asgi(mw, auth="Basic abc") == 401
    assert _asgi(mw, auth="Bearer not-a-tealeaves-token") == 401
    assert _asgi(mw, auth="Bearer tl_unknown") == 401
    assert _asgi(mw, auth="Bearer ") == 401
    assert inner.seen == []
    assert _asgi(mw, path="/healthz") is None and _asgi(mw, kind="lifespan") is None
    assert inner.seen == [None, None]


def test_auth_limits_refused_tokens_per_address(conn):
    """Wrong or missing tokens from one address are limited (#211); through a trusted proxy, per client."""
    from tealeaves.api import guard
    from tealeaves.mcp_server import server, tokens
    _a_id, a = tokens.create(conn, "a", ["get_metrics"])
    conn.commit()
    inner = _App()
    mw = server.TokenAuth(inner, server_token=lambda: None, per_minute=1000, trusted=guard.parse_networks("10.20.0.1"))
    guess = [_asgi(mw, auth="Bearer tl_guess", peer="192.168.1.9") for _ in range(server.FAILED_TOKENS + 1)]
    assert guess == [401] * server.FAILED_TOKENS + [429]
    assert _asgi(mw, auth=f"Bearer {a}", peer="192.168.1.9") == 429  # that address waits, even with a good token
    assert _asgi(mw, auth=f"Bearer {a}", peer="192.168.1.10") is None  # other addresses don't
    # the same guesses through the proxy count against the client, not the proxy
    for _ in range(server.FAILED_TOKENS):
        assert _asgi(mw, peer="10.20.0.1", forwarded="192.168.1.20") == 401
    assert _asgi(mw, auth=f"Bearer {a}", peer="10.20.0.1", forwarded="192.168.1.20") == 429
    assert _asgi(mw, auth=f"Bearer {a}", peer="10.20.0.1", forwarded="192.168.1.21") is None
    # refusals older than the window no longer count, and old addresses are forgotten
    mw.failed["192.168.1.9"] = type(mw.failed["192.168.1.9"])([0.0] * server.FAILED_TOKENS)
    assert _asgi(mw, auth=f"Bearer {a}", peer="192.168.1.9") is None
    mw.failed.update({f"10.9.{i // 256}.{i % 256}": type(mw.failed["192.168.1.9"])([0.0]) for i in range(4100)})
    assert _asgi(mw, auth=f"Bearer {a}", peer="192.168.1.30") is None
    assert len(mw.failed) < 10


def test_an_app_with_the_server_token_that_was_turned_off_locks_nobody_out(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.mcp_server import server, tokens
    _id, good = tokens.create(conn, "a", ["get_metrics"])
    cfg.set_ui_setting(conn, "mcp.server_token", False)
    conn.commit()
    mw = server.TokenAuth(_App(), server_token=lambda: "server-secret", per_minute=1000)
    assert {_asgi(mw, auth="Bearer server-secret") for _ in range(server.FAILED_TOKENS + 1)} == {401}
    assert _asgi(mw, auth=f"Bearer {good}") is None   # another app at the same address


@pytest.mark.parametrize("how", ["revoked", "expired", "rotated"])
def test_an_app_whose_token_stopped_locks_nobody_out(conn, how):
    """Its token is refused each time, but only a token that never existed counts as a guess (#462)."""
    from tealeaves.mcp_server import server, tokens
    _id, good = tokens.create(conn, "a", ["get_metrics"])
    old_id, old = tokens.create(conn, "b", ["get_metrics"], days=30)
    if how == "revoked":
        tokens.revoke(conn, old_id)
    elif how == "expired":
        conn.execute("UPDATE mcp_tokens SET expires_at = now() - interval '1 second' WHERE id = %s", (old_id,))
    else:
        tokens.rotate(conn, old_id)
        conn.execute("UPDATE mcp_tokens SET prev_valid_until = now() - interval '1 second' WHERE id = %s", (old_id,))
    conn.commit()
    inner = _App()
    mw = server.TokenAuth(inner, server_token=lambda: None, per_minute=1000)
    assert [_asgi(mw, auth=f"Bearer {old}") for _ in range(server.FAILED_TOKENS + 1)] == [401] * (server.FAILED_TOKENS + 1)
    assert inner.seen == []
    assert _asgi(mw, auth=f"Bearer {good}") is None   # another app at the same address
    # guessing is limited as before, and a stopped token neither helps nor clears it
    for n in range(server.FAILED_TOKENS):
        assert _asgi(mw, auth=f"Bearer tl_guess{n}") == 401
    assert _asgi(mw, auth=f"Bearer {old}") == 429
    assert _asgi(mw, auth=f"Bearer {good}") == 429


def test_a_rotated_out_token_that_was_then_revoked_locks_nobody_out(conn):
    from tealeaves.mcp_server import server, tokens
    tid, old = tokens.create(conn, "a", ["get_metrics"])
    new = tokens.rotate(conn, tid)
    tokens.revoke(conn, tid)
    conn.commit()
    mw = server.TokenAuth(_App(), server_token=lambda: None, per_minute=1000)
    assert [_asgi(mw, auth=f"Bearer {v}") for v in (old, new)] == [401, 401]
    assert not any(mw.failed.values())


def test_allowed_hosts_turn_away_other_host_headers(conn, secrets, monkeypatch):
    from starlette.testclient import TestClient
    from tealeaves.mcp_server import server
    (secrets / "mcp_token").write_text("server-secret")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", " tealeaves.lan:8081 , ")
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {**MCP_HEADERS, "Authorization": "Bearer server-secret"}
    with TestClient(server.build_app()) as mcp:
        assert mcp.get("/healthz").json() == {"ok": True}  # no token needed
        assert mcp.post("/mcp", headers=headers, json=body).status_code == 421
        ok = mcp.post("/mcp", headers={**headers, "Host": "tealeaves.lan:8081"}, json=body)
        assert ok.status_code == 200 and len(ok.json()["result"]["tools"]) == 5


@pytest.mark.parametrize("allowed, takes, refuses", [
    ("tealeaves.lan:80,[::1]:80", ("tealeaves.lan", "tealeaves.lan:80", "[::1]", "[::1]:80"),
     ("other.lan", "other.lan:80", "tealeaves.lan:8081", "[::2]")),
    ("tealeaves.lan:8081", ("tealeaves.lan:8081",), ("tealeaves.lan", "tealeaves.lan:80")),
    ("tealeaves.lan:8080", ("tealeaves.lan:8080",), ("tealeaves.lan", "tealeaves.lan:80")),
    ("tealeaves.lan", ("tealeaves.lan",), ("tealeaves.lan:80",))])
def test_only_port_80_may_be_left_out_of_the_host(conn, secrets, monkeypatch, allowed, takes, refuses):
    """#586: with MCP_PUBLISH_PORT=80 clients send the host without its port, and were refused with 421."""
    from starlette.testclient import TestClient
    from tealeaves.mcp_server import server
    (secrets / "mcp_token").write_text("server-secret")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", allowed)
    headers = {**MCP_HEADERS, "Authorization": "Bearer server-secret"}
    with TestClient(server.build_app()) as mcp:
        def status(host):
            return mcp.post("/mcp", headers={**headers, "Host": host},
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code
        assert {h: status(h) for h in takes + refuses} == dict.fromkeys(takes, 200) | dict.fromkeys(refuses, 421)


def test_heartbeat_keeps_going_after_a_failure(monkeypatch, caplog):
    from tealeaves.mcp_server import server
    beats = []

    def beat():
        beats.append(1)
        if len(beats) == 1:
            raise RuntimeError("db down")

    class Stop(Exception):
        pass

    async def sleep(_s):
        if len(beats) >= 2:
            raise Stop

    monkeypatch.setattr(server, "beat", beat)
    monkeypatch.setattr(server.anyio, "sleep", sleep)
    with caplog.at_level(logging.ERROR, logger="tealeaves.mcp_server.server"), pytest.raises(Stop):
        anyio.run(server._heartbeat)
    assert len(beats) == 2 and "could not note the MCP server's heartbeat" in caplog.text


def test_anonymiser_models_load_at_start_only_when_presidio_is_on(conn, monkeypatch, caplog):
    from tealeaves.mcp_server import server
    from tealeaves.privacy import anonymiser
    loaded = []
    monkeypatch.setattr(anonymiser, "shared_presidio", lambda: loaded.append(1))
    server._load_presidio()
    assert loaded == [1]
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.presidio', 'false', 'ui')")
    conn.commit()
    server._load_presidio()
    assert loaded == [1]

    def broken():
        raise RuntimeError("model missing")

    monkeypatch.setattr(server, "_load_presidio", broken)
    with caplog.at_level(logging.ERROR, logger="tealeaves.mcp_server.server"):
        anyio.run(server._warm_presidio)  # logged, not raised
    assert "could not load the anonymiser's models" in caplog.text


def test_main_starts_uvicorn_on_the_mcp_port(conn, monkeypatch):
    import uvicorn
    from tealeaves.mcp_server import server
    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: runs.append(kw))
    monkeypatch.setenv("MCP_PORT", "9099")
    server.main()
    assert runs == [{"host": "0.0.0.0", "port": 9099, "log_level": "info"}]


def test_main_does_not_start_when_mcp_is_switched_off(conn, monkeypatch):
    import uvicorn
    from tealeaves.mcp_server import server
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('mcp.enabled', 'false', 'ui')")
    conn.commit()
    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: runs.append(kw))
    server.main()
    assert runs == []


# ---- tokens.py ----

def test_rotate_revoke_and_scope_only_touch_live_tokens(conn):
    from tealeaves.mcp_server import tokens
    tid, value = tokens.create(conn, "  my   laptop  " + "x" * 60, ["open_loops", "nope", "list_people"])
    name, scope = conn.execute("SELECT name, scope FROM mcp_tokens WHERE id = %s", (tid,)).fetchone()
    assert name == ("my laptop " + "x" * 60)[:tokens.NAME_MAX] and scope == ["list_people", "open_loops"]
    assert tokens.set_scope(conn, tid, ["get_metrics"]) is True
    assert tokens.lookup(conn, value).scope == ("get_metrics",)
    assert tokens.revoke(conn, tid) == name
    assert tokens.revoke(conn, tid) is None
    assert tokens.rotate(conn, tid) is None
    assert tokens.set_scope(conn, tid, ["list_people"]) is False
    assert tokens.lookup(conn, "") is None and tokens.lookup(conn, "no-prefix") is None
    assert tokens.scope_label([]) == "Nothing" and tokens.scope_label(list(tokens.READ_TOOLS)) == "All read tools"
    assert not tokens.server_token_matches("x", None) and tokens.server_token_matches("s3", "s3")


def test_call_records_cut_long_arguments(conn):
    from tealeaves.mcp_server import tokens
    tid, _v = tokens.create(conn, "laptop", list(tokens.TOOLS))
    caller = tokens.Caller(tid, "laptop", tuple(tokens.TOOLS))
    args = {"compare_with": [f"Person_{i:03d}" for i in range(30)], "nested": {"k" * 100: "v" * 100},
            "when": date(2026, 1, 2), "n": 3, "flag": True, "none": None}
    tokens.record_call(conn, caller, "self_profile", args, "failed", "E" * 900, 10, None)
    stored, detail = conn.execute("SELECT args, detail FROM mcp_calls").fetchone()
    assert len(stored["compare_with"]) == 20
    assert stored["nested"] == {"k" * 64: "v" * 64}
    assert stored["when"] == "2026-01-02" and stored["n"] == 3 and stored["flag"] is True and stored["none"] is None
    assert len(detail) == tokens.DETAIL_MAX
    assert conn.execute("SELECT last_used_at IS NOT NULL FROM mcp_tokens").fetchone()[0]
    line = tokens.args_text("self_profile", {"compare_with": ["Person_001", "Person_002", "Person_003",
                                                               "Person_004", "Person_005"],
                                             "person": "Self", "window_days": 30, "empty": ""})
    assert line == "self_profile, compare_with Person_001, Person_002, Person_003, Person_004…, Self, window_days 30"


# ---- import status, pages and the size cap (#1) ----

def test_import_status_gives_counts_and_never_text(archive, conn):
    from tealeaves import config as cfg
    from tealeaves.mcp_server.server import import_status
    now = datetime.now(timezone.utc)
    for source, status, hours, new, err in (("desktop_json", "failed", 30, 0, "Ana Example's export broke"),
                                            ("api", "done", 5, 12, None), ("api", "running", 0, 3, None)):
        conn.execute("""INSERT INTO imports (platform, source, status, started_at, finished_at, messages_new, error)
                        VALUES ('telegram', %s, %s, %s, %s, %s, %s)""",
                     (source, status, now - timedelta(hours=hours), None if status == "running" else
                      now - timedelta(hours=hours), new, err))
    for i, (typ, status, err, age) in enumerate((("person_labels", "pending", None, 0), ("person_labels", "pending", None, 0),
                                  ("summaries", "running", None, 0), ("traits", "awaiting_approval", None, 0),
                                  ("summaries", "failed", "Ana Example: timeout", 2), ("summaries", "failed", "x", 48))):
        conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, last_error, finished_at)
                        VALUES ('gpu', %s, %s, %s, %s, %s)""",
                     (typ, f"{typ}-{i}", status, err,
                      now - timedelta(hours=age) if status == "failed" else None))
    conn.execute("INSERT INTO telegram_account (id, session_enc) VALUES (1, 'x')")
    cfg.set_state(conn, "telegram_signed_out", "session ended elsewhere")
    conn.commit()
    out = import_status()
    text = _no_names(out)
    assert "export broke" not in text and "timeout" not in text  # no error text, ever
    assert out["importing_now"]["how"] == "Telegram pull" and out["importing_now"]["messages_new"] == 3
    assert out["last_import"]["status"] == "done" and out["last_import"]["hours_ago"] == 5.0
    assert out["last_telegram_pull"]["messages_new"] == 12
    assert out["telegram"] == {"logged_in": True, "signed_out_by_telegram": True, "nightly_pull": False}
    assert out["jobs"]["waiting"] == {"person_labels": 2} and out["jobs"]["running"] == {"summaries": 1}
    assert out["jobs"]["waiting_for_approval"] == {"traits": 1} and out["jobs"]["failed_last_day"] == {"summaries": 1}


def test_import_status_says_how_in_the_apps_own_words(conn, monkeypatch):
    """#587: the name finder took "Telegram Desktop" for an organisation, so an app read "Org_001 export"."""
    from types import SimpleNamespace

    from tealeaves.mcp_server.server import import_status
    from tealeaves.privacy import anonymiser

    class FindsIt:
        supported_languages = ["en"]

        def analyze(self, text, language, entities):
            at = text.find("Telegram Desktop")
            return [] if at < 0 else [SimpleNamespace(entity_type="ORGANIZATION", start=at, end=at + 16, score=0.9)]
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {"engine": FindsIt()})
    conn.execute("INSERT INTO imports (platform, source, status, finished_at) VALUES ('telegram', 'desktop_json', 'done', now())")
    conn.commit()
    assert import_status()["last_import"]["how"] == "Telegram Desktop export"


def test_import_status_on_an_empty_archive(conn):
    from tealeaves.mcp_server.server import import_status
    out = import_status()
    assert out["importing_now"] is None and out["last_import"] is None and out["last_telegram_pull"] is None
    assert out["telegram"]["logged_in"] is False and out["jobs"]["failed_last_day"] == {}


def test_long_lists_come_in_pages_of_twenty(archive, conn):
    from tealeaves.mcp_server.server import list_people, open_loops
    for i in range(23):
        _finding(conn, "open_loop", {"text": f"step {i}", "owner": "me", "status": "open"}, archive["ana"])
    conn.commit()
    first = open_loops(owner="me")
    assert len(first["loops"]) == 20 and first["total"] == 24 and first["next_cursor"] == "20"
    rest = open_loops(owner="me", cursor=first["next_cursor"])
    assert len(rest["loops"]) == 4 and rest["next_cursor"] is None
    assert open_loops(owner="me", cursor="nonsense")["loops"] == first["loops"]  # an odd cursor starts again
    assert list_people(tracked_only=False)["next_cursor"] is None  # one short page


def test_an_answer_over_the_cap_is_refused_and_never_logged(archive, conn, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves.mcp_server import server, tokens
    monkeypatch.setattr(server, "MAX_REPLY_CHARS", 50)
    tid, _v = tokens.create(conn, "phone", ["import_status"])
    conn.commit()
    with pytest.raises(ToolError, match="over the 50 one reply may hold"):
        _call("import_status", {}, tokens.Caller(tid, "phone", ("import_status",)))
    status, detail, oid = conn.execute("SELECT status, detail, outbound_id FROM mcp_calls").fetchone()
    assert status == "refused" and detail.startswith("The answer is") and oid is None
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


def test_a_new_tool_is_off_for_the_server_token_and_older_tokens(conn):
    from tealeaves.mcp_server import tokens
    assert "import_status" in tokens.TOOLS and "import_status" not in tokens.SERVER_TOOLS
    assert "import_status" in tokens.PRESETS["all"][1]  # a token made with "All read tools" now gets it
    tid, _v = tokens.create(conn, "older", list(tokens.SERVER_TOOLS))
    conn.commit()
    assert "import_status" not in _list(tokens.Caller(tid, "older", tokens.SERVER_TOOLS))


# ---- free text with stand-ins: summaries, topics, life events, search (#1) ----

def _session(conn, chat, hours_ago=0, count=2):
    """A conversation in chat with one message of its own (sessions are unique by their first message)."""
    me = conn.execute("SELECT sender_person_id FROM messages WHERE chat_id = %s AND is_me LIMIT 1", (chat,)).fetchone()[0]
    mid = conn.execute(
        """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
           VALUES (%s, gen_random_uuid()::text, %s, true, now() - make_interval(hours => %s), 'hi') RETURNING id""",
        (chat, me, hours_ago)).fetchone()[0]
    return conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash)
           VALUES (%s, now() - make_interval(hours => %s), now(), %s, %s, %s, 1, %s) RETURNING id""",
        (chat, hours_ago, mid, mid, count, f"s{mid}")).fetchone()[0]


def test_the_free_text_tools_refuse_while_the_privacy_gate_is_shut(archive, conn, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves.mcp_server import tokens
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
        {"key": "extra_check", "ok": False, "state": "off"}]})
    tid, _v = tokens.create(conn, "text", list(tokens.TEXT_TOOLS))
    conn.commit()
    caller = tokens.Caller(tid, "text", tuple(tokens.TEXT_TOOLS))
    for tool, args in (("summaries", {}), ("topics", {}), ("life_events", {}), ("search", {"query": "dinner"})):
        with pytest.raises(ToolError, match="the extra check is off"):
            _call(tool, args, caller)
    rows = conn.execute("SELECT status, detail FROM mcp_calls").fetchall()
    assert [r[0] for r in rows] == ["refused"] * 4 and all("privacy check" in r[1] for r in rows)
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0  # nothing went out


def test_profiles_and_open_loops_leave_out_free_text_while_the_privacy_gate_is_shut(archive, conn, monkeypatch):
    """#234: they still answer, with scores, counts and dates, but no quotes, summaries, topic names or loop
    words, and say why."""
    from tealeaves.mcp_server.server import open_loops, person_profile, self_profile
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
        {"key": "extra_check", "ok": False, "state": "off"}]})
    tok = _token(conn, archive["ana"])
    out = person_profile(tok, window_days=90)
    text = json.dumps(out)
    for words in ("planned dinner", "thanks", "patient", "dinner with", "photos", "book a table"):
        assert words not in text
    assert "the extra check is off" in out["withheld"]
    ratings = out["labels"]["ratings"]
    assert ratings["warmth"] == {"value": 0.8, "evidence": [archive["session"]]}  # the quote is gone
    assert ratings["traits"] == [{"evidence": [archive["session"]]}]  # the name is gone, the evidence stays
    assert out["labels"]["evidence_sessions"] == {str(archive["session"]): {"days_ago": 10}}
    assert [t["sessions"] for t in out["topics"]] == [5, 3] and all("topic" not in t for t in out["topics"])
    assert {lp["owed_by"] for lp in out["open_loops"]} == {"Self", "them"}
    assert all("text" not in lp and lp["person"] == tok for lp in out["open_loops"])
    mine = self_profile(window_days=90)
    assert mine["labels"]["ratings"]["curiosity"]["value"] == 0.6 and "withheld" in mine
    assert mine["owes"] and all("text" not in o for o in mine["owes"])
    loops = open_loops(person="all", owner="any", status="any")
    assert len(loops["loops"]) == 3 and all("text" not in lp for lp in loops["loops"])
    assert loops["withheld"] == out["withheld"]


def test_the_profiles_say_nothing_is_withheld_once_the_gate_is_open(archive, conn, gate_open):
    from tealeaves.mcp_server.server import open_loops, person_profile, self_profile
    assert "withheld" not in person_profile(_token(conn, archive["ana"]), window_days=90)
    assert "withheld" not in self_profile(window_days=90) and "withheld" not in open_loops()


def test_the_free_text_tools_have_their_own_preset(conn):
    from tealeaves.mcp_server import tokens
    for tool in tokens.TEXT_TOOLS:
        assert tool not in tokens.PRESETS["all"][1] and tool not in tokens.SERVER_TOOLS
    assert tokens.PRESETS["text"] == ("Summaries and search", tuple(tokens.TEXT_TOOLS))


def test_summaries_use_stand_ins_and_leave_out_excluded_people(archive, conn, gate_open):
    from tealeaves.mcp_server.server import summaries
    ana, cleo = _token(conn, archive["ana"]), _token(conn, archive["cleo"])
    cleo_chat = conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (archive["cleo"],)).fetchone()[0]
    s2 = _session(conn, cleo_chat)
    _finding(conn, "summary", {"summary": "Cleo Example asked about rent"}, archive["cleo"], s2)
    conn.commit()
    out = summaries(window_days=30)
    _no_names(out)
    assert out["total"] == 1 and out["next_cursor"] is None
    item = out["summaries"][0]
    assert item["person"] == ana and item["days_ago"] == 10 and item["messages"] == 4 and "planned dinner" in item["summary"]
    assert summaries(window_days=5)["summaries"] == []  # the conversation is 10 days old
    assert summaries(person=ana)["total"] == 1
    for who in (cleo, "Self", "Person_404"):
        assert summaries(person=who) == {"error": "unknown person token"}
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.dates', '\"exact\"', 'ui')")
    conn.commit()
    assert "date" in summaries()["summaries"][0] and "days_ago" not in summaries()["summaries"][0]


def test_summaries_come_in_pages(archive, conn, gate_open):
    from tealeaves.mcp_server.server import summaries
    chat = conn.execute("SELECT chat_id FROM sessions").fetchone()[0]
    for i in range(22):
        sid = _session(conn, chat, hours_ago=i)
        _finding(conn, "summary", {"summary": f"talk {i}"}, archive["ana"], sid)
    conn.commit()
    first = summaries()
    assert len(first["summaries"]) == 20 and first["total"] == 23 and first["summaries"][0]["summary"] == "talk 0"
    assert len(summaries(cursor=first["next_cursor"])["summaries"]) == 3


def test_topics_and_life_events_use_stand_ins(archive, conn, gate_open):
    from tealeaves.mcp_server.server import life_events, topics
    ana = _token(conn, archive["ana"])
    out = topics()
    _no_names(out)
    assert [t["conversations"] for t in out["topics"]] == [5, 3] and out["topics"][0]["person"] == ana
    assert out["topics"][0]["last_days_ago"] == 4
    assert topics(person="Person_404") == {"error": "unknown person token"}
    now = datetime.now(timezone.utc)
    for days, text, pid in ((3, "Ana Example moved house", archive["ana"]), (40, "started a new job", None),
                            (1, "Cleo Example's wedding", archive["cleo"])):
        conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', %s)",
                     (now - timedelta(days=days), pid, text))
    conn.commit()
    ev = life_events()
    _no_names(ev)
    assert [e["days_ago"] for e in ev["events"]] == [3, 40]  # Cleo is excluded
    assert ev["events"][0]["person"] == ana and "moved house" in ev["events"][0]["event"]
    assert ev["events"][1]["person"] is None
    assert life_events(person=ana)["total"] == 1


def _fake_embedder(monkeypatch, vector=None, fail=False):
    import tealeaves.llm

    class Http:
        def close(self):
            pass

    class Embedder:
        embed_alias = "bge-m3"

        def __init__(self, c, conn=None):
            self.http = Http()

        def embed_identity(self):
            return "ollama/bge-m3", "aaaa"

        def embed_on_your_network(self):
            pass

        def embed(self, texts):
            if fail:
                raise tealeaves.llm.ModelServerDown("down")
            return [vector or [1.0] + [0.0] * 1023 for _ in texts]

        def complete_json(self, *_args, **_kw):  # the extra check, which finds nothing more
            return {"items": []}

    monkeypatch.setattr(tealeaves.llm, "LLM", Embedder)


def test_search_finds_the_closest_summaries_with_the_local_model(archive, conn, gate_open, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    import tealeaves.llm
    from tealeaves.mcp_server import server, tokens
    far = _session(conn, conn.execute("SELECT chat_id FROM sessions").fetchone()[0])
    _finding(conn, "summary", {"summary": "talked about work"}, archive["ana"], far)
    for sid, vec in ((archive["session"], [1.0] + [0.0] * 1023), (far, [0.0, 1.0] + [0.0] * 1022)):
        conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector, finding_id) VALUES ('session', %s, 'bge-m3', "
                     "%s::vector, (SELECT id FROM findings WHERE kind = 'summary' AND session_id = %s "
                     "AND superseded_by IS NULL))", (sid, json.dumps(vec), sid))
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'old-model', %s::vector)",
                 (far, json.dumps([1.0] + [0.0] * 1023)))  # another model's vectors are never compared
    conn.commit()
    _fake_embedder(monkeypatch)
    monkeypatch.setenv("TEALEAVES__ANALYSIS__MODELS__EMBED", "bge-m3")
    out = server.search(query="  a dinner   plan ")
    _no_names(out)
    assert out["query"] == "a dinner plan" and out["total"] == 2
    assert [m["closeness"] for m in out["matches"]] == [1.0, 0.0]
    assert "planned dinner" in out["matches"][0]["summary"]
    # A vector made from an older version of a summary is left out until it is made again (#278).
    conn.execute("UPDATE embeddings SET finding_id = NULL WHERE ref_id = %s AND model = 'bge-m3'", (far,))
    conn.commit()
    assert server.search(query="a dinner plan")["total"] == 1
    assert "embedding model changed" not in str(server.search(query="a dinner plan"))
    # Another model behind the same name: none of the earlier one's vectors is compared with the query's (#390).
    monkeypatch.setattr(tealeaves.llm.LLM, "embed_identity", lambda self: ("openai/another", None))
    out = server.search(query="a dinner plan")
    assert out["total"] == 0 and "embedding model changed, so conversations are being indexed again" in out["notes"]
    with monkeypatch.context() as m:
        m.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")
        assert "embedding model changed and indexing is off" in server.search(query="a dinner plan")["notes"]
    monkeypatch.setattr(tealeaves.llm.LLM, "embed_identity", lambda self: ("ollama/bge-m3", "aaaa"))
    tid, _v = tokens.create(conn, "text", ["search"])
    conn.commit()
    caller = tokens.Caller(tid, "text", ("search",))
    with pytest.raises(ToolError, match="Give query"):
        _call("search", {"query": "   "}, caller)
    _fake_embedder(monkeypatch, fail=True)
    with pytest.raises(ToolError, match="search model isn't answering"):
        _call("search", {"query": "dinner"}, caller)


def test_old_call_records_are_dropped_after_the_days_set(conn):
    from tealeaves.config import Config
    from tealeaves.mcp_server.server import prune_calls
    conn.execute("INSERT INTO mcp_calls (tool, status, at) VALUES ('search', 'ok', now() - interval '200 days'), "
                 "('search', 'ok', now() - interval '10 days'), ('search', 'ok', now())")
    assert prune_calls(conn, Config({"mcp": {"calls_keep_days": 0}})) == 0     # 0 keeps them all
    assert prune_calls(conn, Config({"mcp": {"calls_keep_days": "x"}})) == 0
    assert conn.execute("SELECT count(*) FROM mcp_calls").fetchone()[0] == 3
    assert prune_calls(conn, Config({"mcp": {"calls_keep_days": 180}})) == 1
    assert prune_calls(conn, Config({"mcp": {"calls_keep_days": 7}})) == 1
    assert conn.execute("SELECT count(*) FROM mcp_calls").fetchone()[0] == 1
