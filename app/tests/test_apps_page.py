"""Apps and MCP tokens (#44): a token's value is shown once and only its hash is kept; rotating
keeps the old value for 10 minutes; revoking and expiry stop a token at once; each token lists and calls only
the tools in its scope; every call is recorded with its token, and what it returned is on the Requests page.
Needs DATABASE_URL (see conftest.py)."""
import html
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "MCP-Protocol-Version": "2025-06-18"}


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    return tmp_path


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(page):
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


def _new(client, name="laptop", **form):
    r = client.post("/apps/tokens", data={"name": name, "preset": "all", **form})
    assert r.status_code == 200
    m = re.search(r'id="new-token" type="text" readonly value="(tl_[^"]+)"', r.text)
    return r, (m.group(1) if m else None)


def test_value_shown_once_and_only_a_hash_kept(conn, secrets):
    from tealeaves.mcp_server import tokens
    c = _client()
    r, value = _new(c)
    assert value and value.startswith("tl_") and len(value) > 40
    assert 'Token "laptop" created.' in _flat(r.text)
    assert r.headers["cache-control"] == "no-store"
    assert value in r.text  # in the ready-made config too
    stored = conn.execute("SELECT token_hash, last4, scope FROM mcp_tokens").fetchone()
    assert stored[0] == tokens.hash_value(value) and stored[1] == value[-4:]
    assert stored[2] == list(tokens.READ_TOOLS)
    dump = " ".join(str(v) for row in conn.execute("SELECT * FROM mcp_tokens").fetchall() for v in row)
    assert value not in dump
    page = c.get("/apps").text
    assert value not in page
    assert f"Ends in {value[-4:]}" in _flat(page) and "All read tools" in page


def test_names_are_needed_and_unique(conn, secrets):
    c = _client()
    _new(c, "laptop")
    r, value = _new(c, "Laptop")
    assert value is None and "already exists" in r.text
    r, value = _new(c, "  ")
    assert value is None and "Give the token a name" in r.text
    r = c.post("/apps/tokens", data={"name": "picky", "preset": "custom"})
    assert "Tick at least one tool" in r.text


def test_rotate_keeps_the_old_value_ten_minutes(conn, secrets):
    from tealeaves.mcp_server import tokens
    c = _client()
    _r, old = _new(c)
    tid = conn.execute("SELECT id FROM mcp_tokens").fetchone()[0]
    r = c.post(f"/apps/tokens/{tid}/rotate")
    new = re.search(r'id="new-token" type="text" readonly value="(tl_[^"]+)"', r.text).group(1)
    assert new != old and "rotated" in r.text and "10 minutes" in r.text
    assert tokens.lookup(conn, new).id == tid
    assert tokens.lookup(conn, old).id == tid  # still in its grace period
    conn.execute("UPDATE mcp_tokens SET prev_valid_until = now() - interval '1 second'")
    assert tokens.lookup(conn, old) is None
    assert tokens.lookup(conn, new).id == tid


def test_a_token_ends_only_as_the_form_offers(conn, secrets):
    c = _client()
    for odd in ("\u00b2", "9" * 12, "7"):
        r, value = _new(c, expires=odd)
        assert value is None and "Pick when the token stops working." in _flat(r.text)
    assert conn.execute("SELECT count(*) FROM mcp_tokens").fetchone()[0] == 0


def test_revoke_and_expiry_stop_a_token_at_once(conn, secrets):
    from tealeaves.mcp_server import tokens
    c = _client()
    _r, old = _new(c)
    tid = conn.execute("SELECT id FROM mcp_tokens").fetchone()[0]
    new = tokens.rotate(conn, tid)
    conn.commit()
    r = c.post(f"/apps/tokens/{tid}/revoke", follow_redirects=False)
    assert r.status_code == 303 and "revoked" in r.headers["location"]
    assert tokens.lookup(conn, new) is None and tokens.lookup(conn, old) is None
    assert "laptop" not in _flat(c.get("/apps").text).split("New token")[0].split("Tokens")[1]
    # the name is free again once revoked
    _r, again = _new(c, "laptop", expires="30")
    t = tokens.lookup(conn, again)
    assert t and t.name == "laptop"
    conn.execute("UPDATE mcp_tokens SET expires_at = now() - interval '1 minute' WHERE id = %s", (t.id,))
    assert tokens.lookup(conn, again) is None


