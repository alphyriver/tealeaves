"""Asking about your chats (#68): storing a question, the ask job that answers it from the closest conversation
summaries with your own model, the Ask pages and a conversation's page, and what deleting, forgetting and chat
deletion take with them. Invented names only. Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import json
import os
import re
from datetime import date, timedelta

import pytest

from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed, _summarise

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _axis(i, lean=0.0):
    v = [0.0] * 1024
    v[i] = 1.0
    v[i + 1] = lean
    return v


def _sessions(conn, chat_id):
    return [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at", (chat_id,))]


def _index(conn, sids, model="local-embed"):
    """Embed each conversation's summary along its own axis: the first is axis 0, the next axis 2, and so on."""
    for i, sid in enumerate(sids):
        conn.execute(  # made from the conversation's current summary, as the indexer records it (#278)
            """INSERT INTO embeddings (scope, ref_id, model, vector, finding_id)
               VALUES ('session', %s, %s, %s::vector, (SELECT id FROM findings WHERE kind = 'summary'
                                                        AND session_id = %s AND superseded_by IS NULL))""",
            (sid, model, json.dumps(_axis(2 * i)), sid))


class AskLLM(FakeLLM):
    """Embeds a question near the conversation it names ("about 2": the third one), and answers with `answer`."""

    def __init__(self, answer=None):
        super().__init__({"ask": answer or (lambda user: {"answer": "You planned lunch at the market.",
                                                          "refs": ["S1", "S2", "S99", "S1"]})})
        self.questions = []

    def embed(self, texts):
        self.questions += texts
        out = []
        for t in texts:
            m = re.search(r"about (\d+)", t)
            out.append(_axis(2 * int(m.group(1)), lean=0.1) if m else [0.01] * 1024)
        return out


@pytest.fixture
def chat(conn):
    chat_id, pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    sids = _sessions(conn, chat_id)
    _index(conn, sids)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id, pid, sids


# ---------------------------------------------------------------- storing a question

def test_a_question_is_stored_with_its_filters_and_queued_ahead_of_background_work(conn, chat):
    from tealeaves import ask, jobs
    _chat_id, pid, _sids = chat
    qid = ask.ask(conn, "  when did we   plan lunch? ", str(pid), "2026-01-01", date(2026, 12, 1))
    q = ask.get(conn, qid)
    assert q["question"] == "when did we plan lunch?" and q["person"] == "Ana" and q["state"] == "waiting"
    assert (q["date_from"], q["date_to"]) == (date(2026, 1, 1), date(2026, 12, 1))
    queue, kind, scope, priority = conn.execute(
        "SELECT queue, type, scope, priority FROM jobs WHERE id = %s", (q["job_id"],)).fetchone()
    assert (queue, kind, scope, priority) == ("gpu", "ask", {"question_id": qid}, ask.PRIORITY) and "ask" in jobs.MODEL_TYPES
    # someone is waiting for it: ahead of the summaries (40 and 45), topics, open loops and labels (60) (owner, #75)
    assert ask.PRIORITY < 40
    assert ask.ask(conn, "anything?") != qid and ask.count(conn) == 2


@pytest.mark.parametrize("text, person, start, end, message", [
    ("   ", "", "", "", "Type a question first."),
    ("x" * 501, "", "", "", "under 500 characters; it is 501"),
    ("ok?", "nobody", "", "", "Pick the person again."),
    ("ok?", "99999", "", "", "kept out or forgotten"),
    ("ok?", "", "soon", "", "The from date isn't a date"),
    ("ok?", "", "", "2026-13-01", "The to date isn't a date"),
    ("ok?", "", "2026-05-02", "2026-05-01", "The from date is after the to date"),
])
def test_a_question_that_cant_be_asked_says_what_to_change(conn, text, person, start, end, message):
    from tealeaves import ask
    with pytest.raises(ask.QuestionError, match=re.escape(message)):
        ask.ask(conn, text, person, start, end)
    assert ask.count(conn) == 0


def test_an_excluded_person_cant_be_asked_about(conn, chat):
    from tealeaves import ask
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (chat[1],))
    with pytest.raises(ask.QuestionError, match="kept out or forgotten"):
        ask.ask(conn, "ok?", chat[1])


def test_jobs_ahead_counts_running_jobs_and_pending_ones_that_go_first(conn):
    from tealeaves import ask, jobs
    assert ask.jobs_ahead(conn, None) == 0
    jobs.enqueue(conn, "classify", {}, priority=20)                    # goes first: lower priority number
    jobs.enqueue(conn, "topics", {"person_id": 1}, priority=60)        # goes after: questions come first
    jobs.enqueue(conn, "rollups", {})                                   # cpu queue: doesn't count
    running = jobs.enqueue(conn, "open_loops", {"person_id": 1}, priority=200)
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (running,))
    qid = ask.ask(conn, "first?")
    later = ask.ask(conn, "second?")
    assert ask.jobs_ahead(conn, ask.get(conn, qid)["job_id"]) == 2
    assert ask.jobs_ahead(conn, ask.get(conn, later)["job_id"]) == 3


# ---------------------------------------------------------------- the ask job

