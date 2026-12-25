"""The Privacy page: what's waiting for your OK, approvals by kind that last 30 days, what has left this server
(described in structure and counts only), what an outside model sees, and who is kept out.
Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timedelta, timezone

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
    assert outbound.describe("mcp:person_profile", {"traits": {"a": 1}}) == "MCP person profile: 1 traits"


def test_every_part_explains_itself_when_empty(conn, key):
    page = _flat(_client().get("/privacy").text)
    for part in ("Nothing is waiting.", "Approved for 30 days None.", "Nothing has left this server.",
                 "Once you have messages here", "Kept out entirely Nobody."):
        assert part in page, part


def test_a_waiting_request_can_be_approved_for_its_kind(conn, key, gate_open):
    from tealeaves.privacy import outbound
    jid = conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES ('gpu', 'topics', '{}', 'k1', "
                       "'awaiting_approval') RETURNING id").fetchone()[0]
    conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                    VALUES (%s, 'topics', 'outside', '{"hash": "h", "body": {"summaries": ["Person_001 said hi", "x", "y"]}}',
                            '[{"token": "Person_001"}]')""", (jid,))
    conn.commit()
    client = _client()
    page = _flat(client.get("/privacy").text)
    assert "1 request. Approving sends exactly what the preview shows, once." in page
    assert "Would send 3 summaries, about" in page and "Names, numbers and places replaced: 1." in page
    assert "Approve this kind for 30 days" in page
    pid = conn.execute("SELECT id FROM outbound_pending").fetchone()[0]
    res = client.post(f"/privacy/waiting/{pid}", data={"action": "approve_type"}, follow_redirects=False)
    assert "Topics+requests+go+without+asking+for+30+days" in res.headers["location"]
    assert outbound.approved_types(conn) == ["topics"]
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (jid,)).fetchone()[0] == "pending"
    page = _flat(client.get("/privacy").text)
    assert re.search(r"Topics Approved on \d+ \w+\. Asks again from \d+ \w+\.", page)
    res = client.post("/privacy/approved/topics/stop", follow_redirects=False)
    assert "Stopped" in res.headers["location"] and outbound.approved_types(conn) == []
    assert "no+longer+waiting" in client.post(f"/privacy/waiting/{pid}", data={"action": "reject"},
                                            follow_redirects=False).headers["location"]


