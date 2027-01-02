"""The whole way on an install without a graphics card (#296): import your chats, find a message by a word with a typing mistake, keep a
follow-up from it and be reminded of it, and no page on the way says that something is broken. With the search model alone, also find it
by words that it doesn't have. Through the pages, as someone who uses
them. Invented names only; what would leave for the service is caught. Needs DATABASE_URL."""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("apprise")

from tealeaves import config as cfg, jobs, notify, passage_vectors, reminder, runs, search_asks, worker  # noqa: E402
from tealeaves.importers import telegram_desktop  # noqa: E402
import test_search_meaning  # noqa: E402
from test_cov_llm_jobs import FakeLLM  # noqa: E402
from test_cov_worker import fake_llm  # noqa: E402, F401  (a fixture)
from test_first_install import _a_new_install, _as_the_worker_finds_it  # noqa: E402, F401  (a fixture)
from test_notify import caught  # noqa: E402, F401  (a fixture)
from test_overview import _client, _flat  # noqa: E402
from test_search_meaning import means, working  # noqa: E402, F401  (a fixture)
from test_reminder_sends import secrets  # noqa: E402, F401  (a fixture)
from test_run_pins import needs_db  # noqa: E402
from test_without_a_card import PAGES, WRONG, _as_the_worker_finds_the_search_model, _way  # noqa: E402

pytestmark = [needs_db, pytest.mark.no_model, pytest.mark.real_reader_place]
YOU, KAI = ("user11", "Sam Orlo"), ("user22", "Kai Moreau")
SAID = [(KAI, "My sister opened the pottery studio last week"), (YOU, "I will bring you the kiln catalogue"), (KAI, "Lovely, thank you")]
LATER = [(KAI, "My train is late again"), (YOU, "No hurry, I am reading")]  # a conversation of its own, two days on


def _export(at, when: datetime):
    """Your whole export from Telegram Desktop, with one chat in it."""
    messages = [{"id": i, "type": "message", "date": f"{when + timedelta(days=2 * (i > len(SAID)), minutes=i):%Y-%m-%dT%H:%M:%S}", "from": name, "from_id": uid, "text": text}
                for i, ((uid, name), text) in enumerate(SAID + LATER, 1)]
    at.write_text(json.dumps({"personal_information": {"user_id": 11, "first_name": "Sam", "last_name": "Orlo", "username": "@sam"},
                              "chats": {"list": [{"name": KAI[1], "type": "personal_chat", "id": 22, "messages": messages}]}}))
    return at


def _work(conn):
    """What the worker does with an import, until it has nothing left that it can take."""
    c, done = cfg.Config.load(conn), set()
    for _ in range(100):
        job = next((j for q in ("cpu", "gpu") if (j := jobs.claim(conn, q, worker._leave(conn, c, False)))), None)
        conn.commit()
        if job is None:
            break
        queue = conn.execute("SELECT queue, type FROM jobs WHERE id = %s", (job[0],)).fetchone()
        worker._run(queue[0], conn, c, *job)
        conn.commit()
        done.add(queue[1])
    assert conn.execute("SELECT type, last_error FROM jobs WHERE last_error IS NOT NULL").fetchall() == []
    return done


@pytest.mark.parametrize("way", ["counts", "search"])
def test_from_an_import_to_the_reminder_without_a_large_model(conn, monkeypatch, tmp_path, secrets, caught, fake_llm, request, way):  # noqa: F811
    """counts: no model at all. search: the search model alone, a made-up one that knows pottery and ceramics as
    one subject. The words find the message in both. The meaning finds it with the search model, once Start is pressed."""
    _way(monkeypatch, way)
    monkeypatch.setattr(runs, "read_routes", lambda c, **_kw: [{"alias": "local-embed", "model": "ollama/bge-m3"}] if way == "search" else [])
    monkeypatch.setattr(notify, "send", notify._send)  # in this process, so that the request is caught
    (_as_the_worker_finds_the_search_model if way == "search" else _as_the_worker_finds_it)(conn)
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    tomorrow = (now + timedelta(days=1)).replace(hour=8, minute=0)
    client, seen = _client(), {}

    def look(path, **form):
        r = client.post(path, data=form) if form else client.get(path)
        assert r.status_code == 200, (path, r.text[:500])
        seen[f"{path} {len(seen)}"] = _flat(r.text)
        return r.text

    for path in PAGES:  # before there is anything
        look(path)
    telegram_desktop.import_file(conn, _export(tmp_path / "result.json", now.replace(tzinfo=None) - timedelta(days=3)), cfg.Config.load(conn))
    conn.commit()
    assert {"post_import", "index_passages"} <= (done := _work(conn)) and not done & jobs.CHAT_TYPES  # which a large model reads
    assert all(not llm.calls for llm in fake_llm)

    # A word with a typing mistake finds the conversation, which has the link to write a follow-up from the message
    found = look("/search", q="potery studio")
    assert "pottery" in found
    link = re.search(r'href="(/follow-ups/new\?message=(\d+))"', found)
    assert "pottery studio" in look(link[1])
    kept = look("/follow-ups/new", message=link[2], text="Ask how the studio is doing", owner="me", kind="promise", due=f"{tomorrow.date()}")
    assert "Ask how the studio is doing" in kept and "Ask how the studio is doing" in look("/follow-ups/next")

    # So do other words, with the search model, once it has read the messages
    other, close = "ceramics workshop", "Close in meaning"
    assert close not in found and close not in look("/search", q=other)
    if way == "search":
        monkeypatch.setattr(test_search_meaning, "SUBJECTS", [("pottery", "ceramics")])
        monkeypatch.setattr(FakeLLM, "embed", lambda self, texts: [means(t) for t in texts])
        monkeypatch.setattr(search_asks, "LLM", worker.LLM)
        monkeypatch.setattr(search_asks, "WAIT", 20)  # seconds, for a busy machine
        request.getfixturevalue("working")  # the worker's thread that asks the model about a search
        assert 'name="on" value="1"><button>Start</button>' in look("/settings/models")
        look("/settings/models/meaning", on="1")
        assert passage_vectors.JOB in _work(conn)
        assert "All 2 conversations are indexed." in look("/settings/models")
        near = look("/search", q=other).partition(f">{close}</h2>")[2]
        assert 0 < near.find("pottery studio") < near.find("train is late")  # the closer one first, though it is older

    # The message about it goes to the service that was given, and says nothing of the chat
    saved = look("/follow-ups/reminder", on="1", day="SU", at="18:00", due_at="08:00", base_url="https://tea.example.com", address="ntfy://ntfy.example/topic")
    assert "ntfy" in saved
    reminder.plan(conn, tomorrow)
    conn.commit()
    while reminder.send_next(tomorrow):
        pass
    assert reminder.last(conn, False)["result"] == notify.SENT
    conn.commit()
    (_method, url, _headers, body, _more), = caught["sent"]
    assert "ntfy.example" in url and "follow-ups/next" in str(body) and not re.search("studio|Kai|pottery", str(body))

    for path in (*PAGES, "/follow-ups/reminder", "/follow-ups/next"):
        look(path)
    for path, page in seen.items():
        assert not [wrong for wrong in WRONG if wrong in page], path