def test_the_answer_reads_the_closest_summaries_and_keeps_only_real_citations(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    _chat_id, pid, sids = chat
    qid = ask.ask(conn, "what was the plan about 2?")
    llm = AskLLM()
    out = llm_jobs.job_ask(_ctx(conn, llm=llm, c=_cfg(analysis__ask_sessions=2)), {"question_id": qid})
    assert out == {"question_id": qid, "read": 2, "cited": 2} and llm.questions == ["what was the plan about 2?"]
    q = ask.get(conn, qid)
    # the closest two (the third conversation, then a tie broken by id) are read in date order
    assert q["state"] == "answered" and q["read"] == [sids[0], sids[2]]
    assert q["answer"] == "You planned lunch at the market." and q["cited"] == [sids[0], sids[2]]
    assert (q["model"], q["prompt_version"]) == ("local-reader", llm_jobs.load_prompt("ask")[0])
    assert q["fit"] == {"closest": 2, "read": 2, "not_indexed": 0, "summarised": 4, "without": 0}
    payload, route, kind = conn.execute("SELECT payload, route, kind FROM findings WHERE kind = 'answer'").fetchone()
    assert payload["made_up_refs"] == 1 and route == "local"   # S99: not a conversation it read
    call = llm.calls[-1]
    assert call["route"] == "local" and call["job_type"] == "ask"
    body = call["messages"][1]["content"]
    assert body.startswith("Question: what was the plan about 2?\n\nConversations:\nS1 (") and ", with Ana): " in body
    assert body.count("\nS") == 2 and "[topics: lunch]" in body


def test_an_answer_says_the_day_and_not_the_reference_the_model_was_given(conn, chat):
    """#587: a small model wrote "asked for a tent in S1" into its answer."""
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "what was the plan about 2?")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(lambda user: {"answer": "Ana asked for a tent in S1 (S1, S2).", "refs": ["S1"]})),
                     {"question_id": qid})
    q = ask.get(conn, qid)
    day = conn.execute("SELECT started_at FROM sessions WHERE id = %s", (q["cited"][0],)).fetchone()[0]
    assert q["answer"].startswith(f"Ana asked for a tent in ({day.astimezone(_ctx(conn).tz):%-d %B %Y}) (")
    assert not re.search(r"\bS\d", q["answer"])


@pytest.mark.parametrize("answer, reads", [
    ("Ana asked for a tent in S3.", "Ana asked for a tent in (3 May 2026)."),
    ("S1 says yes. S12 says no.", "(1 May 2026) says yes. (12 May 2026) says no."),
    ("The conversations S1 and S3 mention it.", "The conversations (1 May 2026) and (3 May 2026) mention it."),
    ("Ana said so in a conversation S1.", "Ana said so in a conversation (1 May 2026)."),
    ("The summary S3 has it, S1's doesn't.", "The summary (3 May 2026) has it, (1 May 2026)'s doesn't."),
    ("It comes up in S1-S3, and S1, S3 and S12.",
     "It comes up in (1 May 2026)-(3 May 2026), and (1 May 2026), (3 May 2026) and (12 May 2026)."),
    ("Yes [S1][S3], twice (S1, S3 and S12).", "Yes [1 May 2026][3 May 2026], twice (1 May 2026, 3 May 2026 and 12 May 2026)."),
    ("Yes (see S1-S3), as S1 says.", "Yes (see 1 May 2026-3 May 2026), as (1 May 2026) says."),
    ("Ana hat in S3 nach einem Zelt gefragt.", "Ana hat in (3 May 2026) nach einem Zelt gefragt."),
    ("Ana\u5728S3\u63d0\u5230\u5e10\u7bf7\u3002", "Ana\u5728(3 May 2026)\u63d0\u5230\u5e10\u7bf7\u3002"),
    ("See s3.", "See (3 May 2026)."),
    ("The S30, an S4 and MS3 stay.", "The S30, an S4 and MS3 stay."), ("", "")])
def test_references_in_an_answer_become_days(answer, reads):
    from tealeaves import ask
    days = {f"S{n}": date(2026, 5, n) for n in (1, 3, 12)}
    assert ask.without_references(answer, days, "What did Ana ask for?") == reads


@pytest.mark.parametrize("said", ["Did she sell the S3?", "did she sell her s3?"])
def test_a_name_that_only_looks_like_a_reference_stays(said):
    from tealeaves import ask
    days = {"S1": date(2026, 5, 1), "S3": date(2026, 5, 3)}
    assert ask.without_references("She sold the S3 in May (S1).", days, said) == "She sold the S3 in May (1 May 2026)."


