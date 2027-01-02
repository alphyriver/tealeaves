"""Requests (#226): what's waiting for your OK, approvals by kind that last 30 days, what has left this server
(described in structure and counts only), the privacy checks, and the names they found.
Needs DATABASE_URL (see conftest.py)."""
import html
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@pytest.fixture
def key(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


def _flat(page):
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


def test_approvals_by_kind_last_thirty_days(conn):
    from tealeaves import config as cfg
    from tealeaves.privacy import outbound
    outbound.approve_type(conn, "topics")
    assert outbound.approved_types(conn) == ["topics"]
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    cfg.set_state(conn, "outside_approved_job_types", {"topics": old, "open_loops": datetime.now(timezone.utc).isoformat()})
    assert outbound.approved_types(conn) == ["open_loops"]  # topics expired and asks again
    outbound.revoke_type(conn, "open_loops")
    assert outbound.approved_types(conn) == []
    cfg.set_state(conn, "outside_approved_job_types", ["topics"])  # from before approvals expired
    assert outbound.approved_types(conn) == ["topics"]


def test_a_send_is_described_in_counts_only():
    from tealeaves.privacy import outbound
    payload = {"messages": [{"text": "Mei Lin said hi"}] * 42, "person": "Person_001", "summaries": ["a", "b"]}
    what = outbound.describe("session_summary", payload)
    assert what == "Conversation summary: 42 messages, 2 summaries"
    assert "Mei" not in what and "Person_001" not in what
    assert outbound.describe("mcp:person_profile", {"traits": {"a": 1}}) == "MCP person profile: 1 trait"


def test_every_part_explains_itself_when_empty(conn, key):
    page = _flat(_client().get("/requests").text)
    for part in ("Nothing is waiting for your OK.", "Approved for 30 days None, so every kind of request asks first.",
                 "Nothing has been sent yet.", "They haven&#39;t been tested on your own chats yet.",
                 "0 names found in your chats are being replaced; 0 are retired."):
        assert part in page, part
    assert "Once you have messages here" in _flat(_client().get("/requests/checks").text)
    assert "Nothing has been sent yet." in _client().get("/requests/sent").text


def test_a_waiting_request_can_be_approved_for_its_kind(conn, key, gate_open):
    from tealeaves.privacy import outbound
    jid = conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES ('gpu', 'topics', '{}', 'k1', "
                       "'awaiting_approval') RETURNING id").fetchone()[0]
    conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                    VALUES (%s, 'topics', 'outside', '{"hash": "h", "body": {"summaries": ["Person_001 said hi", "x", "y"]}}',
                            '[{"token": "Person_001"}]')""", (jid,))
    conn.commit()
    client = _client()
    page = client.get("/requests").text
    assert "Topics, 3 summaries To the outside model. About " in _flat(page) and "checks passed." in _flat(page)
    assert page.count('name="kind"') == 1 and "let that kind go without asking for 30 days" in page  # one tick for the list
    pid = conn.execute("SELECT id FROM outbound_pending").fetchone()[0]
    preview = client.get(f"/requests/waiting/{pid}").text
    assert "Person_001" in preview and "said hi" in preview and "said hi" not in page
    assert "It holds 3 summaries, about" in _flat(preview) and "Names, numbers and places replaced: 1." in _flat(preview)
    res = client.post("/requests/waiting", data={"approve": pid, "kind": "1"}, follow_redirects=False)
    assert "Topics+requests+go+without+asking+for+30+days" in res.headers["location"]
    assert outbound.approved_types(conn) == ["topics"]
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (jid,)).fetchone()[0] == "pending"
    page = _flat(client.get("/requests").text)
    assert re.search(r"Topics, to the outside model, until \d+ \w+\. Stop", page)
    res = client.post("/requests/approved/topics/stop", follow_redirects=False)
    assert "Stopped" in res.headers["location"] and outbound.approved_types(conn) == []
    assert "no+longer+waiting" in client.post("/requests/waiting", data={"decline": pid},
                                            follow_redirects=False).headers["location"]
    assert "no+longer+waiting" in client.get(f"/requests/waiting/{pid}", follow_redirects=False).headers["location"]
    for nothing in ({}, {"approve": "\u00b2"}, {"decline": "9" * 19}):
        assert client.post("/requests/waiting", data=nothing, follow_redirects=False).headers["location"] == "/requests#waiting"


def _waiting_of(conn, kind: str, n: int) -> list[int]:
    return [r[0] for r in conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements)
                                          SELECT %s, 'outside', '{"body": {}}', '[]' FROM generate_series(1, %s) RETURNING id""", (kind, n))]


