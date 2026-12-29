"""The steps on Status reach their end, and say what is left out of them (#599), and its first line says what summaries wait
for while no model can write them (#602). Invented chats only. Needs DATABASE_URL (see conftest.py); skipped without it."""
import os
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from test_cov_llm_jobs import _cfg, _seed, _summarise
from test_cov_worker import _run_once
from test_giving_way import _elsewhere, _summary_job, model  # noqa: F401  (a fixture)
from test_outside_answers import _go_on, topics  # noqa: F401  (a fixture)
from test_overview import _client, _flat

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture(autouse=True)
def _a_server_with_a_worker(monkeypatch):
    from tealeaves import jobs
    monkeypatch.delenv("TEALEAVES_DEMO", raising=False)
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)


def _step(conn, name):
    from tealeaves.api import figures
    return next(s for s in figures.pipeline(conn)["steps"] if s["name"] == name)


def _without_text(conn, chat_id, pid, at, n=2, media="photo", body=None):
    """A conversation of n messages that hold no text."""
    from tealeaves.analysis.sessions import build_sessions
    for k in range(n):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, media_type)
                        VALUES (%s, %s, %s, false, %s, %s, %s)""",
                     (chat_id, f"{media}-{at.timestamp()}-{k}", pid, at + timedelta(minutes=k), body, media))
    build_sessions(conn, chat_id, 3)


# ---- what is left out of a step (#599)

@pytest.mark.parametrize("short, no_text, words", [
    (0, 0, ""), (1, 0, "1 short one needs none"), (1200, 0, "1,200 short ones need none"), (0, 1, "1 without text needs none"),
    (0, 3, "3 without text need none"), (1, 1, "1 short one and 1 without text need none")])
def test_how_many_need_no_summary_in_words(short, no_text, words):
    from tealeaves.analysis import tiny
    assert tiny.need_none(short, no_text) == words


def test_a_conversation_without_text_needs_no_summary(conn):
    from tealeaves import config as cfg
    from tealeaves.api import figures
    start = datetime(2026, 9, 7, 10, tzinfo=timezone.utc)
    chat_id, pid = _seed(conn, sessions=3, start=start)
    _without_text(conn, chat_id, pid, start + timedelta(days=12))
    _without_text(conn, chat_id, pid, start + timedelta(days=15), n=5, media="voice_message", body="")
    _without_text(conn, chat_id, pid, start + timedelta(days=40), n=1)  # and nothing else in October
    conn.commit()
    today = datetime(2026, 11, 20).date()

    def squares():
        return [(q["state"], q["title"]) for q in figures.coverage(conn, today, months=3)["rows"][0]["squares"]]

    assert _step(conn, "Summarised")["note"] == "0 of 3; 3 without text need none"
    assert squares() == [("waiting", "Sep 2026: 0 of 3 conversations summarised; 2 without text need none"),
                         ("done", "Oct 2026: 1 without text needs none"), ("none", "Nov 2026: no messages")]
    _ctx, out = _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False))
    conn.execute("DELETE FROM jobs")
    conn.commit()
    assert out["summarised"] == 3  # what the job itself passes over
    step = _step(conn, "Summarised")
    assert (step["pct"], step["note"]) == (100, "3 of 3; 3 without text need none")
    assert [state for state, _title in squares()] == ["done", "done", "none"]
    conn.execute("DELETE FROM findings WHERE id = (SELECT max(id) FROM findings WHERE kind = 'summary')")
    assert squares()[0] == ("part", "Sep 2026: 2 of 3 conversations summarised; 2 without text need none")
    cfg.set_ui_setting(conn, "analysis.summary_min_messages", 5)  # each is counted once, whatever its length
    assert _step(conn, "Summarised")["note"] == "2 of 3; 3 without text need none"


def test_the_page_draws_a_month_without_anything_to_read_as_read(conn):
    chat_id, pid = _seed(conn, sessions=1, start=datetime.now(timezone.utc) - timedelta(days=100))
    _without_text(conn, chat_id, pid, datetime.now(timezone.utc) - timedelta(days=2))
    _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False))
    conn.execute("DELETE FROM jobs")
    conn.commit()
    page = _client().get("/status").text
    assert re.search(r'<i class="done" title="\w{3} \d{4}: 1 without text needs none">', page) and '<i class="part"' not in page
    assert "Everything imported so far has been read." in _flat(page)


def _person(conn, name, words, tracked=True, days_ago=5, excluded=False):
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES (%s, %s) RETURNING id", (name, tracked)).fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id, excluded)
                           VALUES ('telegram', %s, 'direct', %s, %s) RETURNING id""", (name, pid, excluded)).fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, word_count)
                    VALUES (%s, '1', %s, false, now() - make_interval(days => %s), 'hello', %s)""", (chat, pid, days_ago, words))
    return pid


def _profile(conn, pid):
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('label', gen_random_uuid()::text, %s, 'local', 'local-reader', 'v', '{}')""", (pid,))