def test_person_and_date_filters_narrow_what_is_read(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, pid, sids = chat
    from zoneinfo import ZoneInfo
    starts = {sid: s for sid, s in conn.execute("SELECT id, started_at FROM sessions WHERE chat_id = %s",
                                                (chat_id,))}
    middle = starts[sids[1]].astimezone(ZoneInfo("UTC")).date()   # dates are in your time zone
    qid = ask.ask(conn, "about 1", pid, middle, middle)
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    assert ask.get(conn, qid)["read"] == [sids[1]]
    qid = ask.ask(conn, "about 0", pid, middle + timedelta(days=1))
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    assert ask.get(conn, qid)["read"] == sids[2:]


def test_with_nothing_to_read_no_model_is_asked(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 0", None, "2000-01-01", "2000-01-31")
    llm = AskLLM()
    assert llm_jobs.job_ask(_ctx(conn, llm=llm), {"question_id": qid}) == {"question_id": qid, "read": 0, "cited": 0}
    q = ask.get(conn, qid)
    assert q["state"] == "answered" and q["answer"] is None and q["read"] == [] and llm.calls == []


def test_excluded_chats_and_superseded_summaries_are_left_out(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, pid, sids = chat
    conn.execute("UPDATE findings SET superseded_by = id WHERE session_id = %s", (sids[0],))
    qid = ask.ask(conn, "about 0")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    assert sids[0] not in ask.get(conn, qid)["read"]
    conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (chat_id,))
    qid = ask.ask(conn, "about 1")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    assert ask.get(conn, qid)["read"] == []


@pytest.mark.parametrize("out, back", [
    ("UPDATE chats SET excluded = true, skipped_reason = 'excluded' WHERE id = %(chat)s",
     "UPDATE chats SET excluded = false, skipped_reason = NULL WHERE id = %(chat)s"),
    ("UPDATE chats SET skipped_reason = 'size' WHERE id = %(chat)s",
     "UPDATE chats SET skipped_reason = NULL WHERE id = %(chat)s"),
    ("UPDATE chats SET deleted_at = now() WHERE id = %(chat)s", "UPDATE chats SET deleted_at = NULL WHERE id = %(chat)s"),
    ("UPDATE persons SET excluded = true WHERE id = %(person)s",
     "UPDATE persons SET excluded = false WHERE id = %(person)s"),
    ("UPDATE persons SET forgotten_at = now() WHERE id = %(person)s",
     "UPDATE persons SET forgotten_at = NULL WHERE id = %(person)s")],
    ids=["chat kept out", "chat skipped", "chat deleted", "person kept out", "person forgotten"])
def test_what_is_counted_as_searchable_is_what_a_question_finds(conn, chat, out, back):
    """One rule for the count on the page and for the search (#280), and allowing it again brings everything back."""
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, pid, sids = chat

    def reads():
        qid = ask.ask(conn, "about 1")
        llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
        conn.commit()
        return len(ask.get(conn, qid)["read"])

    ids = {"chat": chat_id, "person": pid}
    conn.execute(out, ids)
    assert reads() == 0
    page = _client().get("/ask").text
    assert "There is no conversation to read yet." in page
    conn.execute(back, ids)
    assert reads() == 4
    page = _client().get("/ask").text
    assert "Ask can read 4 of 4 conversations." in page


def test_the_count_tells_apart_what_is_searched_and_what_is_left_out(conn, chat):
    group = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, excluded, skipped_reason)
                            VALUES ('telegram', '901', 'group', 'Climbing', true, 'excluded') RETURNING id""").fetchone()[0]
    mid = conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sent_at, is_me, body)
                          VALUES (%s, '1', now(), true, 'A climb?') RETURNING id""", (group,)).fetchone()[0]
    sid = conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                                message_count, gap_hours, content_hash)
                          VALUES (%s, now(), now(), %s, %s, 1, 6, 'x')
                          RETURNING id""",
                       (group, mid, mid)).fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, chat_id, session_id, payload)
                    VALUES ('summary', 'group', 'local', 'm', 'v1', %s, %s, '{"summary": "A climb."}')""", (group, sid))
    conn.commit()
    page = _client().get("/ask").text
    assert "Ask can read 4 of 4 conversations." in page
    conn.execute("UPDATE chats SET excluded = false, skipped_reason = NULL WHERE id = %s", (group,))
    conn.commit()
    page = _client().get("/ask").text  # a group has nobody of its own to look at, and it counts too
    assert "Ask can read 4 of 5 conversations." in page


