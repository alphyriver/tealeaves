"""What is ready and what isn't (#394): the setup list of a new install on the Overview and the table on Status, in one set of
words. Synthetic data only; the tests need DATABASE_URL (see conftest.py) and skip without it."""
from __future__ import annotations

import re
import time

import pytest

from test_overview import _ana, _client, _flat
from test_run_pins import needs_db

pytestmark = needs_db
OK, NONE = {"kind": "ok", "last_ok": "today at 02:30"}, {"kind": "none"}


@pytest.fixture(autouse=True)
def _not_the_demo(monkeypatch):
    monkeypatch.delenv("TEALEAVES_DEMO", raising=False)


def _parts(conn, backup=NONE):
    from tealeaves import config as cfg
    from tealeaves import readiness
    return {p["key"]: (p["word"], p["text"]) for p in readiness.parts(conn, cfg.Config.load(conn), backup)}


def _job(conn, kind, status, key="k"):
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', %s, %s, %s)", (kind, key, status))


def _seeded(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.commit()


def test_a_new_install_is_told_the_next_step_and_each_is_ticked_by_what_is_stored(conn):
    from tealeaves import config as cfg
    from tealeaves import db, health
    db.note_first_start(conn)
    conn.commit()
    c = _client()
    flat = _flat(c.get("/").text)
    assert "Setting up 0 of 6 steps done." in flat
    assert "Say who you are Not set up" in flat and "is counted in UTC; if that isn't your time zone" in flat
    assert "Bring in a first chat Not set up Start with the chat of one person you know well." in flat
    assert "Choose whom to track Not set up" in flat and "See that the models answer Waiting For the first job." in flat
    assert "Read a first summary Waiting For your first chats." in flat and "Set up backups Not set up" in flat

    cfg.set_ui_setting(conn, "me.names", ["Test Owner"])
    _seeded(conn)  # chats, a tracked person and summaries, as after the first day
    flat = _flat(c.get("/").text)
    assert "Setting up 5 of 6 steps done." in flat and "Say who you are Done" in flat
    assert "See that the models answer Done The local model has answered." in flat
    assert f'href="/people/{_ana(conn)}">Read the first one</a>' in c.get("/").text
    conn.execute("INSERT INTO backups (status, started_at, finished_at, bytes) VALUES ('done', now(), now(), 5)")
    conn.commit()
    assert "Setting up" not in _flat(c.get("/").text)  # every step is done
    conn.execute("UPDATE persons SET tracked = false")
    health.mark_down(conn, "refused")
    conn.commit()
    assert "Setting up" not in _flat(c.get("/").text)  # and stays put away


def test_an_install_that_had_data_never_sees_the_list_and_closing_it_puts_it_away(conn):
    from tealeaves import config as cfg
    from tealeaves import db, readiness
    _seeded(conn)
    assert "Setting up" not in _flat(_client().get("/").text)  # before the note, too
    db.migrate()  # what every start does
    assert cfg.get_state(conn, readiness.LIST) == "closed"
    conn.execute("DELETE FROM settings WHERE key = 'state.setup_list'")
    conn.execute("TRUNCATE messages, imports CASCADE")
    conn.commit()
    db.migrate()
    assert cfg.get_state(conn, readiness.LIST) == "open"
    c = _client()
    assert "Close this list" in c.get("/").text
    r = c.post("/setup/close", follow_redirects=True)
    assert "The setup list is closed. Status shows what is ready." in _flat(r.text) and "Setting up" not in _flat(r.text)
    db.migrate()
    assert cfg.get_state(conn, readiness.LIST) == "closed"


def test_each_state_says_what_it_waits_for_or_what_to_do(conn):
    from tealeaves import health, jobs, readiness
    assert _parts(conn)["chats"] == ("Not set up", "Nothing has come in yet.")
    assert _parts(conn)["mood"] == ("Waiting", "For your first chats.") and _parts(conn)["ask"] == ("Waiting", "For the first summaries.")
    _seeded(conn)
    conn.execute("DELETE FROM jobs")
    got = _parts(conn, OK)
    assert got["chats"][0] == got["readings"][0] == got["ask"][0] == got["backups"][0] == "Ready"
    assert got["readings"][1] == "3 summaries written." and got["outside"] == ("Turned off", "Nothing goes to an outside model.")
    _job(conn, "topics", "waiting_gate")
    assert _parts(conn)["readings"] == ("Waiting", "For the privacy checks.")
    _job(conn, "topics", "pending", "p")
    assert _parts(conn)["readings"] == ("Waiting", readiness.NO_WORKER)
    lock = jobs.take_worker_lock()
    assert lock is not None and _parts(conn)["readings"] == ("Waiting", "For the worker, which takes one job at a time.")
    _job(conn, "open_loops", "failed", "f")
    assert _parts(conn)["readings"] == ("Failed", "1 job failed. Status says why, and lets you try again.")
    _job(conn, "open_loops", "done", "f")  # the same work done since: nothing to look at
    assert _parts(conn)["readings"][0] == "Waiting"
    health.mark_down(conn, "refused")
    assert _parts(conn)["readings"] == ("Waiting", "For the model server, which isn't answering. The worker tries it again every minute.")
    _job(conn, "session_summary", "running", "r")  # the one that tries whether it is back
    assert _parts(conn)["readings"][1].startswith("For the model server, which isn't answering.")
    health.mark_ok(conn, "local-reader")
    assert _parts(conn)["readings"] == ("Working", "Running now, with 1 more to go.")
    lock.execute("SELECT pg_advisory_unlock_all()")  # closing alone lets go of it a moment later, which can be too late here
    lock.close()
    assert _parts(conn)["readings"] == ("Waiting", readiness.NO_WORKER)  # it stopped in the middle of that job


def test_a_model_that_is_being_downloaded_is_what_its_jobs_wait_for(conn):
    """#369: the bundled Ollama has no model yet on a first start, and the worker holds back the jobs that need it."""
    from tealeaves import config as cfg
    from tealeaves import model_download, readiness
    now = {"model": "reader:14b", "next": [], "done": 1, "total": 9, "for": {"reader:14b": ["reading"], "embedder": ["search"]}}
    for error, words in ((None, "For a model that is being downloaded. The notice on Status says how far it is."),
                         ("no space left", "For a model that couldn't be downloaded. The notice on Status says why, and the worker "
                                           "tries again every minute.")):
        cfg.set_state(conn, model_download.KEY, {**now, "failed": dict.fromkeys(now["for"], error) if error else {}, "at": time.time()})
        got = _parts(conn)
        assert got["readings"] == got["search"] == got["ask"] == ("Waiting", words) and words not in got["mood"]
        steps = readiness.setup(conn, cfg.Config.load(conn), lambda: readiness.parts(conn, cfg.Config.load(conn), NONE))["steps"]
        assert {s["key"]: s["text"] for s in steps}["models"] == words
    # Only the search model is missing: summaries don't wait for it, and the reading model can answer
    cfg.set_state(conn, model_download.KEY, {**now, "for": {"embedder": ["search"]}, "failed": {"embedder": "no space left"}, "at": time.time()})
    got = _parts(conn)
    assert got["search"] == got["ask"] == ("Waiting", words) and words not in got["readings"]
    steps = readiness.setup(conn, cfg.Config.load(conn), lambda: readiness.parts(conn, cfg.Config.load(conn), NONE))["steps"]
    assert not any(s["text"] == words for s in steps)


def test_a_waiting_job_says_what_really_holds_it(conn, monkeypatch):
    from tealeaves import health, jobs, readiness
    from tealeaves.privacy import gate
    _seeded(conn)
    conn.execute("DELETE FROM jobs")
    _job(conn, "post_import", "pending", "i")  # the first step of a new chat, before there is a job for a model
    assert _parts(conn)["mood"] == _parts(conn)["readings"] == ("Waiting", readiness.NO_WORKER)
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    monkeypatch.setattr("tealeaves.rebuild.in_llm_hours", lambda c: False)
    assert _parts(conn)["readings"][1].startswith("For the hours set for analysis") and "one job at a time" in _parts(conn)["mood"][1]
    monkeypatch.setattr(gate, "unchecked", lambda conn: True)
    assert _parts(conn)["readings"][1].startswith("For the name check") and "one job at a time" in _parts(conn)["mood"][1]
    monkeypatch.setattr(jobs, "gpu_hold", lambda conn: {"by": "training"})
    assert "has the GPU" in _parts(conn)["readings"][1] and "has the GPU" in _parts(conn)["mood"][1]
    conn.execute("DELETE FROM jobs")
    assert _parts(conn)["readings"][0] == _parts(conn)["ask"][0] == "Ready"
    _job(conn, "ask", "failed", "a")
    assert _parts(conn)["ask"][0] == "Failed"
    _job(conn, "ask", "done", "b")  # another question, answered since
    assert _parts(conn)["ask"][0] == "Ready"
    health.mark_down(conn, "refused")
    assert _parts(conn)["readings"][0] == _parts(conn)["ask"][0] == "Waiting"
    assert _parts(conn)["mood"] == ("Waiting", "For new messages.")  # no language model is asked for it


def test_many_failed_jobs_take_status_no_time(conn):
    """Each failed job looks for a later one that went well, and there can be many of both (#735)."""
    from tealeaves import jobs
    from tealeaves.api import overview
    _seeded(conn)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) SELECT 'cpu', 'x', 'x' || g, 'pending' FROM generate_series(1, 300) g")
    conn.execute("ANALYZE jobs")  # Postgres last looked when none had failed, and then it goes through both lists for each of them
    conn.execute("DELETE FROM jobs")
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, finished_at)
                    SELECT 'gpu', CASE g % 3 WHEN 0 THEN 'ask' ELSE 'topics' END, 'k' || g % 30000,
                           CASE WHEN g % 6 < 2 AND g > 30000 THEN 'failed' ELSE 'done' END, now() FROM generate_series(1, 60000) g""")
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) VALUES ('gpu', 'topics', 'k7', 'done', now())")
    conn.commit()
    conn.execute("SET LOCAL statement_timeout = '5s'")
    got = _parts(conn)
    assert got["readings"] == ("Failed", "4,999 jobs failed. Status says why, and lets you try again.") and got["ask"] == (
        "Failed", "1 job failed. Status says why, and lets you try again.")  # the last one: a question that went well settles those before it
    assert overview.failed_jobs(conn) == 9_999  # the same work as one of them was done since
    ids = [r[0] for r in conn.execute(f"SELECT id FROM ({jobs.NOT_REDONE}) j ORDER BY id").fetchall()]
    assert ids == [r[0] for r in conn.execute("""SELECT id FROM jobs f WHERE status = 'failed' AND dedupe_key <> 'k7' ORDER BY id""").fetchall()]
    started = time.monotonic()
    assert "of 9,999 jobs that failed." in _flat(_client().get("/status").text) and time.monotonic() - started < 15


def test_models_at_an_outside_address_and_everyone_read(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves import db, readiness
    from tealeaves.privacy import gate
    conn.execute("INSERT INTO imports (platform, source, status) VALUES ('telegram', 'api', 'failed')")
    assert _parts(conn)["chats"] == ("Failed", "The last import failed.")
    db.note_first_start(conn)
    cfg.set_state(conn, readiness.LIST, "open")
    _seeded(conn)
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    monkeypatch.setattr(gate, "embedding_refused", lambda conn, c: "outside")
    got = _parts(conn)
    assert got["outside"] == ("Turned off", readiness.OWN_OUTSIDE)
    assert got["search"] == got["ask"] == ("Failed", readiness.REFUSED)
    monkeypatch.setattr(gate, "reader_place", lambda c: "unknown")
    assert _parts(conn)["outside"] == ("Turned off", readiness.OWN_UNKNOWN)
    monkeypatch.setenv("TEALEAVES_DEMO", "1")  # no model runs there
    assert _parts(conn)["outside"] == ("Turned off", "Nothing goes to an outside model.")
    monkeypatch.delenv("TEALEAVES_DEMO")
    conn.execute("DELETE FROM jobs")
    conn.execute("DELETE FROM findings")
    conn.execute("UPDATE persons SET tracked = false")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM", "false")
    assert _parts(conn)["readings"] == ("Waiting", "For the worker to start.")
    c = cfg.Config.load(conn)
    steps = {s["key"]: s for s in readiness.setup(conn, c, lambda: readiness.parts(conn, c, NONE))["steps"]}
    assert steps["track"]["done"] and "Everyone you talk to one to one is read" in steps["track"]["text"]


def test_someone_to_track_and_a_switched_off_part_are_said(conn, monkeypatch):
    from tealeaves import config as cfg
    _seeded(conn)
    conn.execute("DELETE FROM jobs")
    conn.execute("DELETE FROM findings")
    conn.execute("UPDATE persons SET tracked = false")
    assert _parts(conn)["readings"] == ("Waiting", "For someone to track.")
    conn.execute("UPDATE persons SET tracked = true")
    assert _parts(conn)["readings"] == ("Waiting", "For the worker to start on the people you track.")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__EMBEDDINGS", "false")
    assert _parts(conn)["search"][0] == "Turned off"
    conn.execute("INSERT INTO imports (platform, source, status) VALUES ('telegram', 'api', 'running')")
    assert _parts(conn)["chats"] == ("Working", "An import is running.")
    conn.execute("DELETE FROM imports WHERE status = 'running'")
    cfg.set_state(conn, "telegram_signed_out", {"at": "2026-12-20T10:00:00+00:00"})
    assert _parts(conn)["chats"] == ("Failed", "Telegram signed tealeaves out, so nothing new comes in.")


@pytest.mark.parametrize("backup, word, text", [
    ({"kind": "running"}, "Working", "The first backup is running now."),
    ({"kind": "weekly", "last_ok": "today at 02:30", "error": "full"}, "Ready", "The last one finished today at 02:30. Its weekly copy"),
    ({"kind": "stale", "days": 9}, "Failed", "The newest one is 9 days old."),
    ({"kind": "failed", "error": "no space left"}, "Failed", "The last one failed: no space left.")])
def test_backups_use_the_same_words(conn, backup, word, text):
    got = _parts(conn, backup)["backups"]
    assert got[0] == word and got[1].startswith(text)


def test_status_shows_the_same_words_and_the_demo_says_what_it_leaves_out(conn, monkeypatch):
    from tealeaves import readiness
    _seeded(conn)
    c = _client()
    page = c.get("/status").text
    table = page.split('aria-label="What is ready"')[1].split("</table>")[0]
    assert table.count("<tr data-part=") == 9 and 'data-part="outside" data-state="off"' in table
    assert "This is the demo" not in page
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    page = c.get("/status").text
    assert "left out on purpose" in page and page.count(readiness.LEFT_OUT) == 7
    flat = _flat(c.get("/").text)
    assert "Where to start" in flat and "Setting up" not in flat  # Status already says what is left out


def test_an_account_that_only_reads_gets_no_links_it_cant_open(conn, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin

    def links():
        status, overview = (_client().get(p).text for p in ("/status", "/"))
        return [re.findall(r'href="([^"]+)"', part) for part in (
            status.split('aria-label="What is ready"')[1].split("</table>")[0], overview.split('data-key="setup"')[1].split("</section>")[0])]
    table, steps = links()
    assert "/settings/sharing" in table and {"/settings/account", "/import"} <= {*steps}
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    assert links() == [[h for h in table if "/settings" not in h], [h for h in steps if "/settings" not in h]]
    assert "/import" in links()[0] and "/import" in links()[1]  # which it can open