def test_the_profiles_step_says_who_wrote_too_little(conn, monkeypatch):
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    assert _step(conn, "Profiles")["note"] == "Nobody tracked yet"
    ana, ben = _person(conn, "Ana", 2000), _person(conn, "Ben", 5000)
    _person(conn, "Untracked", 3, tracked=False)
    _person(conn, "Kept out", 9000, excluded=True)  # their chat isn't analysed, so no profile is made
    assert (_step(conn, "Profiles")["pct"], _step(conn, "Profiles")["note"]) == (0, "0 of 2 people")
    _person(conn, "Cleo", 1999)
    _profile(conn, ana)
    assert (_step(conn, "Profiles")["pct"], _step(conn, "Profiles")["note"]) == (50, "1 of 3 people; 1 has too few words so far")
    _profile(conn, ben)
    assert (_step(conn, "Profiles")["pct"], _step(conn, "Profiles")["note"]) == (100, "2 of 3 people; 1 has too few words so far")
    _person(conn, "Dina", 9000, days_ago=300)  # a lot, but not lately
    assert _step(conn, "Profiles")["note"] == "2 of 4 people; 2 have too few words so far"
    monkeypatch.setenv("TEALEAVES__ANALYSIS__LABEL_WINDOW_DAYS", "400")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__LABEL_MIN_WORDS", "1000")
    assert (_step(conn, "Profiles")["pct"], _step(conn, "Profiles")["note"]) == (50, "2 of 4 people")


def test_the_words_are_counted_as_the_profile_job_counts_them(conn):
    from tealeaves import config as cfg
    from tealeaves.analysis import llm_jobs
    from test_cov_llm_jobs import _ctx
    chat_id, pid = _seed(conn)
    _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False))
    conn.execute("DELETE FROM jobs")
    words = conn.execute("SELECT sum(word_count) FROM messages WHERE sender_person_id = %s", (pid,)).fetchone()[0]
    for least, few in ((words, False), (words + 1, True)):
        cfg.set_ui_setting(conn, "analysis.label_min_words", least)
        conn.commit()
        assert ("too few words" in _step(conn, "Profiles")["note"]) is few
        out = llm_jobs.job_person_labels(_ctx(conn, c=_cfg(analysis__label_min_words=least)), {"person_id": pid})
        assert ("skipped" in out) is few
        conn.execute("DELETE FROM findings WHERE kind = 'label'")


@pytest.mark.parametrize("job", ["session_summary", None])
def test_the_profiles_step_isnt_done_while_it_waits_for_summaries(conn, monkeypatch, job):
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    _person(conn, "Ana", 3)
    if job:
        conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', %s, 'a')", (job,))
    step = _step(conn, "Profiles")
    assert (step["pct"], step["note"]) == ((0, "Waits for summaries") if job else (100, "0 of 1 people; 1 has too few words so far"))