def test_the_budget_limits_how_many_summaries_go_in(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 3")
    ctx = _ctx(conn, llm=AskLLM())
    real = ctx.budget

    def tight(job_type, system, kind=None, place=None):
        bud = real(job_type, system, kind)
        bud.tokens = bud.count("Question: about 3\n\nConversations:\n") + 40   # room for one summary
        return bud
    ctx.budget = tight
    llm_jobs.job_ask(ctx, {"question_id": qid})
    assert ask.get(conn, qid)["read"] == [chat[2][3]]


def test_questions_are_answered_locally_only_and_a_deleted_one_is_skipped(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 1")
    llm = AskLLM()
    llm_jobs.job_ask(_ctx(conn, llm=llm, c=_cfg(analysis__routes__ask="outside", analysis__outside__enabled=True)),
                     {"question_id": qid})
    assert [x["route"] for x in llm.calls] == ["local"] and ask.get(conn, qid)["state"] == "answered"
    assert llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": 999}) == {"skipped": "the question was deleted"}
    assert llm_jobs.ask_sessions(_cfg(analysis__ask_sessions="many")) == llm_jobs.ASK_SESSIONS
    assert llm_jobs.ask_sessions(_cfg(analysis__ask_sessions=500)) == 50


def test_the_worker_runs_the_ask_job_with_a_run_record(conn, chat):
    from tealeaves import ask, worker
    qid = ask.ask(conn, "about 2")
    conn.commit()
    job = conn.execute("SELECT id FROM jobs WHERE type = 'ask'").fetchone()[0]
    run = worker.start_run(conn, _cfg(), job, "ask")
    out = worker.run_job(conn, _cfg(), AskLLM(), job, "ask", {"question_id": qid}, run_id=run)
    worker.finish_run(conn, run, "done", out)
    q = ask.get(conn, qid)
    assert q["run_id"] == run and conn.execute("SELECT versions FROM analysis_runs WHERE id = %s",
                                               (run,)).fetchone()[0] == {"prompt.answer": ["ask.v1"]}


# ---------------------------------------------------------------- deleting, forgetting

def _answered(conn, question="about 1", person=None):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, question, person)
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": qid})
    return qid


def test_deleting_a_question_takes_its_answer_and_its_waiting_job(conn, chat):
    from tealeaves import ask
    done, waiting = _answered(conn), ask.ask(conn, "later?")
    assert ask.delete(conn, done) and not ask.delete(conn, done)
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0
    assert ask.delete(conn, waiting) and conn.execute("SELECT count(*) FROM jobs WHERE type = 'ask'").fetchone()[0] == 0
    _answered(conn), ask.ask(conn, "later?")
    assert ask.delete_all(conn) == 2 and ask.count(conn) == 0
    assert ask.forget_sessions(conn, []) == 0


def test_forgetting_a_person_deletes_questions_about_them_and_answers_that_read_them(conn, chat):
    from tealeaves import ask
    from tealeaves.privacy import forget
    _chat_id, pid, _sids = chat
    about = _answered(conn, "about 1", pid)
    read_them = _answered(conn, "about 2")
    waiting = ask.ask(conn, "about 3", pid)
    unrelated = ask.ask(conn, "nothing yet")
    forget.forget(conn, pid)
    left = [r[0] for r in conn.execute("SELECT id FROM questions")]
    assert left == [unrelated] and about not in left and read_them not in left and waiting not in left
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0


def test_deleting_a_chat_deletes_the_answers_that_read_it(conn, chat):
    from tealeaves import ask, chats
    chat_id, _pid, _sids = chat
    _answered(conn)
    kept = ask.ask(conn, "waiting, nothing read")
    chats.delete(conn, chat_id, keep_out=True)
    assert [r[0] for r in conn.execute("SELECT id FROM questions")] == [kept]


# ---------------------------------------------------------------- pages

def test_the_ask_page_asks_and_lists_questions(conn, chat):
    from tealeaves import ask
    c = _client()
    page = c.get("/ask").text
    assert "No questions yet." in page and "Ask can read 4 of 4 conversations.</p>" in page
    assert '<option value="%d">Ana</option>' % chat[1] in page and "Nothing is sent to an outside model." in page
    r = c.post("/ask", data={"question": "about 1", "person": str(chat[1])}, follow_redirects=False)
    qid = ask.recent(conn)[0]["id"]
    assert r.status_code == 303 and r.headers["location"] == f"/ask/{qid}"
    conn.execute("DELETE FROM embeddings WHERE ref_id = %s", (chat[2][0],))
    conn.commit()
    page = c.get("/ask").text
    assert "Waiting for the model" in page and f'href="/ask/{qid}"' in page and "Ask can read 3 of 4 conversations.</p>" in page  # the worker indexes it by itself
    assert "See all" not in page


def test_a_group_gets_no_summary(conn, chat):
    """Also with "Who gets summaries" on everyone, a group gets none, so a question can't find it (#604)."""
    from tealeaves import rebuild, worker
    group = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title)
                            VALUES ('telegram', '902', 'group', 'Climbing') RETURNING id""").fetchone()[0]
    conn.execute("INSERT INTO chat_members (chat_id, person_id) VALUES (%s, %s)", (group, chat[1]))
    worker._queue_llm(conn, _cfg(analysis__tracked_only_llm=False, analysis__embeddings=False), [chat[0], group])
    assert conn.execute("SELECT scope->'chat_id' FROM jobs WHERE type = 'session_summary'").fetchall() == [(chat[0],)]
    assert conn.execute(rebuild.SUMMARY_CHATS, {"tracked_only": False}).fetchall() == [(chat[0],)]
    conn.commit()
    page = _client().get("/ask").text
    assert "Ask can read 4 of 4 conversations." in page  # none in the group yet


@pytest.mark.parametrize("bad, says", [
    ({"date_from": "2026-05-02", "date_to": "2026-05-01"}, "The from date is after the to date"),
    ({"date_from": "2026-05-02", "date_to": "soon"}, "The to date isn't a date"),
    ({"question": "wrenfield " * 60, "date_from": "2026-05-02"}, "Keep the question under 500 characters")])
def test_a_question_that_cant_be_asked_comes_back_in_the_answer_with_what_was_typed(conn, chat, bad, says):
    import html
    typed = {"question": "wrenfield <b>?", "person": str(chat[1]), "date_to": "", **bad}
    r = _client().post("/ask", data=typed, follow_redirects=False)
    assert r.status_code == 422 and "location" not in r.headers
    page = html.unescape(r.text)
    assert says in page and f">{typed['question']}</textarea>" in page and "<b>?" not in r.text
    assert 'value="2026-05-02"' in page and f'<option value="{chat[1]}" selected>' in page
    assert conn.execute("SELECT count(*) FROM questions").fetchone()[0] == 0


def test_a_question_is_never_in_an_address(conn, chat):
    """Addresses are kept in the browser's history and in access logs (#280)."""
    c = _client()
    pages = []
    for data in ({"question": "wrenfield?"}, {"question": "wrenfield?", "person": "999999"},
                 {"question": "wrenfield?", "date_from": "2026-05-02", "date_to": "2026-05-01"}):
        r = c.post("/ask", data=data)
        for hop in [*r.history, r]:
            assert "wrenfield" not in str(hop.url) + hop.headers.get("location", "")
        pages.append(r.text)
    pages += [c.get("/ask").text, c.get("/ask/all").text]
    for page in pages:
        assert "wrenfield" in page
        assert not [u for u in re.findall(r'(?:href|action|src|hx-get)="([^"]*)"', page) if "wrenfield" in u]
    assert "wrenfield" not in c.get("/ask?q=wrenfield").text.split("Your questions")[0]  # an old address no longer fills the form


def test_the_ask_page_with_nothing_summarised_says_so(conn):
    page = _client().get("/ask").text
    assert "There is no conversation to read yet." in page


def test_a_long_list_of_questions_shows_eight_and_pages_the_rest(conn):
    from tealeaves import ask
    for i in range(53):
        ask.ask(conn, f"question {i}?")
    conn.commit()
    c = _client()
    page = c.get("/ask").text
    assert page.count('<span class="mon">') == 8 and "See all 53 questions" in page and "question 52?" in page
    first = c.get("/ask/all").text
    assert len(re.findall(r'href="/ask/\d', first)) == 20 and "Showing 1 to 20 of 53" in first and "question 52?" in first
    last = c.get("/ask/all?page=9").text
    assert "Showing 41 to 53 of 53" in last and "question 0?" in last
    r = c.post("/ask/delete-all", follow_redirects=False)
    assert r.headers["location"] == "/ask?deleted=all-53"
    assert "Deleted every question (53)." in c.get(r.headers["location"]).text
    assert "No questions yet." in c.get("/ask/all").text


def test_a_waiting_question_says_where_it_is_in_line_and_keeps_itself_current(conn, chat):
    from tealeaves import ask, jobs
    jobs.enqueue(conn, "classify", {}, priority=20)
    jobs.enqueue(conn, "session_summary", {"chat_id": 1}, priority=40)   # behind the question: not counted
    qid = ask.ask(conn, "about 1", None, "2026-01-01", "2026-06-30")
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert "1 job ahead of this question" in page and 'data-live-every="5"' in page
    assert "about all your conversations from 1 Jan 2026 to 30 Jun 2026." in page
    conn.execute("DELETE FROM jobs WHERE type = 'classify'")
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.llm_hours", "01:00-07:00")
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert "Next in line for the model." in page and "Questions are answered between 01:00 and 07:00, UTC time." in page
    conn.execute("UPDATE jobs SET status = 'running' WHERE type = 'ask'")
    conn.commit()
    assert "reading the closest conversation summaries now" in _client().get(f"/ask/{qid}").text