def test_approving_a_kind_says_how_many_others_go_with_it(conn, key):
    """They can be on another page of the list, so the number counts every page (#600)."""
    from tealeaves.privacy import outbound
    topics = _waiting_of(conn, "topics", 25)
    conn.commit()
    client = _client()

    def said(url):
        page = client.get(url).text
        found = re.search(r'<p class="key" id="kind-others">(.*?)</p>', page, re.S)
        assert ('aria-describedby="kind-others"' in page) == bool(found)
        return _flat(found[1]) if found else None

    def approve(pid, **data):
        r = client.post("/requests/waiting", data={"approve": pid, "kind": "1"} | data, follow_redirects=False)
        return parse_qs(urlsplit(r.headers["location"]).query)["msg"][0]

    ours = "This also approves the 24 others of this kind that are waiting."
    assert said("/requests") == said("/requests?page=2") == said(f"/requests/waiting/{topics[0]}") == ours
    # one tick for several kinds: how many of each, and a preview speaks of its own kind only
    loops, [person] = _waiting_of(conn, "open_loops", 2), _waiting_of(conn, "person_summary", 1)
    conn.commit()
    names = [outbound.purpose_label(k) for k in ("topics", "open_loops")]
    assert said("/requests") == f"This also approves the others of that kind that are waiting: {names[0]} (24 more); {names[1]} (1 more)."
    assert said(f"/requests/waiting/{topics[0]}") == ours
    assert said(f"/requests/waiting/{loops[0]}") == "This also approves the other one of this kind that is waiting."
    assert said(f"/requests/waiting/{person}") is None
    # and the message afterwards
    assert approve(topics[0], kind="") == "Approved. It goes out once, exactly as previewed."
    assert approve(topics[1]) == ("Approved. Topics requests go without asking for 30 days. "
                                  "The 23 others of this kind that were waiting are approved too.")
    assert approve(loops[0]).endswith(" for 30 days. The other one of this kind that was waiting is approved too.")
    assert said("/requests") is None
    assert approve(person).endswith(" for 30 days.")