@pytest.mark.parametrize("key, value", [("LABEL_MIN_WORDS", '"2,000"'), ("LABEL_WINDOW_DAYS", "half a year"), ("MAX_SESSION_MESSAGES", "many")])
def test_a_setting_that_isnt_a_number_doesnt_break_the_page(conn, monkeypatch, tmp_path, key, value):
    """The job that reads it fails and says so; the page counts with the default."""
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    (tmp_path / "config.yaml").write_text(f"analysis:\n  {key.lower()}: {value}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    _seed(conn, sessions=1)
    _person(conn, "Ben", 1999)
    conn.commit()
    res = _client().get("/status")
    assert res.status_code == 200 and "0 of 2 people; 2 have too few words so far" in _flat(res.text)


def test_a_long_conversation_is_wanted_only_for_text_that_is_read(conn):
    """Of a very long one a summary reads the start and the end, so text in the middle alone gives it nothing."""
    from tealeaves import config as cfg
    from tealeaves.analysis import tiny
    start = datetime(2026, 9, 7, 10, tzinfo=timezone.utc)
    chat_id, pid = _seed(conn, sessions=1, start=start)
    for day, texts in ((10, (5,)), (20, (3,)), (30, (8,))):  # which of twelve photos have a caption
        _without_text(conn, chat_id, pid, start + timedelta(days=day), n=12)
        conn.execute("UPDATE messages SET body = 'look at this' WHERE platform_message_id = ANY(%s)",
                     ([f"photo-{(start + timedelta(days=day)).timestamp()}-{k}" for k in texts],))
    conn.commit()
    assert _step(conn, "Summarised")["note"] == "0 of 4"
    for limit, said in ((12, "0 of 4"), (9, "0 of 3; 1 without text needs none"), (6, "0 of 1; 3 without text need none"), (1, "0 of 4")):
        monkey = _cfg(analysis__max_session_messages=limit)
        wanted = conn.execute(f"SELECT count(*) FROM sessions s WHERE {tiny.to_read_sql(monkey)}").fetchone()[0]
        cfg.set_ui_setting(conn, "analysis.max_session_messages", limit)
        assert _step(conn, "Summarised")["note"] == said and wanted == int(said.split()[2].strip(";")), limit
    cfg.set_ui_setting(conn, "analysis.max_session_messages", 9)
    conn.commit()
    _ctx, out = _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False, analysis__max_session_messages=9))
    assert out["summarised"] == 3 and _step(conn, "Summarised")["pct"] == 100  # as the job itself does


def _export(conn, *messages):
    from tealeaves.importers.common import ParsedChat
    from test_chat_delete import _import
    _import(conn, "api", [ParsedChat(platform_chat_id="77", kind="direct", title="Ana", member_count=2, member_count_source="api",
                                     counterpart_platform_id="user77", counterpart_name="Ana", messages=list(messages))])


def _message(n, body, edited=None):
    from tealeaves.importers.common import ParsedMessage
    at = datetime(2026, 12, 1, 9, n, tzinfo=timezone.utc)
    return ParsedMessage(platform_message_id=str(n), sent_at=at, sender_platform_id="user77", sender_name="Ana", body=body,
                         edited_at=edited and at + timedelta(hours=edited))


def test_an_edit_that_leaves_the_text_as_it_was_keeps_its_mood(conn):
    from tealeaves import worker
    from tealeaves.analysis import classifier
    c, first = _cfg(analysis__classifier={"backend": "lexicon"}), [_message(1, "good morning"), _message(2, "see you there"), _message(3, "bye")]
    _export(conn, *first)
    classifier.classify_pending(conn, c)
    assert _step(conn, "Moods scored")["pct"] == 100
    # the same text, another text, and none any more
    _export(conn, replace(first[0], edited_at=_message(1, "", 2).edited_at), _message(2, "see you here", 2), _message(3, None, 2))
    assert _step(conn, "Moods scored")["note"] == "1 of 2 messages with text"
    assert conn.execute("SELECT count(*) FROM message_scores").fetchone()[0] == 1
    worker.h_classify(conn, c, None, {})
    assert (_step(conn, "Moods scored")["pct"], _step(conn, "Moods scored")["note"]) == (100, "Every message with text")


def test_a_message_left_without_a_mood_is_scored_after_the_next_start(conn):
    """As an edit left one up to 0.13.0: nothing had it scored again."""
    from tealeaves import worker
    c = _cfg(analysis__classifier={"backend": "lexicon"})
    _seed(conn, sessions=1)
    worker.h_classify(conn, c, None, {})
    conn.execute("DELETE FROM jobs")
    worker._queue_scoring(conn)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0  # nothing is left, so no model is loaded
    conn.execute("DELETE FROM message_scores WHERE message_id = (SELECT min(message_id) FROM message_scores)")
    assert _step(conn, "Moods scored")["note"] == "3 of 4 messages with text"
    worker._queue_scoring(conn)
    assert conn.execute("SELECT type FROM jobs").fetchall() == [("classify",)]
    worker.h_classify(conn, c, None, {})
    assert _step(conn, "Moods scored")["pct"] == 100


def test_a_chat_let_back_in_before_its_moods_were_scored_gets_them(conn):
    from tealeaves import chats, worker
    c = _cfg(analysis__classifier={"backend": "lexicon"})
    chat_id, _pid = _seed(conn, sessions=1)
    chats.keep_out(conn, chat_id)
    worker.h_classify(conn, c, None, {})  # its messages don't count now
    conn.execute("DELETE FROM jobs")
    chats.let_in(conn, chat_id)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'classify'").fetchone()[0] == 1
    worker.h_classify(conn, c, None, {})
    conn.execute("DELETE FROM jobs")
    chats.keep_out(conn, chat_id)
    chats.let_in(conn, chat_id)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'classify'").fetchone()[0] == 0