def test_a_question_that_a_slow_gateway_put_back_says_so(conn, chat):
    """#511: it said "Next in line for the model" all the time."""
    from tealeaves import ask, jobs
    jobs.enqueue(conn, "classify", {}, priority=20)
    qid = ask.ask(conn, "about 1")
    jid = ask.get(conn, qid)["job_id"]
    conn.execute("UPDATE jobs SET status = 'running', attempts = 1 WHERE id = %s", (jid,))
    jobs.wait_for_gateway(conn, jid, "the gateway didn't answer", 60, answered=False)
    conn.commit()

    def page():
        return " ".join(_client().get(f"/ask/{qid}").text.split())
    assert "The model gateway is slow to answer, or answers with an error. This question goes on by itself." in page() and "ahead of this question" not in page()
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (jid,))  # the next try
    conn.commit()
    assert "slow to answer" not in page() and "reading the closest conversation summaries now" in page()
    jobs.wait_for_model(conn, jid, "the model server isn't answering", 60)  # the gateway answered by then
    conn.commit()
    assert "slow to answer" not in page() and "1 job ahead of this question" in page()


def test_a_waiting_question_says_when_a_one_off_job_holds_the_gpu(conn, chat):
    """#78: questions run on the GPU queue, so while training holds it Ask says that is why they wait."""
    from tealeaves import ask, jobs
    qid = ask.ask(conn, "about 1")
    conn.commit()
    c = _client()
    assert "Questions are paused" not in c.get("/ask").text
    jobs.hold_gpu(conn, "t", "name model training", 3)
    conn.commit()
    page = c.get("/ask").text
    assert "Questions are paused for name model training." in page and "waiting questions go first" in page
    assert "Waiting for name model training to end" in page and "Waiting for the model" not in page
    page = c.get(f"/ask/{qid}").text
    assert "Waiting for name model training to end" in page and "This question goes first once it ends." in page
    conn.execute("UPDATE jobs SET status = 'running' WHERE type = 'ask'")  # taken just before the hold
    conn.commit()
    assert "Questions are paused" not in c.get("/ask").text  # nothing waits, so nothing to explain
    assert "reading the closest conversation summaries now" in c.get(f"/ask/{qid}").text


@pytest.mark.parametrize("start, end, words", [("2026-01-01", "", "from 1 Jan 2026 on"),
                                               ("", "2026-02-01", "up to 1 Feb 2026")])
def test_one_date_alone_is_said_plainly(conn, start, end, words):
    from tealeaves import ask
    qid = ask.ask(conn, "ok?", None, start, end)
    conn.commit()
    assert words in _client().get(f"/ask/{qid}").text


def test_a_failed_question_says_why_and_can_be_asked_again(conn):
    from tealeaves import ask
    qid = ask.ask(conn, "ok?")
    conn.execute("UPDATE jobs SET status = 'failed', attempts = 3, last_error = 'the model server timed out'")
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert "couldn't be answered after 3 tries" in page and "the model server timed out" in page
    assert 'action="/ask"' in page and "Ask again" in page


def test_an_answer_shows_the_conversations_it_came_from(conn, chat):
    from tealeaves import ask
    qid = _answered(conn, "about 2")
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    assert "You planned lunch at the market." in page and "From these conversations" in page
    assert page.count('href="/conversations/') == 4 and "Show the other 2 conversations it read" in page
    assert 'data-live-every="off"' in page and "by local-reader (ask.v1)" in page
    # a conversation regrouped since is counted, not shown
    conn.execute("DELETE FROM sessions WHERE id = %s", (ask.get(conn, qid)["read"][0],))
    conn.commit()
    assert "1 of the conversations it read is gone since" in _client().get(f"/ask/{qid}").text


def test_an_answer_without_citations_or_without_anything_to_read_says_so(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 1")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(lambda user: {"answer": "Lunch, probably.", "refs": []})),
                     {"question_id": qid})
    empty = ask.ask(conn, "about 1", None, "2000-01-01", "2000-01-02")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM()), {"question_id": empty})
    silent = ask.ask(conn, "about 1")
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(lambda user: {"answer": " ", "refs": ["S1"]})), {"question_id": silent})
    conn.commit()
    c = _client()
    assert "names none of the conversations it read, so treat it as unsupported" in c.get(f"/ask/{qid}").text
    assert "Nothing was read: there is no conversation in these dates." in c.get(f"/ask/{empty}").text
    assert "Your model gave no answer." in c.get(f"/ask/{silent}").text


# ---------------------------------------------------------------- what a question could look at (#295)