def test_the_tick_is_left_out_when_every_request_asks(conn, key):
    """The tick shows only where a kind may go without asking; from a page opened before that changed it is ignored."""
    from tealeaves import config as cfg
    from tealeaves.privacy import outbound
    jid = conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES ('gpu', 'topics', '{}', 'k1', "
                       "'awaiting_approval') RETURNING id").fetchone()[0]
    pid = conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                          VALUES (%s, 'topics', 'mcp', '{"hash": "h", "body": "one line"}', '[]') RETURNING id""",
                       (jid,)).fetchone()[0]
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "always")
    conn.commit()
    client = _client()
    page, preview = client.get("/requests").text, client.get(f"/requests/waiting/{pid}").text
    assert 'name="kind"' not in page + preview
    assert "To the reviewing model, through a connected app." in _flat(page) and "About 2 tokens" in _flat(preview)
    assert "About 2 tokens." in _flat(page) and "checks passed" not in page  # not while one still has to pass
    res = client.post(f"/requests/waiting/{pid}", data={"action": "approve", "kind": "1"}, follow_redirects=False)
    assert res.headers["location"].startswith("/requests?msg=Approved") and outbound.approved_types(conn) == []


def test_a_send_counts_the_names_only_the_checks_found(conn, key):
    """#226: the sent list says how many names the checks caught beyond the ones tealeaves knew: a count, never them."""
    from tealeaves.privacy import outbound
    from tealeaves.privacy.anonymiser import CleanPayload
    reps = [{"token": "Person_001", "source": "known"}, {"token": "Person_009", "source": "llm_sweep"},
            {"token": "Person_009", "source": "llm_sweep"}, {"token": "Place_002", "source": "presidio"}]
    outbound._log(conn, "outside", CleanPayload(payload={"a": 1}, replacements=reps, purpose="topics"), None, None, False)
    outbound._log(conn, "outside", CleanPayload(payload={"a": 1}, replacements=reps[:1], purpose="topics"), None, None, False)
    conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, at)
                    VALUES ('outside', 'topics', 'h', 1, now() - interval '40 days')""")  # from before it was counted
    conn.commit()
    assert conn.execute("SELECT caught FROM outbound_log ORDER BY id").fetchall() == [(2,), (0,), (None,)]
    tags = re.findall(r'<td class="tagged"><span class="tag[^"]*">([^<]+)', _client().get("/requests").text)
    assert sorted(tags) == ["2 names caught", "Checked", "Passed"]


def test_the_last_test_and_where_the_extra_check_is_on_in_a_line():
    from tealeaves import config as cfg
    from tealeaves.api.pages.requests import _checks_now
    at = datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)
    st = {"checks": [{"key": "recall", "ok": True, "recall": 0.97, "mentions": 100, "at": at}]}
    on = lambda a, b: cfg.Config({"anonymiser": {"llm_sweep": a, "llm_sweep_mcp": b}})  # noqa: E731
    line = _checks_now(on(True, False), st, timezone.utc)
    assert line == ("The last test, on 20 Dec, caught 97 of 100 names. The extra check is on for text, and off for "
                    "answers with figures only.")
    assert _checks_now(on(True, True), st, timezone.utc).endswith("The extra check is on.")
    assert _checks_now(on(False, False), {"checks": []}, timezone.utc) == (
        "They haven't been tested on your own chats yet. The extra check is off.")
    assert _checks_now(on(False, True), {"checks": []}, timezone.utc).endswith("The extra check is on for connected apps only.")


def test_the_send_log_shows_eight_then_pages(conn, key):
    for i in range(60):
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, what, size_bytes,
                                                  approved_by, at)
                        VALUES (%s, %s, 'h', 10, %s, %s, 'preview', now() - %s * interval '1 minute')""",
                     ("mcp" if i % 2 else "outside", "mcp:list_people" if i % 2 else "topics",
                      f"Send {i:02}: 3 people", 2048 if i == 0 else 300, i))
    conn.commit()
    client = _client()
    page = _flat(client.get("/requests").text)
    assert "Send 00: 3 people Approved by you 10 tokens" in page and "Send 07" in page and "Send 08" not in page
    assert "Showing 8 of 60. Size in tokens. See every sent request" in page and "Connected app" in page
    full = _flat(client.get("/requests/sent?page=2").text)
    assert "Showing 21 to 40 of 60" in full and "Send 20" in full and "Send 19" not in full


def test_what_an_outside_model_sees(conn, key, singapore):
    from test_people_page import _direct, _import
    _import(conn, [_direct("10", "Ana", 4)])
    conn.execute("UPDATE messages SET body = 'see you at the climbing gym on Saturday, it opens at nine'")
    conn.commit()
    client = _client()
    page = _flat(client.get("/requests/checks").text)  # a visit alone runs no anonymiser (#161)
    assert "Stored here" not in page and "Show a message from your chats" in page
    page = _flat(client.get("/requests/checks", params={"sample": "1"}).text)
    assert "A message from your own chats" in page and "Stored here see you at the climbing gym" in page
    assert "Show another message" in page
    page = _flat(client.get("/requests/checks", params={"text": "Call Ana on 9123 4567"}).text)
    assert "Your text" in page and "Stored here Call Ana on 9123 4567" in page
    sent = page.split("Sent out")[1].split("Names, numbers")[0]
    assert "9123 4567" not in sent


def test_the_menu_calls_it_requests(conn):
    client = _client()
    nav = client.get("/requests/checks").text.split('aria-label="Menu"')[1].split("</nav>")[0]
    assert ">Requests<" in nav