def test_a_message_whose_text_went_before_it_was_scored_queues_nothing(conn):
    from tealeaves import chats, worker
    _export(conn, _message(1, "good morning"))
    _export(conn, _message(1, None, 2))
    assert conn.execute("SELECT count(*) FROM message_rescore").fetchone()[0] == 1  # still there, and never scored
    conn.execute("DELETE FROM jobs")
    worker._queue_scoring(conn)
    chat_id = conn.execute("SELECT id FROM chats").fetchone()[0]
    chats.keep_out(conn, chat_id)
    chats.let_in(conn, chat_id)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'classify'").fetchone()[0] == 0


# ---- what summaries wait for (#602)

DOWNLOAD = {"model": "reader:14b", "next": [], "done": 1, "total": 9, "failed": {}, "for": {"reader:14b": ["reading"]}}


def _downloading(conn):
    from tealeaves import config as cfg, model_download
    cfg.set_state(conn, model_download.KEY, {**DOWNLOAD, "at": time.time()})


def _no_download(conn):
    from tealeaves import config as cfg, model_download
    cfg.set_state(conn, model_download.KEY, {**DOWNLOAD, "model": None, "failed": {"reader:14b": "no space left"}, "at": time.time()})


def _missing(conn):
    from tealeaves import health
    health.mark_missing(conn, "local-reader", "reader:14b")


def _down(conn):
    from tealeaves import health
    health.mark_down(conn, "refused", alias="local-reader")


def _status(conn):
    """The first line of Status, and the row of the summaries in What is ready."""
    conn.commit()
    page = _client().get("/status").text
    return _flat(page.split('data-key="lede">')[1].split("</p>")[0]), _flat(page.split('data-part="readings"')[1].split("</tr>")[0]), page


HELD = [(_downloading, "for a model that is being downloaded"), (_no_download, "for a model that couldn't be downloaded"),
        (_missing, "for the language model reader:14b, which the model server doesn't have"),
        (_down, "for the model server, which isn't answering")]


@pytest.mark.parametrize("hold, words", HELD)
@pytest.mark.parametrize("trying", [False, True])
def test_status_says_what_summaries_wait_for(conn, monkeypatch, hold, words, trying):
    """trying: also while the job runs that tries every minute whether the model is there."""
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    _seed(conn)
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', 'a', %s),
                    ('gpu', 'session_summary', 'b', 'pending')""", ("running" if trying else "pending",))
    hold(conn)
    lede, ready, page = _status(conn)
    assert lede.endswith(f"Summaries wait {words}: 0 of 4 done.")
    assert "Waiting F" + words[1:] in ready and "Running now" not in ready
    assert "is writing" not in page and 'class="busy" data-step="Summarised"' not in page
    if trying:
        return
    conn.execute("DELETE FROM jobs")  # the summaries are done, and the profiles are held up in the same way
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'person_labels', 'c')")
    lede, _ready, page = _status(conn)
    assert lede.endswith(f"Profiles wait {words}.") and 'class="busy" data-step="Profiles"' not in page


@pytest.mark.parametrize("why, words", [
    ("hours", "for the hours set for analysis, 01:00-02:00"), ("gpu", "for another job that has the GPU to itself"),
    ("names", "for the name check, which reads every text before it goes to your own model, as"),
    ("worker", "for the worker, which doesn't seem to run"), ("stopped", "for the worker, which doesn't seem to run")])
def test_status_says_what_else_holds_them_up(conn, monkeypatch, why, words):
    from tealeaves import jobs, rebuild
    from tealeaves.privacy import gate
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    _seed(conn)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', 'a', %s)",
                 ("running" if why == "stopped" else "pending",))
    if why == "hours":
        monkeypatch.setenv("TEALEAVES__ANALYSIS__LLM_HOURS", "01:00-02:00")
        monkeypatch.setattr(rebuild, "in_llm_hours", lambda c: False)
    elif why == "gpu":
        jobs.hold_gpu(conn, "x", "training", 1)
    elif why == "names":
        monkeypatch.setattr(gate, "unchecked", lambda conn: True)
    else:
        monkeypatch.setattr(jobs, "worker_runs", lambda conn: False)
    lede, ready, page = _status(conn)
    assert f"Summaries wait {words}" in lede and lede.endswith(": 0 of 4 done.") and lede.count(". ") == 1
    assert "Waiting F" + words[1:] in ready and "is writing" not in page


@pytest.mark.parametrize("status, word", [("running", "Working Running now."), ("pending", "Waiting For the worker, which takes one job at a time.")])
def test_status_says_so_while_summaries_are_written(conn, monkeypatch, status, word):
    from tealeaves import health
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    _seed(conn)
    health.mark_ok(conn, "local-reader")
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', 'a', %s)", (status,))
    lede, ready, page = _status(conn)
    assert "The worker is writing conversation summaries: 0 of 4 done." in lede and " wait" not in lede
    assert word in ready and 'class="busy" data-step="Summarised"' in page


def _unchecked(conn):
    from tealeaves.privacy import gate
    gate.note_unchecked(conn)


def test_search_is_working_once_the_indexing_has_stored_something(conn):
    """The search model is marked up only once the job ends, which can take long after an outage."""
    from tealeaves import health
    _seed(conn)

    def search():
        conn.commit()
        return _flat(_client().get("/status").text.split('data-part="search"')[1].split("</tr>")[0])
    conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector, created_at) VALUES
                    ('session', 1, 'local-embed', array_fill(0.1, ARRAY[1024])::vector, now() - interval '1 day')""")
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, started_at) VALUES ('gpu', 'embed_sessions', 'a', 'running',
                    now() - interval '1 minute')""")
    health.mark_down(conn, "refused", alias="local-embed")
    assert "Waiting For the model server, which isn't answering." in search()  # it only tries so far
    conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector) VALUES
                    ('session', 2, 'local-embed', array_fill(0.1, ARRAY[1024])::vector)""")
    assert "Working Running now." in search()