def _more(conn, n, kind="direct", member=None, excluded=False):
    """n conversations without a summary, in a chat of their own: with Ben, or in a group that member is in."""
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ben') RETURNING id").fetchone()[0] if kind == "direct" else None
    chat_id = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, excluded)
                              VALUES ('telegram', %s, %s, 'Other', %s, %s) RETURNING id""", (f"more-{kind}-{excluded}", kind, pid, excluded)).fetchone()[0]
    if member:
        conn.execute("INSERT INTO chat_members (chat_id, person_id) VALUES (%s, %s)", (chat_id, member))
    conn.execute("""WITH m AS (INSERT INTO messages (chat_id, platform_message_id, sent_at, is_me, body)
                               SELECT %s, g::text, '2020-05-01 12:00+00'::timestamptz + g * interval '1 minute', true, 'Lunch?'
                               FROM generate_series(1, %s) g RETURNING id, chat_id, sent_at)
                    INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count, gap_hours, content_hash)
                    SELECT chat_id, sent_at, sent_at, id, id, 1, 6, 'x' FROM m""", (chat_id, n))
    return pid


def _line(conn, qid):
    conn.commit()
    page = _client().get(f"/ask/{qid}").text
    found = re.search(r'data-key="looked-at">(.*?)</p>', page)
    return found and found[1]


def _asked(conn, *filters, **llm):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 1", *filters)
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(**llm)), {"question_id": qid})
    return qid


def test_an_answer_says_how_little_it_could_look_at(conn, chat):
    """The model finds nothing: in all there is, or in the few conversations that have a summary."""
    nothing = {"answer": lambda user: {"answer": "Nothing is said about that.", "refs": []}}
    everything = _asked(conn, **nothing)
    assert _line(conn, everything) == "Read 4 of 4 conversations with a summary."
    _more(conn, 2390)
    assert _line(conn, _asked(conn, **nothing)) == "Read 4 of 4 conversations with a summary. 2,390 more have none."
    assert _line(conn, everything) == "Read 4 of 4 conversations with a summary."   # as it was when it was answered


def test_the_numbers_are_of_the_question_s_person_and_dates(conn, chat):
    _chat_id, pid, sids = chat
    ben = _more(conn, 3)
    _more(conn, 1, "group", member=pid)
    assert _line(conn, _asked(conn)) == "Read 4 of 4 conversations with a summary. 4 more have none."
    assert _line(conn, _asked(conn, pid)) == "Read 4 of 4 conversations with a summary. 1 more has none."   # a group they share
    assert _line(conn, _asked(conn, ben)) == "Nothing was read: none of 3 conversations has a summary."
    assert _line(conn, _asked(conn, None, "2020-05-01", "2020-05-01")) == "Nothing was read: none of 4 conversations has a summary."
    assert _line(conn, _asked(conn, pid, "2020-05-01", "2020-05-01")) == "Nothing was read: the only conversation has no summary."
    assert _line(conn, _asked(conn, pid, "2000-01-01", "2000-01-31")) == "Nothing was read: there is no conversation with Ana in these dates."
    first = conn.execute("SELECT (started_at AT TIME ZONE 'UTC')::date FROM sessions WHERE id = %s", (sids[0],)).fetchone()[0]
    assert _line(conn, _asked(conn, pid, first - timedelta(days=1), first + timedelta(days=1))) == "Read 1 of 1 conversation with a summary."


def test_what_is_kept_out_is_in_no_number(conn, chat):
    _more(conn, 7, excluded=True)
    assert _line(conn, _asked(conn)) == "Read 4 of 4 conversations with a summary."
    assert "Ask can read 4 of 4 conversations.</p>" in _client().get("/ask").text
    conn.execute("UPDATE chats SET excluded = NOT excluded")
    assert _line(conn, _asked(conn)) == "Nothing was read: none of 7 conversations has a summary."
    assert "Ask can read 0 of 7 conversations, as none has a summary yet." in _client().get("/ask").text


def test_an_answer_from_before_the_numbers_were_kept_shows_none(conn, chat):
    qid = _asked(conn)
    conn.execute("UPDATE findings SET input_ref = input_ref #- '{fit,summarised}' #- '{fit,without}' WHERE kind = 'answer'")
    assert _line(conn, qid) is None


def _button(page):
    form = re.search(r'<form[^>]*action="/search"[^>]*data-key="search-instead">.*?</form>', page, re.S)
    return form and form[0]


def test_the_messages_can_be_searched_instead(conn, chat):
    """With the question's words and person in the form, in no address (#280)."""
    import html
    from tealeaves import ask, search, search_index
    c, done = _client(), _asked(conn, chat[1])
    nothing = _asked(conn, None, "2000-01-01", "2000-01-31")
    failed = ask.ask(conn, "lunch " * 80, chat[1])
    waiting = ask.ask(conn, "lunch?")
    conn.execute("UPDATE jobs SET status = 'failed' WHERE id = (SELECT job_id FROM questions WHERE id = %s)", (failed,))
    conn.commit()
    assert _button(c.get(f"/ask/{done}").text) is None   # nothing is indexed
    search_index.build(conn)
    conn.commit()
    for qid, words, person in ((done, "about 1", chat[1]), (nothing, "about 1", ""), (failed, None, chat[1])):
        page = c.get(f"/ask/{qid}").text
        form = _button(page)
        sent = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
        assert "<button>Search the messages instead</button>" in form and 'method="post"' in form
        assert sent["person"] == str(person) and (words is None or sent["q"] == words)
        assert not [u for u in re.findall(r'(?:href|action|src)="([^"]*)"', html.unescape(page)) if "about 1" in u or "lunch" in u]
    assert len(sent["q"]) <= search.LONGEST and sent["q"].endswith("lunch")   # cut between two words
    found = c.post("/search", data=sent)
    assert found.status_code == 200 and "With Ana" in found.text and "<mark>" in found.text and "?" not in str(found.url)
    assert _button(c.get(f"/ask/{waiting}").text) is None


def test_a_slow_count_is_kept_for_a_minute(conn, chat, monkeypatch):
    from tealeaves import ask
    monkeypatch.setattr(ask, "SLOW", -1)
    monkeypatch.setattr(ask, "_kept", {})
    assert ask.coverage(conn, "local-embed") == (4, 4, 4)
    _more(conn, 1)
    assert ask.coverage(conn, "local-embed") == (4, 4, 4) and ask.coverage(conn, "other-embed") == (0, 4, 5)
    monkeypatch.setattr(ask, "_kept", {})
    assert ask.coverage(conn, "local-embed") == (4, 4, 5)


def test_deleting_from_the_question_page_and_a_gone_question(conn):
    from tealeaves import ask
    qid = ask.ask(conn, "ok?")
    conn.commit()
    c = _client()
    r = c.post(f"/ask/{qid}/delete", follow_redirects=False)
    assert r.headers["location"] == "/ask?deleted=1"
    assert "Deleted the question and its answer." in c.get("/ask?deleted=1").text
    assert c.post(f"/ask/{qid}/delete", follow_redirects=False).headers["location"] == "/ask?deleted=0"
    assert "That question was already deleted." in c.get("/ask?deleted=0").text
    r = c.get(f"/ask/{qid}", follow_redirects=False)
    assert r.status_code == 303 and "That question was deleted." in c.get(r.headers["location"]).text