def test_the_send_log_shows_eight_then_pages(conn, key):
    for i in range(60):
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, what, size_bytes,
                                                  approved_by, at)
                        VALUES (%s, %s, 'h', 10, %s, %s, 'preview', now() - %s * interval '1 minute')""",
                     ("mcp" if i % 2 else "outside", "mcp:list_people" if i % 2 else "topics",
                      f"Send {i:02}: 3 people", 2048 if i == 0 else 300, i))
    conn.commit()
    client = _client()
    page = _flat(client.get("/privacy").text)
    assert "Send 00: 3 people, approved by you 2 KB" in page and "Send 07" in page and "Send 08" not in page
    assert "See all 60 sends" in page and "An app connected over MCP" in page
    full = _flat(client.get("/privacy/sent?page=2").text)
    assert "51–60 of 60" in full and "Send 50" in full and "Send 49" not in full


def test_what_an_outside_model_sees(conn, key, singapore):
    from test_people_page import _direct, _import
    _import(conn, [_direct("10", "Ana", 4)])
    conn.execute("UPDATE messages SET body = 'see you at the climbing gym on Saturday, it opens at nine'")
    conn.commit()
    client = _client()
    page = _flat(client.get("/privacy").text)  # a visit alone runs no anonymiser (#161)
    assert "Stored here" not in page and "Show a message from your chats" in page
    page = _flat(client.get("/privacy", params={"sample": "1"}).text)
    assert "A message from your own chats" in page and "Stored here see you at the climbing gym" in page
    assert "Show another message" in page
    page = _flat(client.get("/privacy", params={"text": "Call Ana on 9123 4567"}).text)
    assert "Your text" in page and "Stored here Call Ana on 9123 4567" in page
    sent = page.split("Sent out")[1].split("Names, numbers")[0]
    assert "9123 4567" not in sent


def test_kept_out_lists_excluded_and_forgotten_people(conn, key):
    from test_people_page import _direct, _import
    _import(conn, [_direct("10", "Ana", 4), _direct("11", "Ben", 4)])
    conn.execute("UPDATE persons SET excluded = true WHERE display_name = 'Ana'")
    conn.execute("UPDATE persons SET excluded = true, forgotten_at = now(), display_name = 'Forgotten person' "
                 "WHERE display_name = 'Ben'")
    conn.commit()
    client = _client()
    kept = _flat(client.get("/privacy").text.split('id="kept"')[1])
    assert "Ana Excluded from profiles Include again" in kept and re.search(r"A forgotten person Forgotten on \d+", kept)
    ana = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]
    res = client.post(f"/privacy/people/{ana}/include", follow_redirects=False)
    assert "Ana+is+included+again" in res.headers["location"]
    assert conn.execute("SELECT excluded FROM persons WHERE id = %s", (ana,)).fetchone()[0] is False


def test_the_old_pages_lead_to_privacy(conn):
    client = _client()
    assert client.get("/approvals", follow_redirects=False).headers["location"] == "/privacy#waiting"
    assert client.get("/outbound", follow_redirects=False).headers["location"] == "/privacy/sent"
    assert client.get("/preview?text=hi there", follow_redirects=False).headers["location"] == "/privacy?text=hi+there#sees"
    nav = client.get("/privacy").text.split('aria-label="Contents"')[1].split("</nav>")[0]
    assert ">Waiting and sent<" in nav and "Approvals" not in nav and "Anonymiser preview" not in nav


def test_finds_can_be_retired_and_restored_by_check_and_day(conn, key, singapore):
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
    finds = _flat(client.get("/privacy").text.split('id="finds"')[1].split('id="sees"')[0])
    assert "Presidio 1 0" in finds and "Name model 0 0 None yet" in finds and "Extra check 2 0" in finds
    today = datetime.now().date().isoformat()
    res = client.post("/privacy/finds", data={"source": "llm_sweep", "since": today, "action": "retire"},
                      follow_redirects=False)
    assert "Retired+1+Extra+check+finds+saved+on+or+after" in res.headers["location"]
    assert Anonymiser(conn, cfg.Config.load(conn)).clean_text("Brimley and Ysolde", False)[0] == "Person_002 and Ysolde"
    finds = _flat(client.get("/privacy").text.split('id="finds"')[1].split('id="sees"')[0])
    assert "Extra check 1 1" in finds
    res = client.post("/privacy/finds", data={"source": "llm_sweep", "since": today, "action": "retire"},
                      follow_redirects=False)
    assert "No+Extra+check+finds" in res.headers["location"]
    res = client.post("/privacy/finds", data={"source": "llm_sweep", "since": "2020-01-01", "action": "restore"},
                      follow_redirects=False)
    assert "Restored+1+" in res.headers["location"]
    assert Anonymiser(conn, cfg.Config.load(conn)).clean_text("Ysolde", False)[0] == "Person_003"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 3  # nothing deleted
    res = client.post("/privacy/finds", data={"source": "llm_sweep", "since": "", "action": "retire"},
                      follow_redirects=False)
    assert "error=Choose+the+first+day" in res.headers["location"]
    for bad in ({"source": "known", "since": today, "action": "retire"},
                {"source": "presidio", "since": today, "action": "delete"}):
        assert client.post("/privacy/finds", data=bad, follow_redirects=False).headers["location"] == "/privacy#finds"
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE retired_at IS NOT NULL").fetchone()[0] == 0


def test_saved_finds_that_are_ordinary_words_can_be_retired_and_restored(conn, key):
    """#138: only the finds that are ordinary words are listed and retired; a name found the same day stays."""
    from tealeaves import config as cfg
    from tealeaves.privacy.anonymiser import Anonymiser
    a = Anonymiser(conn, cfg.Config.load(conn))
    a.token_for("place", "kettle", "presidio")
    a.token_for("person", "creative", "name_model")
    a.token_for("person", "Quillon", "presidio")
    conn.commit()
    client = _client()
    section = client.get("/privacy").text.split('id="ordinary"')[1].split('id="sees"')[0]
    assert "2 of the finds replaced everywhere are ordinary English words" in _flat(section)
    assert "creative, kettle" in section and "Quillon" not in section
    res = client.post("/privacy/finds/ordinary", data={"action": "retire"}, follow_redirects=False)
    assert "Retired+2+saved+finds+that+are+ordinary+words" in res.headers["location"]
    clean = Anonymiser(conn, cfg.Config.load(conn)).clean_text("kettle, creative and Quillon", False)[0]
    assert clean == "kettle, creative and Person_002"
    section = _flat(client.get("/privacy").text.split('id="ordinary"')[1].split('id="sees"')[0])
    assert "None of the finds replaced everywhere is an ordinary English word. 2 retired" in section
    res = client.post("/privacy/finds/ordinary", data={"action": "retire"}, follow_redirects=False)
    assert "No+saved+finds+that+are+ordinary+words+were+left+to+retire" in res.headers["location"]
    res = client.post("/privacy/finds/ordinary", data={"action": "restore"}, follow_redirects=False)
    assert "Restored+2+" in res.headers["location"]
    assert client.post("/privacy/finds/ordinary", data={"action": "delete"},
                       follow_redirects=False).headers["location"] == "/privacy#finds"
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE retired_at IS NOT NULL").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 3  # nothing deleted



def test_saved_finds_another_key_saved_are_counted_with_the_way_out(conn, key):
    """#251: finds the key can't decrypt can't be replaced; the page says how many and how to clear them."""
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    from tealeaves.privacy import anonymiser as an
    assert 'data-key="unreadable-finds"' not in _client().get("/privacy").text
    old = an.Keyring(Fernet.generate_key().decode())
    an.Anonymiser(conn, cfg.Config.load(conn), keyring=old, name_detector=None).token_for("person", "Zorbelina",
                                                                                         "presidio")
    conn.commit()
    page = _client().get("/privacy").text
    assert 'data-key="unreadable-finds"' in page and "1 saved find is encrypted with a different pseudonym.key" in page
    assert "retire them below" in page


def test_a_visit_runs_no_anonymiser_until_an_example_is_asked_for(conn, key, monkeypatch):
    from tealeaves.api import app as app_mod
    calls = []
    monkeypatch.setattr(app_mod, "_sample", lambda conn, c, text: calls.append(text) or None)
    client = _client()
    page = _flat(client.get("/privacy").text)  # no messages yet: nothing to offer
    assert calls == [] and "Once you have messages here" in page and "Show a message" not in page
    page = _flat(client.get("/privacy", params={"sample": "1"}).text)
    assert calls == [""] and "Once you have messages here" in page
    client.get("/privacy", params={"text": "hello there"})
    assert calls == ["", "hello there"]