def test_finds_can_be_retired_and_restored_by_check_and_day(conn, key, no_presidio, singapore):
    """#132: a bad batch of saved finds stops being replaced everywhere, without deleting a stand-in."""
    from tealeaves import config as cfg
    from tealeaves.privacy.anonymiser import Anonymiser
    a = Anonymiser(conn, cfg.Config.load(conn))
    a.token_for("person", "Quillon", "presidio")
    a.token_for("person", "Brimley", "llm_sweep")
    a.token_for("person", "Ysolde", "llm_sweep")
    conn.execute("UPDATE pseudonyms SET created_at = now() - interval '10 days' WHERE source = 'presidio'")
    conn.execute("UPDATE pseudonyms SET created_at = now() - interval '10 days' WHERE token = 'Person_002'")
    conn.commit()
    client = _client()
    finds = _flat(client.get("/requests/names").text)
    assert "Name finder 1 0" in finds and "Name model 0 0 None yet" in finds and "Extra check 2 0" in finds
    today = datetime.now(timezone.utc).date().isoformat()
    res = client.post("/requests/names", data={"source": "llm_sweep", "since": today, "action": "retire"},
                      follow_redirects=False)
    assert "Retired+1+Extra+check+finds+saved+on+or+after" in res.headers["location"]
    assert Anonymiser(conn, cfg.Config.load(conn)).clean_text("Brimley and Ysolde", False)[0] == "Person_002 and Ysolde"
    finds = _flat(client.get("/requests/names").text)
    assert "Extra check 1 1" in finds
    res = client.post("/requests/names", data={"source": "llm_sweep", "since": today, "action": "retire"},
                      follow_redirects=False)
    assert "No+Extra+check+finds" in res.headers["location"]
    res = client.post("/requests/names", data={"source": "llm_sweep", "since": "2020-01-01", "action": "restore"},
                      follow_redirects=False)
    assert "Restored+1+" in res.headers["location"]
    assert Anonymiser(conn, cfg.Config.load(conn)).clean_text("Ysolde", False)[0] == "Person_003"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 3  # nothing deleted
    res = client.post("/requests/names", data={"source": "llm_sweep", "since": "", "action": "retire"},
                      follow_redirects=False)
    assert "error=Choose+the+first+day" in res.headers["location"]
    for bad in ({"source": "known", "since": today, "action": "retire"},
                {"source": "presidio", "since": today, "action": "delete"}):
        assert client.post("/requests/names", data=bad, follow_redirects=False).headers["location"] == "/requests/names"
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE retired_at IS NOT NULL").fetchone()[0] == 0


def test_saved_finds_that_are_ordinary_words_can_be_retired_and_restored(conn, key, no_presidio):
    """#138: only the finds that are ordinary words are listed and retired; a name found the same day stays."""
    from tealeaves import config as cfg
    from tealeaves.privacy.anonymiser import Anonymiser
    a = Anonymiser(conn, cfg.Config.load(conn))
    a.token_for("place", "kettle", "presidio")
    a.token_for("person", "creative", "name_model")
    a.token_for("person", "Quillon", "presidio")
    conn.commit()
    client = _client()
    section = client.get("/requests/names").text.split('id="ordinary"')[1]
    assert "2 of the finds replaced everywhere are ordinary English words" in _flat(section)
    assert "creative, kettle" in section and "Quillon" not in section
    res = client.post("/requests/names/ordinary", data={"action": "retire"}, follow_redirects=False)
    assert "Retired+2+saved+finds+that+are+ordinary+words" in res.headers["location"]
    clean = Anonymiser(conn, cfg.Config.load(conn)).clean_text("kettle, creative and Quillon", False)[0]
    assert clean == "kettle, creative and Person_002"
    section = _flat(client.get("/requests/names").text.split('id="ordinary"')[1])
    assert "None of the finds replaced everywhere is an ordinary English word. 2 retired" in section
    res = client.post("/requests/names/ordinary", data={"action": "retire"}, follow_redirects=False)
    assert "No+saved+finds+that+are+ordinary+words+were+left+to+retire" in res.headers["location"]
    res = client.post("/requests/names/ordinary", data={"action": "restore"}, follow_redirects=False)
    assert "Restored+2+" in res.headers["location"]
    assert client.post("/requests/names/ordinary", data={"action": "delete"},
                       follow_redirects=False).headers["location"] == "/requests/names"
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE retired_at IS NOT NULL").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 3  # nothing deleted