def test_revoke_asks_first_and_says_what_stops(conn, secrets):
    """#226: the first press opens a line saying what stops working; only the button inside it revokes."""
    c = _client()
    _new(c)
    tid = conn.execute("SELECT id FROM mcp_tokens").fetchone()[0]
    page = c.get("/apps").text
    row = page.split('<details class="revoke">')[1].split("</details>")[0]
    assert row.startswith('<summary class="danger" aria-label="Revoke laptop">Revoke</summary>')
    assert f'action="/apps/tokens/{tid}/revoke"' in row and '<button class="danger">Revoke laptop</button>' in row
    assert "Every app using laptop is refused from its next call; none has used it yet. It can't be undone" in _flat(row)
    assert page.count(f"/apps/tokens/{tid}/revoke") == 1  # no other way to it
    conn.execute("UPDATE mcp_tokens SET last_used_at = now() - interval '3 hours'")
    conn.commit()
    assert "and it was last used 3 hours ago." in _flat(c.get("/apps").text)


def test_the_tokens_come_first_and_each_choice_is_explained_beside_the_picker(conn, secrets):
    c = _client()
    _new(c)
    page = c.get("/apps").text
    at = [page.index(f'id="{i}"') for i in ("tokens", "new-token-title", "connect", "calls")]
    assert at == sorted(at)
    presets = page.split('id="presets"')[1].split("</dl>")[0]
    for name in re.findall(r'<option value="(?:all|text|checks|metrics)[^"]*"[^>]*>([^<]+)', page):
        assert f">{name}</dt>" in presets, name
    assert 'id="summaries-and-search"' in presets and 'id="reviewer-checks"' in presets  # linked to from other pages


def test_scope_change_on_the_page(conn, secrets):
    from tealeaves.mcp_server import tokens
    c = _client()
    _new(c)
    tid = conn.execute("SELECT id FROM mcp_tokens").fetchone()[0]
    r = c.post(f"/apps/tokens/{tid}/scope", data={"preset": "custom", "tool": ["get_metrics", "nope"]},
               follow_redirects=False)
    assert r.status_code == 303
    assert conn.execute("SELECT scope FROM mcp_tokens").fetchone()[0] == ["get_metrics"]
    assert tokens.scope_label(["get_metrics"]) == "Metrics only"
    assert tokens.scope_label(["open_loops", "list_people"]) == "List people (as stand-ins), Follow-ups"


def test_tool_list_matches_the_server():
    from tealeaves.mcp_server import server, tokens
    # every tool a token can be given, and the one that has a question of its own
    assert sorted([*tokens.TOOLS, tokens.MESSAGES_TOOL]) == sorted(t.name for t in server.server._tool_manager.list_tools())