def test_a_conversation_page_shows_its_summary_and_messages_fifty_to_a_page(conn, chat):
    chat_id, pid, sids = chat
    c = _client()
    page = c.get(f"/conversations/{sids[0]}").text
    assert "planned lunch at the market." in page and "4 messages, starting" in page
    assert page.count('<li id="m') == 4 and f'href="/people/{pid}">Ana</a>' in page and "<h1>With Ana," in page
    # a long group conversation pages its messages, and links to Chats
    from tealeaves import ask
    conn.execute("UPDATE chats SET kind = 'group', counterpart_person_id = NULL, title = 'Lunch club' WHERE id = %s",
                 (chat_id,))
    conn.commit()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ask.conversation, "__defaults__", (3, None))
        second = c.get(f"/conversations/{sids[0]}?page=2").text
    assert "<h1>In Lunch club," in second and "4–4 of 4" in second \
        and f'href="/chats/{chat_id}#conversations">Lunch club</a>' in second
    conn.execute("DELETE FROM findings WHERE session_id = %s", (sids[1],))
    conn.execute("UPDATE messages SET body = NULL, media_type = 'photo' WHERE id IN (SELECT m.id FROM messages m "
                 "JOIN sessions s ON s.id = %s AND m.chat_id = s.chat_id AND m.sent_at BETWEEN s.started_at "
                 "AND s.ended_at)", (sids[1],))
    conn.commit()
    page = c.get(f"/conversations/{sids[1]}").text
    assert "This conversation has no summary yet." in page and ">photo<" in page


def test_a_conversation_that_is_gone_says_why(conn):
    r = _client().get("/conversations/999", follow_redirects=False)
    assert r.status_code == 404 and "This conversation is no longer available</h1>" in r.text
    assert "Its chat was deleted, someone in it was forgotten, or" in r.text


def test_the_menu_and_the_privacy_checks_name_the_ask_page(conn):
    from pathlib import Path
    tpl = Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "templates"
    assert "{{ entry('/ask', 'Ask') }}" in (tpl / "base.html").read_text()
    assert "your questions on Ask" in (tpl / "requests_checks.html").read_text()
    assert 'data-live-every="off"' in (tpl / "ask_question.html").read_text()
    js = (tpl.parent / "static" / "live.js").read_text()
    assert 'liveEvery === "off"' in js


def test_the_dashboards_role_cant_read_questions(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'questions', 'SELECT')").fetchone()[0] is False


# ---------------------------------------------------------------- review of #75

def test_a_narrowed_question_reads_its_full_share_even_when_the_index_is_used(conn, chat):
    """A person filter is applied before the nearest are taken, not after: with the HNSW index, pgvector's few dozen
    nearest overall would hold almost none of one person's conversations. Many other conversations sit closer to
    the question than Ana's, and sequential scans are off, as on a large live table."""
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    chat_id, pid, sids = chat
    other_chat, other = _seed(conn, sessions=2, name="Bo")
    other_session = _sessions(conn, other_chat)[0]
    for i in range(300):  # 300 of Bo's summaries, each right next to the question
        conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'other', %s)",
                     (other_session + 1000 + i, json.dumps(_axis(10, lean=0.001 * i))))
    conn.execute("UPDATE embeddings SET model = 'local-embed' WHERE model = 'other'")
    conn.commit()
    conn.execute("SET enable_seqscan = off")   # for the session: the job commits on its way
    qid = ask.ask(conn, "about 5", pid)
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(), c=_cfg(analysis__ask_sessions=3)), {"question_id": qid})
    assert len(ask.get(conn, qid)["read"]) == 3 and set(ask.get(conn, qid)["read"]) <= set(sids)
    plan = "\n".join(r[0] for r in conn.execute("EXPLAIN SELECT id FROM embeddings ORDER BY vector <=> %s::vector "
                                                 "LIMIT 3", (json.dumps(_axis(10)),)))
    assert "embeddings_hnsw" in plan   # the index would be used, were the search through it


def test_a_question_deleted_while_it_is_answered_leaves_no_answer(conn, chat):
    from tealeaves import ask
    from tealeaves.analysis import llm_jobs
    qid = ask.ask(conn, "about 1")

    def delete_meanwhile(user):
        ask.delete(conn, qid)
        return {"answer": "Lunch.", "refs": ["S1"]}
    out = llm_jobs.job_ask(_ctx(conn, llm=AskLLM(delete_meanwhile)), {"question_id": qid})
    assert out == {"skipped": "the question was deleted while it was being answered"}
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0


def test_an_answer_goes_to_who_stays_when_the_two_are_merged_meanwhile(conn, chat):
    """#673: the person the question was about has gone by the time the model has answered."""
    from tealeaves import ask, people_merge
    from tealeaves.analysis import llm_jobs
    _chat_id, pid, _sids = chat
    keep = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Tan') RETURNING id").fetchone()[0]
    qid = ask.ask(conn, "about 1", pid)

    def merge_meanwhile(user):
        people_merge.merge(conn, keep, pid)
        return {"answer": "Lunch.", "refs": ["S1"]}
    llm_jobs.job_ask(_ctx(conn, llm=AskLLM(merge_meanwhile)), {"question_id": qid})
    q = ask.get(conn, qid)
    assert (q["person_id"], q["answer"]) == (keep, "Lunch.")
    assert conn.execute("SELECT person_id FROM findings WHERE kind = 'answer'").fetchone()[0] == keep