def test_a_model_that_is_back_is_up_from_its_first_answer(conn, model):  # noqa: F811
    """A chat's summaries are one job, which can take hours: Status doesn't say meanwhile that they wait."""
    from tealeaves import health
    _summary_job(conn)
    _down(conn)
    conn.execute("UPDATE settings SET value = jsonb_set(value, '{checked_at}', 'null') WHERE key = 'state.model_server'")  # it is due for a try
    conn.commit()
    down = []
    model.during = staticmethod(lambda n: down.append(_elsewhere(lambda c: health.state(c, "local-reader")["down_since"] is not None)))
    _run_once(conn, "gpu")
    assert down == [True, False, False, False]


# ---- the worker, the first line, the shaded steps and What is ready say the same (#602)

def _own_down(conn):
    """The gateway says where each of your own models runs, so their server has a state of its own."""
    from tealeaves import config as cfg, health, models
    cfg.set_state(conn, models.KEY, {"at": time.time(), "server": "ollama", "routes": [
        {"alias": a, "model": f"ollama/{a}", "place": "lan", "server": "s", "at": "own", "bundled": False} for a in ("local-reader", "local-embed")]})
    health.mark_down(conn, "refused", alias="local-reader")
    assert health.server_of(conn, "local-reader") != health.KEY


def _gateway_down(conn):
    from tealeaves import health
    health.mark_down(conn, "refused", gateway=True)


def _both_down(conn):
    _own_down(conn)
    _gateway_down(conn)


# What is wrong, and what holds a job for your own model and one for the outside model. That one waits for your own model
# too, which makes the extra check of what it sends.
WRONG = {"nothing": (lambda conn: None, "", ""), "own server down": (_own_down, "own server", "own server"), "own server down, no address": (_down, "own server", "own server"),
         "gateway down": (_gateway_down, "gateway", "gateway"), "gateway down as well": (_both_down, "gateway", "gateway"),
         "model missing": (_missing, "missing", "missing"), "model downloading": (_downloading, "download", "download"), "name check": (_unchecked, "names", ""),
         "outside the hours": (lambda conn: None, "hours", "hours")}
SAID = {"own server": "for the model server, which isn't answering", "gateway": "for the model server, which isn't answering",
        "missing": "for the language model reader:14b, which the model server doesn't have", "download": "for a model that is being downloaded",
        "names": "for the name check, which reads every text before it goes to your own model",
        "hours": "for the hours set for analysis, 01:00-02:00"}
JOBS = [(s, t) for s in (None, "pending", "running") for t in (None, "pending", "running") if s or t]