def _rpc(client, value, method, params=None):
    return client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {value}"},
                       json={"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params else {})})


def test_the_server_token_can_be_turned_off_on_the_page_and_stays_off(conn, secrets, monkeypatch):
    """#372: the page used to say to delete a file, which the next start made again."""
    from starlette.testclient import TestClient
    from tealeaves.mcp_server import server
    client = _client()
    assert "server token" not in client.get("/apps").text   # a new install has none
    (secrets / "mcp_token").write_text("server-secret")
    page = client.get("/apps").text
    assert "Turn off the server token" in page and "secrets/mcp_token" not in page
    with TestClient(server.build_app()) as mcp:
        assert _rpc(mcp, "server-secret", "tools/list").status_code == 200
        r = client.post("/apps/server-token", data={"on": "0"}, follow_redirects=False)
        assert r.status_code == 303 and "refused+from+now+on" in r.headers["location"]
        assert _rpc(mcp, "server-secret", "tools/list").status_code == 401   # from the next call, with no restart
        page = client.get("/apps").text
        assert "Turned off: apps that use it are refused." in page and 'aria-label="Turn on the server token"' in page
        client.post("/apps/server-token", data={"on": "1"})
        assert _rpc(mcp, "server-secret", "tools/list").status_code == 200
        (secrets / "mcp_token").write_text("changed")   # as the keys step does with a changed MCP_TOKEN
        assert _rpc(mcp, "changed", "tools/list").status_code == 200
        assert _rpc(mcp, "server-secret", "tools/list").status_code == 401
        monkeypatch.setenv("TEALEAVES__MCP__SERVER_TOKEN", "false")
        assert _rpc(mcp, "changed", "tools/list").status_code == 401
    page = client.get("/apps").text
    assert "Set by TEALEAVES__MCP__SERVER_TOKEN" in page and 'action="/apps/server-token"' not in page
    r = client.post("/apps/server-token", data={"on": "1"}, follow_redirects=False)
    assert "error=" in r.headers["location"]


def test_tokens_scope_and_call_record_through_the_server(conn, secrets):
    from starlette.testclient import TestClient
    from tealeaves.mcp_server import server, tokens
    (secrets / "mcp_token").write_text("server-secret")
    full, full_value = tokens.create(conn, "laptop", list(tokens.TOOLS))
    narrow, narrow_value = tokens.create(conn, "phone", ["get_metrics"])
    conn.commit()
    with TestClient(server.build_app()) as mcp:
        assert _rpc(mcp, "tl_not-a-token", "tools/list").status_code == 401
        assert _rpc(mcp, "", "tools/list").status_code == 401
        listed = _rpc(mcp, narrow_value, "tools/list").json()["result"]["tools"]
        assert [t["name"] for t in listed] == ["get_metrics"]
        refused = _rpc(mcp, narrow_value, "tools/call", {"name": "list_people", "arguments": {"limit": 3}}).json()
        assert refused["result"]["isError"] and "may not use list_people" in refused["result"]["content"][0]["text"]
        ok = _rpc(mcp, full_value, "tools/call", {"name": "open_loops", "arguments": {"person": "all"}}).json()
        assert not ok["result"]["isError"]
        assert len(_rpc(mcp, "server-secret", "tools/list").json()["result"]["tools"]) == len(tokens.SERVER_TOOLS)
        _rpc(mcp, "server-secret", "tools/call", {"name": "list_people", "arguments": {}})
    calls = conn.execute("SELECT token_id, tool, args, status, outbound_id FROM mcp_calls ORDER BY id").fetchall()
    assert calls[0][:4] == (narrow, "list_people", {"limit": 3}, "refused") and calls[0][4] is None
    assert calls[1][:4] == (full, "open_loops", {"person": "all"}, "ok") and calls[1][4]
    assert calls[2][0] is None and calls[2][3] == "ok"
    assert conn.execute("SELECT token_id FROM outbound_log WHERE id = %s", (calls[1][4],)).fetchone()[0] == full
    used = dict(conn.execute("SELECT name, last_used_at IS NOT NULL FROM mcp_tokens").fetchall())
    assert used == {"laptop": True, "phone": True}

    c = _client()
    page = _flat(c.get("/apps").text)
    assert "3 calls so far, the last one answered just now. 1 was refused or failed." in page
    assert "open_loops, person all" not in page and 'href="/apps/calls">See every call' in c.get("/apps").text
    assert "The server token" in page
    # the server token keeps its first five tools, so its row names them rather than "All read tools" (#1)
    assert ("List people (as stand-ins), A person&#39;s profile, Your own profile, Metrics over time, Follow-ups "
            "Turn off") in page
    assert 'Connected app laptop' in _flat(c.get("/requests").text)
    every = _flat(c.get("/apps/calls").text)
    assert "open_loops, person all" in every and "Refused: this token may not use that tool" in every
    assert "the server token" in every


def test_a_token_given_the_old_work_names_keeps_its_access_and_a_call_to_one_says_the_new_name(conn, secrets):
    """#579: work_list, work_next and work_submit are gone since 0.13.0."""
    from starlette.testclient import TestClient
    from tealeaves.mcp_server import server, tokens
    old, old_value = tokens.create(conn, "old reviewer", [])
    conn.execute("UPDATE mcp_tokens SET scope = %s WHERE id = %s", (list(tokens.REMOVED_TOOLS), old))
    _reader, reader_value = tokens.create(conn, "reader", ["list_people"])
    conn.commit()
    with TestClient(server.build_app()) as mcp:
        listed = _rpc(mcp, old_value, "tools/list").json()["result"]["tools"]
        assert [t["name"] for t in listed] == list(tokens.CHECK_TOOLS)
        for name, new in tokens.REMOVED_TOOLS.items():
            r = _rpc(mcp, old_value, "tools/call", {"name": name, "arguments": {}}).json()["result"]
            assert r["isError"] and r["content"][0]["text"] == f"{name} was removed in 0.13.0. Use {new} instead."
        ok = _rpc(mcp, old_value, "tools/call", {"name": "check_list", "arguments": {}}).json()["result"]
        assert not ok["isError"]
        # a token without the check tools isn't told to use one
        r = _rpc(mcp, reader_value, "tools/call", {"name": "work_list", "arguments": {}}).json()["result"]
        assert r["isError"] and "may not use work_list" in r["content"][0]["text"]
    calls = conn.execute("SELECT tool, status, detail FROM mcp_calls ORDER BY id").fetchall()
    assert calls == [*((name, "refused", f"{name} was removed in 0.13.0. Use {new} instead.")
                       for name, new in tokens.REMOVED_TOOLS.items()),
                     ("check_list", "ok", None), ("work_list", "refused", tokens.NOT_IN_SCOPE)]
    client = _client()
    assert "Refused: work_next was removed in 0.13.0. Use check_next instead." in client.get("/apps/calls").text
    # the form to change what the token can use has the check tools ticked, so saving it takes nothing away
    page = client.get("/apps").text
    for tool in tokens.CHECK_TOOLS:
        assert re.search(rf'value="{tool}"[^>]* checked', page), tool


def test_page_says_when_the_mcp_server_is_not_answering(conn, secrets):
    from datetime import datetime, timedelta, timezone
    from tealeaves import config as cfg
    from tealeaves.mcp_server import server
    page = _flat(_client().get("/apps").text)
    assert "The MCP server isn't answering." in page and "It hasn't answered since it was last started." in page
    server.beat()
    page = _flat(_client().get("/apps").text)
    assert "isn't answering" not in page and "No calls yet." in page
    cfg.set_state(conn, "mcp_heartbeat", (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
    conn.commit()
    assert "isn't answering" not in _flat(_client().get("/apps").text)   # one beat missed is fine (#104)
    cfg.set_state(conn, "mcp_heartbeat", (datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat())
    conn.commit()
    page = _flat(_client().get("/apps").text)
    # a time today, or the day and time when the last answer was before midnight (#179)
    assert re.search(r"The MCP server isn't answering\. Connected apps can't reach tealeaves until it is back\. "
                     r"Last answer: (\d{1,2} \w{3}, )?\d\d:\d\d\.", page.replace("&#39;", "'"))


@pytest.mark.parametrize("now, beat, shown", [
    ("2026-12-21T12:00:00+08:00", "2026-12-21T11:45:00+08:00", "Last answer: 11:45."),
    # just after midnight in Singapore the last answer was yesterday, so the page gives the day (#179)
    ("2026-12-21T00:03:00+08:00", "2026-12-20T23:48:00+08:00", "Last answer: 20 Dec, 23:48."),
])
def test_last_answer_gives_the_day_when_it_was_before_midnight(conn, secrets, monkeypatch, now, beat, shown, singapore):
    from datetime import datetime
    from tealeaves import config as cfg
    from tealeaves.api.pages import apps
    fixed = datetime.fromisoformat(now)

    class Pinned(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed

    monkeypatch.setattr(apps, "datetime", Pinned)
    cfg.set_state(conn, "mcp_heartbeat", datetime.fromisoformat(beat).isoformat())
    conn.commit()
    assert shown in _flat(_client().get("/apps").text)


def test_the_mcp_server_notes_it_is_up(conn, secrets):
    from starlette.testclient import TestClient
    from tealeaves import config as cfg
    from tealeaves.mcp_server import server
    with TestClient(server.build_app()) as mcp:
        assert mcp.get("/healthz").json() == {"ok": True}
    assert cfg.get_state(conn, "mcp_heartbeat")


def test_page_when_nothing_is_set_up(conn, secrets):
    page = _flat(_client().get("/apps").text)
    assert "No tokens yet" in page and "No calls yet" in page
    assert "can't connect over the internet yet" in page and ":8081/mcp" in page
    assert "Sharing Requests Apps" in page.split("Settings")[0]  # in the menu


# ---- the live check of the MCP server (#17) ----

class _Answer:
    def __init__(self, status=200, body=None, bad_json=False):
        self.status_code, self._body, self._bad = status, body if body is not None else {"ok": True}, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not JSON")
        return self._body


def _live(monkeypatch, url, answer=None, raises=None):
    import httpx
    from datetime import datetime, timezone
    from tealeaves.api.pages import apps
    from tealeaves.config import Config, DEFAULTS
    asked = []

    def get(u, timeout, follow_redirects):
        asked.append((u, timeout, follow_redirects))
        if raises:
            raise raises
        return answer

    monkeypatch.setattr(httpx, "get", get)
    c = Config({**DEFAULTS, "mcp": {**DEFAULTS["mcp"], "internal_url": url}})
    return apps._mcp_live(c, datetime(2026, 12, 24, 21, 30, tzinfo=timezone.utc)), asked


def test_the_live_check_answering_not_answering_timing_out_and_unset(monkeypatch):
    import httpx
    out, asked = _live(monkeypatch, "http://mcp:8081/", _Answer())
    assert out == {"ok": True, "why": "", "at": "21:30"} and asked == [("http://mcp:8081/healthz", 2.0, False)]
    out, _ = _live(monkeypatch, "http://mcp:8081", _Answer(500))
    assert not out["ok"] and out["why"] == "it answered HTTP 500, not the health check"
    out, _ = _live(monkeypatch, "http://mcp:8081", _Answer(200, bad_json=True))
    assert not out["ok"]
    out, _ = _live(monkeypatch, "http://mcp:8081", _Answer(200, {"ok": False}))
    assert not out["ok"]
    out, _ = _live(monkeypatch, "http://mcp:8081", raises=httpx.ReadTimeout("slow"))
    assert out["why"] == "no answer within 2 seconds"
    out, _ = _live(monkeypatch, "http://mcp:8081", raises=httpx.ConnectError("refused"))
    assert out["why"] == "couldn't connect (ConnectError)"
    out, asked = _live(monkeypatch, "file:///etc/passwd")
    assert out["why"].startswith("mcp.internal_url isn't") and asked == []
    out, asked = _live(monkeypatch, "  ")
    assert out is None and asked == []


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_the_page_shows_the_live_check(conn, monkeypatch, tmp_path):
    import httpx
    from tealeaves import config as cfg
    cfg.set_state(conn, "mcp_heartbeat", "2000-01-01T00:00:00+00:00")  # an old note: down by the heartbeat
    conn.commit()
    yaml = tmp_path / "config.yaml"
    monkeypatch.setenv("TEALEAVES_CONFIG", str(yaml))
    c = _client()
    page = _flat(c.get("/apps").text)
    assert "The live check is off" in page and "isn't answering" in page  # unset: the heartbeat decides
    yaml.write_text("mcp:\n  internal_url: http://mcp:8081\n")
    monkeypatch.setattr(httpx, "get", lambda u, timeout, follow_redirects: _Answer())
    page = _flat(c.get("/apps").text)
    assert "the MCP server answered." in page and "isn't answering" not in page  # set: the live answer decides
    monkeypatch.setattr(httpx, "get", lambda u, timeout, follow_redirects: _Answer(503))
    page = _flat(c.get("/apps").text)
    assert "isn't answering" in page and "it answered HTTP 503, not the health check." in page


def test_a_refused_answer_isnt_repeated_from_an_older_record(conn):
    """Until 0.13.0 the record of an answer that didn't match its schema had words of that answer."""
    from tealeaves.mcp_server import tokens
    for detail in ("the answer doesn't match answer_schema: 'Wilhelmina Quaresma' is not of type 'boolean'",
                   'the answer doesn\'t match answer_schema at plan: type "boolean"'):
        tokens.record_call(conn, None, "check_submit", {}, "refused", detail)
    conn.commit()
    page = html.unescape(_client().get("/apps/calls").text)
    assert "Wilhelmina" not in page and page.count("Refused: the answer doesn't match answer_schema") == 2
    assert 'at plan: type "boolean"' in page