@pytest.mark.parametrize("how", ["chat", "summary"])
def test_a_conversation_gone_while_it_is_answered_asks_again_and_saves_nothing(conn, chat, how):
    from tealeaves import ask, chats
    from tealeaves.analysis import llm_jobs
    chat_id, _pid, sids = chat
    qid = ask.ask(conn, "about 1")
    first_job = ask.get(conn, qid)["job_id"]
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (first_job,))   # as the worker has it

    def change_meanwhile(user):
        if how == "chat":
            chats.delete(conn, chat_id, keep_out=True)   # as when a person is forgotten: their chats go
        else:
            conn.execute("UPDATE findings SET superseded_by = id WHERE kind = 'summary' AND session_id = %s", (sids[0],))
        return {"answer": "Lunch.", "refs": ["S1"]}
    out = llm_jobs.job_ask(_ctx(conn, llm=AskLLM(change_meanwhile)), {"question_id": qid})
    assert out == {"skipped": "a conversation it read changed while it was being answered; asked again"}
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'answer'").fetchone()[0] == 0
    q = ask.get(conn, qid)
    assert q["state"] == "waiting" and q["job_id"] != first_job and q["read"] == []
    assert conn.execute("SELECT priority FROM jobs WHERE id = %s", (q["job_id"],)).fetchone()[0] == ask.PRIORITY


def test_deleting_a_chat_finds_an_answer_saved_while_it_ran(conn, chat):
    """The answers that read a chat are looked for after its conversations are deleted, so one that a job saved
    between the start of the delete and that point is found too."""
    from tealeaves import ask, chats
    chat_id, _pid, _sids = chat
    qid = _answered(conn)
    chats.delete(conn, chat_id, keep_out=False)
    assert ask.get(conn, qid) is None


def test_the_ask_page_and_the_job_count_the_same_embedding_model(conn, chat, monkeypatch):
    from tealeaves import llm
    assert llm.embed_alias(_cfg()) == "local-embed" == llm.LLM(_cfg()).embed_alias
    assert llm.embed_alias(_cfg(analysis__models__embed="other-embed")) == "other-embed"
    assert "Ask can read 4 of 4 conversations" in _client().get("/ask").text
    monkeypatch.setattr(llm, "embed_alias", lambda c: "other-embed")   # the page asks the same function the job does
    assert "Ask can read 0 of 4 conversations" in _client().get("/ask").text


# ---------------------------------------------------------------- questions stay with your own model (#400)

@pytest.fixture
def no_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return tmp_path / "config.yaml"


def test_another_model_for_questions_is_read_as_your_own_and_said(conn, chat, no_yaml, monkeypatch, caplog):
    """An outside model could be picked for them in Settings, and every question then failed."""
    from tealeaves import ask, config as cfg
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(cfg, "_warned_env", set())
    client, name = _client(), "TEALEAVES__ANALYSIS__ROUTES__ASK"

    def says():
        page = " ".join(client.get("/status").text.split())
        return page.split('data-key="ask-route"')[1].split("</div>")[0] if 'data-key="ask-route"' in page else ""

    assert says() == ""
    no_yaml.write_text("analysis: {routes: {ask: outside}}")
    assert "in config.yaml, but that isn&#39;t used while you have a model of your own." in says()
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('analysis.routes.ask', '\"outside\"', 'ui')")
    conn.commit()
    assert "Clear the old choice" in says()
    monkeypatch.setenv(name, "outside")
    assert f"in {name}, but" in says()
    assert [r.getMessage().split(" asks")[0] for r in caplog.records if "read as local" in r.getMessage()] == [
        f"analysis.routes.ask (set in {where})" for where in ("config.yaml", "Settings", name)]  # once each

    c = cfg.Config.load(conn)
    assert cfg.route(c, "ask") == "local" and not cfg.outside_enabled(c)  # and it doesn't switch sending on
    qid = ask.ask(conn, "about 0?")
    llm = AskLLM()
    llm_jobs.job_ask(_ctx(conn, llm, c), {"question_id": qid})
    assert ask.get(conn, qid)["state"] == "answered" and [x["route"] for x in llm.calls] == ["local"]
    conn.commit()

    monkeypatch.delenv(name)
    no_yaml.write_text("")
    res = client.post("/settings/sharing/reset/analysis.routes.ask", follow_redirects=False)
    assert res.headers["location"].startswith("/status?msg=Cleared") and says() == ""
    with pytest.raises(ValueError, match="cannot be changed"):
        cfg.set_ui_setting(conn, "analysis.routes.ask", "outside")


def test_every_route_settings_offers_is_one_its_job_takes(conn, chat, monkeypatch, gate_open):
    from tealeaves import config as cfg
    from tealeaves.analysis import llm_jobs
    from tealeaves.api import settings_page
    chat_id, pid, _sids = chat
    scopes = {"session_summary": {"chat_id": chat_id}, "self_profile": {}}
    page = _client().get("/settings/sharing").text
    offered = [f for r in settings_page.BY_ID["sharing"].rows if r.id == "routes" for f in r.fields if settings_page.offered(f, cfg.Config.load(conn))]
    assert len(offered) == 5 and "analysis.routes.ask" not in page
    assert "Questions you ask are always answered by your own model." in " ".join(page.split())

    class Asked(Exception):
        pass

    def run(self, job_type, *a, **kw):
        raise Asked(job_type, self.route(job_type))

    monkeypatch.setattr(llm_jobs.Ctx, "run", run)
    conn.execute("UPDATE findings SET superseded_by = id WHERE kind = 'summary' AND session_id = %s", (_sids[0],))
    for f in offered:
        job = f.key.removeprefix("analysis.routes.")
        for value, _words in f.choices:
            c = _cfg(analysis__routes={job: value}, analysis__outside={"enabled": True, "require_preview": "never"})
            with pytest.raises(Asked) as asked:
                llm_jobs.HANDLERS[job](_ctx(conn, None, c), scopes.get(job, {"person_id": pid}))
            assert asked.value.args == (job, value) == (job, cfg.route(c, job))