@pytest.mark.parametrize("wrong", WRONG)
@pytest.mark.parametrize("topics", ["local", "outside"])
@pytest.mark.parametrize("summaries", ["local", "outside"])
def test_the_worker_and_every_part_of_status_agree(conn, monkeypatch, summaries, topics, wrong):
    from tealeaves import config as cfg, rebuild, worker
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    if wrong == "outside the hours":
        monkeypatch.setenv("TEALEAVES__ANALYSIS__LLM_HOURS", "01:00-02:00")
        monkeypatch.setattr(rebuild, "in_llm_hours", lambda c: False)
    for key, route in (("SESSION_SUMMARY", summaries), ("TOPICS", topics)):
        monkeypatch.setenv(f"TEALEAVES__ANALYSIS__ROUTES__{key}", route)
    _seed(conn)
    hold, own, outside = WRONG[wrong]
    hold(conn)
    conn.commit()
    c = cfg.Config.load(conn)
    left, route = worker._leave(conn, c, False), {"session_summary": summaries, "topics": topics}
    for job, to in route.items():  # what the worker does
        assert cfg.route(c, job) == to and (job in left) is bool(outside if to == "outside" else own), job
    for jobs_ in JOBS:
        conn.execute("DELETE FROM jobs")
        at_hand = {job: status for job, status in zip(route, jobs_) if status}
        for job, status in at_hand.items():
            conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', %s, %s, %s)", (job, job, status))
        # One that runs goes on, except where it is the one that tries whether its model is back
        waits = {job: SAID[why] for job, status in at_hand.items() if (why := outside if route[job] == "outside" else own) and (
            status == "pending" or why == "gateway" or route[job] == "local" and why not in ("names", "hours"))}
        goes_on = [job for job in at_hand if job not in waits]
        lede, ready, page = _status(conn)
        case = (jobs_, lede, ready)
        s, t = "session_summary", "topics"
        assert ("The worker is writing conversation summaries" in lede) is (s in goes_on), case
        assert (f"Summaries wait {waits.get(s)}" in lede) is (s in waits) and ("Summaries wait" in lede) is (s in waits), case
        assert ("The worker is updating profiles." in lede) is (t in goes_on and s not in goes_on), case
        assert ("Profiles wait" in lede) is (t in waits and s not in waits), case
        assert "Profiles wait" not in lede or f"Profiles wait {waits[t]}" in lede, case
        assert ('class="busy" data-step="Summarised"' in page) is (s in goes_on), case
        assert ('class="busy" data-step="Profiles"' in page) is (t in goes_on), case
        said = "Working Running now" if any(at_hand[job] == "running" for job in goes_on) else \
            "Waiting For the worker, which takes one job at a time." if goes_on else "Waiting F" + next(iter(waits.values()))[1:]
        assert said in ready, case


def _extra_check_only(monkeypatch):
    """The privacy checks pass whenever your own model can make the extra check."""
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": (e := gate._extra_check(conn, c, "lan"))["ok"], "checks": [e]})


@pytest.mark.parametrize("hold, then", [(_own_down, "waiting_gate"), (_missing, "waiting_gate"), (_downloading, "pending")])
def test_an_outside_job_waits_for_your_own_model_and_isnt_a_failed_try(conn, topics, monkeypatch, hold, then):  # noqa: F811
    """Nothing is sent without the extra check, so taking the job earlier would only use up its tries (#602)."""
    _extra_check_only(monkeypatch)
    hold(conn)
    conn.commit()
    _run_once(conn, "gpu")
    assert conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (topics.job,)).fetchone() == ("pending", 0)
    for _ in range(4):  # a minute later each time, and more often than a job that fails is tried
        assert _go_on(conn, topics) == (then, 0) and topics.sent == []


@pytest.mark.parametrize("status, words", [("awaiting_approval", "for your OK"), ("waiting_budget", "for the outside model budget"),
                                           ("waiting_gate", "for every privacy check to pass")])
def test_the_first_line_says_what_a_job_set_aside_waits_for(conn, monkeypatch, status, words):
    monkeypatch.setenv("COMPOSE_PROFILES", "ollama")
    _seed(conn)
    for job, said in (("session_summary", f"Summaries wait {words}: 0 of 4 done."), ("topics", f"Profiles wait {words}.")):
        conn.execute("DELETE FROM jobs")
        conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', %s, 'a', %s)", (job, status))
        lede, ready, page = _status(conn)
        assert lede.endswith(said) and "Waiting F" + words[1:] in ready and 'class="busy"' not in page