def test_saved_finds_another_key_saved_are_counted_with_the_way_out(conn, key):
    """#251: finds the key can't decrypt can't be replaced; the page says how many and how to clear them."""
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    from tealeaves.privacy import anonymiser as an
    assert 'data-key="unreadable-finds"' not in _client().get("/requests/names").text
    old = an.Keyring(Fernet.generate_key().decode())
    an.Anonymiser(conn, cfg.Config.load(conn), keyring=old, name_detector=None).token_for("person", "Zorbelina",
                                                                                         "presidio")
    conn.commit()
    page = _client().get("/requests/names").text
    assert 'data-key="unreadable-finds"' in page and "1 saved find is encrypted with a different pseudonym.key" in page
    assert "or, if it is gone, retire it." in page and "Retire the find that can't be read" in html.unescape(page)
    docs = (Path(__file__).parents[2] / "docs" / "reference" / "threat-model.md").read_text()
    commands = [c for pre in re.findall(r"<pre>(.*?)</pre>", page, re.S) for c in html.unescape(pre).splitlines()]
    assert len(commands) == 3 and "docs/" not in page  # the steps are on the page itself, and the docs have the same ones
    assert all(c in docs.split("### Putting an earlier pseudonym.key back\n")[1] for c in commands), commands
    page = _flat(_client().get("/requests").text)
    assert "1 can't be read with this pseudonym.key" in page and "Fix the names found" in page


def test_a_key_that_was_not_copied_whole_is_named(conn, key, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.privacy import anonymiser as an
    an.Anonymiser(conn, cfg.Config.load(conn), name_detector=None).token_for("person", "Zorbelina", "presidio")
    conn.commit()
    read = cfg.read_secret
    monkeypatch.setattr(cfg, "read_secret", lambda name, *a, **k: read(name, *a, **k)[:-2] if name == "pseudonym.key" else
                        read(name, *a, **k))
    page = _client().get("/requests/names").text
    assert 'data-key="no-key"' in page and "How to put the earlier key back" in page
    assert 'data-key="unreadable-finds"' not in page and 'action="/requests/names/unreadable"' not in page   # nothing to retire


def test_only_the_finds_that_cant_be_read_are_retired(conn, key):
    """#251: after the earlier key is put back, those saved with the newer one are in the way. Another saved the same day
    can be read, so it is still replaced everywhere."""
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    from tealeaves.privacy import anonymiser as an

    def save(name, keyring=None):
        a = an.Anonymiser(conn, cfg.Config.load(conn), name_detector=None, **({"keyring": keyring} if keyring else {}))
        a.token_for("person", name, "presidio")
        conn.commit()
        return a
    save("Quillenby")
    save("Zorbelina", an.Keyring(Fernet.generate_key().decode()))
    client = _client()
    page = html.unescape(client.post("/requests/names/unreadable").text)
    assert "Retired 1 saved find that can't be read." in page and 'data-key="unreadable-finds"' not in page
    a = an.Anonymiser(conn, cfg.Config.load(conn), name_detector=None)
    assert a.unreadable_finds == 0 and a.known_left("Quillenby was here") and not a.known_left("Zorbelina was here")
    assert save("Zorbelina").unreadable_finds == 0   # a check found it again: saved with the key in use
    assert an.Anonymiser(conn, cfg.Config.load(conn), name_detector=None).known_left("Zorbelina was here")
    assert "none was retired" in client.post("/requests/names/unreadable").text


def test_a_visit_runs_no_anonymiser_until_an_example_is_asked_for(conn, key, monkeypatch):
    from tealeaves.api.pages import requests
    calls = []
    monkeypatch.setattr(requests, "_sample", lambda conn, c, text: calls.append(text) or None)
    client = _client()
    page = _flat(client.get("/requests/checks").text)  # no messages yet: nothing to offer
    assert calls == [] and "Once you have messages here" in page and "Show a message" not in page
    page = _flat(client.get("/requests/checks", params={"sample": "1"}).text)
    assert calls == [""] and "Once you have messages here" in page
    client.get("/requests/checks", params={"text": "hello there"})
    assert calls == ["", "hello there"]


def test_a_request_to_the_outside_model_has_the_name_its_kind_has_everywhere(conn):
    """#438: also one logged under the wrong name before, which the page puts right."""
    from tealeaves.privacy import outbound
    for purpose, what in (("outside:session_summary", "Outside:session summary"),
                          ("outside:topics", "Outside:topics: 2 messages"),
                          ("claude:open_loops", "Claude:open loops"),  # as logged up to 0.10.1
                          ("claude:self_profile", None),
                          ("outside:person_labels", outbound.describe("outside:person_labels", {"system": "s"}))):
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, what, size_bytes)
                        VALUES ('outside', %s, 'h', 10, %s, 40)""", (purpose, what))
    conn.commit()
    for path in ("/requests", "/requests/sent"):
        page = _flat(_client().get(path).text)
        assert "Conversation summary" in page and "Topics: 2 messages" in page and "How someone comes across" in page
        assert "Follow-ups" in page and "Your own profile" in page
        assert "Outside:" not in page and "Claude:" not in page


OUTSIDE = {"analysis__outside__enabled": True, "analysis__outside__require_preview": "never",
           "analysis__outside__monthly_token_budget": 0}


def test_a_request_to_the_outside_model_says_how_much_it_holds(conn, key, gate_open, monkeypatch):
    """#451: the prompt is text, which has no parts to count, so the job that wrote it says what is in it."""
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "anonymiser.presidio", False)  # also for what is read when it is sent
    from test_cov_llm_jobs import SmallLLM, _cfg, _ctx, _seed
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=4)
    kinds = ("session_summary", "open_loops", "topics", "person_labels", "self_profile")
    from conftest import goes_outside
    goes_outside(conn, *kinds)
    c = _cfg(analysis__routes={k: "outside" for k in kinds}, **OUTSIDE)
    llm_jobs.job_session_summary(_ctx(conn, c=c), {"chat_id": chat_id})
    for kind in kinds[1:]:
        getattr(llm_jobs, f"job_{kind}")(_ctx(conn, c=c), {"person_id": pid})
    said = [r[0] for r in conn.execute("SELECT what FROM outbound_log ORDER BY id")]
    assert said == ["Conversation summary: 4 messages"] * 4 + [
        "Follow-ups: 4 conversations, 16 messages", "Topics: 4 summaries",
        "How someone comes across: 4 summaries, 8 messages", "Your own profile: 4 summaries, 8 messages"]
    # A history read in several calls: each says its own part, and together they hold it all.
    conn.execute("DELETE FROM outbound_log")
    llm_jobs.job_open_loops(_ctx(conn, SmallLLM(3300), c), {"person_id": pid})
    parts = [tuple(map(int, re.findall(r"\d+", r[0]))) for r in conn.execute("SELECT what FROM outbound_log")]
    assert len(parts) > 1 and tuple(map(sum, zip(*parts))) == (4, 16)


def test_a_long_history_and_a_group_of_topics_say_what_each_call_holds(conn, monkeypatch):
    """The calls that aren't a job's main one: what they say they hold is what their prompt lists."""
    from test_cov_llm_jobs import _cfg, _ctx
    from test_token_budget import NotesLLM, _long_history
    from test_topic_groups import GroupingLLM
    from tealeaves.analysis import llm_jobs
    pid = _long_history(conn, sessions=60)
    conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                    VALUES ('self_by_person', %s, 'all', '1970-01-01', 'msg_length_diff', 2.345)""", (pid,))
    calls, run = [], llm_jobs.Ctx.run

    def spy(self, job_type, system, user, *a, holds=None, **kw):
        calls.append((job_type, kw.get("schema"), user, holds))
        return run(self, job_type, system, user, *a, holds=holds, **kw)
    monkeypatch.setattr(llm_jobs.Ctx, "run", spy)
    c = _cfg(analysis__label_window_days=1000)
    llm_jobs.job_self_profile(_ctx(conn, NotesLLM(9_000), c), {})
    *notes, profile = calls
    assert len(notes) > 1 and {n[1] for n in notes} == {"period_notes"}
    assert [n[3] for n in notes] == [{"summaries": len(re.findall(r"(?m)^S\d+ \(with ", n[2]))} for n in notes]
    assert sum(n[3]["summaries"] for n in notes) == 60
    assert profile[3] == {"notes": profile[2].count("\n- "), "style_measures": 1,
                          "messages": len(re.findall(r"(?m)^\(S\d+\) ", profile[2]))}
    calls.clear()
    llm_jobs.job_topics(_ctx(conn, GroupingLLM(), _cfg(analysis__topics_max=3)), {"person_id": pid})
    grouped = [call for call in calls if call[1] == "topic_group"]
    assert grouped and all(g[3] == {"topics": len(g[2].split("\n"))} for g in grouped)


def test_counts_leave_out_what_a_request_has_none_of():
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import outbound
    assert llm_jobs._fit_holds({"summaries": [200, 200], "samples": [0, 150], "period_notes": 9, "notes_kept": 7}) == {
        "notes": 7, "messages": 0}
    assert outbound.describe("outside:self_profile", {"system": "s", "user": "u"}, {"notes": 7, "messages": 0}) == \
        "Your own profile: 7 notes"
    assert outbound.counts({}, {"topics": 1, "messages": 1, "style_measures": 1, "summaries": 1200}) == \
        "1 topic, 1 message, 1 style measure, 1,200 summaries"


def test_the_preview_of_a_request_to_the_outside_model_reads_line_by_line(conn, key, gate_open):
    """#451: the prompt and the text, each under its own heading, as they would be sent; not JSON on one line."""
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "anonymiser.presidio", False)  # also for what is read when it is sent
    from test_cov_llm_jobs import _cfg, _ctx, _seed
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import outbound
    chat_id, _pid = _seed(conn, sessions=1)
    jid = conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES ('gpu', 'session_summary', '{}', "
                       "'k1', 'awaiting_approval') RETURNING id").fetchone()[0]
    from conftest import goes_outside
    goes_outside(conn, "session_summary")
    ctx = _ctx(conn, c=_cfg(analysis__routes={"session_summary": "outside"}, **OUTSIDE | {
        "analysis__outside__require_preview": "always"}))
    ctx.job_id = jid
    with pytest.raises(outbound.HeldForApproval):
        llm_jobs.job_session_summary(ctx, {"chat_id": chat_id})
    conn.commit()
    pid, body, messages = conn.execute("SELECT id, payload->'body', payload->'messages' FROM outbound_pending").fetchone()
    assert "Conversation summary, 4 messages To the outside model." in _flat(_client().get("/requests").text)
    page = _client().get(f"/requests/waiting/{pid}").text
    assert "It holds 4 messages, about" in _flat(page)
    shown = [html.unescape(re.sub(r"<[^>]+>", "", t)) for t in re.findall(r"<pre[^>]*>(.*?)</pre>", page, re.S)]
    assert shown == [body["system"], body["user"]] == [m["content"] for m in messages] and shown[1].count("\n") == 3
    assert re.findall(r'<h2 id="(text-\d)">([^<]+)</h2>\s*<pre[^>]* aria-labelledby="(text-\d)"', page) == [
        ("text-1", "Instructions", "text-1"), ("text-2", "What the model reads", "text-2")]
    assert '<mark class="tok">Person_' in page and "Ana" not in page
    # A request that waited since before the upgrade has no count, and reads line by line too.
    conn.execute("UPDATE outbound_pending SET payload = payload - 'holds'")
    conn.commit()
    page = _client().get(f"/requests/waiting/{pid}").text
    assert "It holds" not in page and page.count("<pre") == 2
