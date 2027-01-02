"""Follow-ups the owner decided about (#289): what is saved, what a later run may and may not do with it, and what goes
with a deleted chat. The conversations are made up."""
import os
import re
from datetime import date, timedelta
from html import unescape

import pytest

pytest.importorskip("psycopg")

from test_cov_llm_jobs import NOW, FakeLLM, _cfg, _ctx, _summarise  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TABLE = "I'll book a table for Friday"
SECOND = "I'll book a table for the party in May too"
BOOKED = "Booked, Friday at seven"


def _chat(conn, key, name, parts, after=0, keep=None):
    """A one-to-one chat with a conversation for each of parts: (days ago, [what was said]), theirs and yours in turn,
    yours first. Returns its id and the person's. after: how many messages it had before; keep: a job to leave."""
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs, n = [], after
    for days, said in parts:
        for k, body in enumerate(said):
            n += 1
            mine = k % 2 == 0
            msgs.append(ParsedMessage(platform_message_id=str(n), sent_at=NOW - timedelta(days=days) + timedelta(minutes=k),
                                      sender_platform_id="user1" if mine else f"user{key}",
                                      sender_name="Me" if mine else name, body=body))
    _import(conn, "api", [ParsedChat(platform_chat_id=str(key), kind="direct", title=name, member_count=2,
                                     member_count_source="api", counterpart_platform_id=f"user{key}",
                                     counterpart_name=name, messages=msgs)])
    chat, pid = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = %s", (str(key),)).fetchone()
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    build_sessions(conn, chat, 3)
    _summarise(conn, chat)
    conn.execute("DELETE FROM jobs WHERE id IS DISTINCT FROM %s", (keep,))
    conn.commit()
    return chat, pid


def _number(user, text):
    """(S-ref, number) of the message that says text, read off the transcript as a model would."""
    ref = None
    for line in user.splitlines():
        if m := re.match(r"=== (S\d+) ", line):
            ref = m[1]
        elif line.endswith(f": {text}"):
            return ref, int(re.match(r"#(\d+) ", line)[1])
    return None


def _model(found=(), later=()):
    """A stand-in model. found: (message, what it is, extra fields) for each suggestion; later: (ref, says, message)."""
    def answer(user):
        loops = []
        for text, says, extra in found:
            if at := _number(user, text):
                loops.append({"text": says, "owner": "me", "kind": "promise", "session_ref": at[0], "messages": [at[1]],
                              "status": "open", **extra})
        if loops or not later:
            return {"loops": loops, "found": []}
        return {"loops": [], "found": [{"ref": ref, "says": says, "session_ref": at[0], "message": at[1]}
                                       for ref, says, text in later if (at := _number(user, text))]}
    return FakeLLM({"open_loops": answer})


def _run(conn, pid, llm):
    from tealeaves.analysis import llm_jobs
    res = llm_jobs.job_open_loops(_ctx(conn, llm=llm), {"person_id": pid})
    conn.commit()
    return res


def _mid(conn, text):
    return conn.execute("SELECT id FROM messages WHERE body = %s", (text,)).fetchone()[0]


def _today(conn):
    from tealeaves.api.pages.shared import _today as today
    return today(conn)


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app, follow_redirects=True)


def _flat(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _suggested(conn):
    from tealeaves.api import figures
    return [o["text"] for o in figures.follow_ups(conn)]


@pytest.fixture
def key(tmp_path, monkeypatch):
    """A pseudonym.key, as every install has: call it for another one."""
    from cryptography.fernet import Fernet
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))

    def new():
        (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    new()
    return new


@pytest.fixture
def ana(conn):
    """Ana's chat with one suggestion found in it: (chat, person, the suggestion's id)."""
    chat, pid = _chat(conn, 77, "Ana", [(5, [TABLE, "great"])])
    first = _today(conn) - timedelta(days=90)   # the transcripts count their days from the first one the job reads
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {"due": f"Day {(date(2026, 12, 25) - first).days} Fri"})]))
    return chat, pid, conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()[0]


def test_a_choice_saves_the_suggestion_with_its_message_and_the_models_date_as_a_guess(conn, ana):
    from tealeaves import follow_ups
    chat, pid, finding = ana
    today = _today(conn)
    res = follow_ups.save(conn, finding, "kept", today)
    assert res["was"] is None and _suggested(conn) == []
    [o] = follow_ups.listed(conn, "kept", today)
    assert (o["text"], o["mine"], o["due"], o["due_by"], o["found_by"]) == (
        "Book a table for Friday", True, date(2026, 12, 25), "model", "model")
    assert o["mid"] == _mid(conn, TABLE) and o["sid"] and o["later"] is None
    assert conn.execute("SELECT model, prompt_version FROM follow_ups").fetchone() == ("local-reader", "open_loops.v3")
    again = follow_ups.save(conn, finding, "done", today)
    assert again.pop("at") > res["at"] and again == {"id": o["id"], "was": "kept", "until": None, "state": "done"}
    assert follow_ups.counts(conn, today) == {"kept": 0, "snoozed": 0, "closed": 1}  # never saved twice
    follow_ups.set_due(conn, o["id"], None)
    assert follow_ups.listed(conn, "closed", today)[0]["due"] is None


@pytest.mark.parametrize("state", ["kept", "done", "elsewhere", "dismissed"])
def test_a_later_run_respects_the_choice_even_in_other_words(conn, ana, state):
    from tealeaves import follow_ups
    _chat_id, pid, finding = ana
    follow_ups.save(conn, finding, state, _today(conn))
    res = _run(conn, pid, _model([(TABLE, "Reserve the table on Friday night", {})]))
    assert res["known"] == 1 and _suggested(conn) == []
    assert conn.execute("SELECT state, text FROM follow_ups").fetchall() == [(state, "Book a table for Friday")]


def test_a_second_unrelated_booking_is_another_follow_up(conn):
    """The same words, the same person, another matter: never merged, whether in another message or in the same one."""
    from tealeaves import follow_ups
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (5, [SECOND, "thanks"])])
    _run(conn, pid, _model([(TABLE, "Book a table", {})]))
    follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()[0], "done", _today(conn))
    res = _run(conn, pid, _model([(TABLE, "Book a table", {}), (SECOND, "Book a table", {})]))
    assert res["known"] == 1 and _suggested(conn) == ["Book a table"]
    assert conn.execute("SELECT payload->'messages'->0 FROM findings WHERE kind = 'open_loop' AND follow_up_id IS NULL "
                        "AND superseded_by IS NULL").fetchone()[0] == _mid(conn, SECOND)
    # two from one message: the closest in words is the one decided about, and one with no word in common stays
    _run(conn, pid, _model([(TABLE, "Bring the wine", {}), (TABLE, "Book the table", {})]))
    assert _suggested(conn) == ["Bring the wine"]


@pytest.mark.parametrize("found, saved, same", [
    ("Reserve the table on Friday night", "Book a table for Friday", True),
    ("Book the tables, Friday", "Book a table for Friday", True),
    ("Book a table", "Book a table for Friday", True),
    ("Book a table for Friday at 7", "Reserve a table for Friday", True),
    ("Book the big table for Friday", "Book a table for Friday", False),
    ("Book the table", "Book the table cloth", False),
    ("Book a table. Order a cake", "Book a table", False),
    ("Book a cab for Friday", "Book a table for Friday", False),
    ("Book a table for Saturday", "Book a table for Friday", False),
    ("Book a table and a cab for Friday", "Book a table for Friday", False),
    ("Cancel the table for Friday", "Book a table for Friday", False),
    ("Table for Friday", "Cab for Friday", False),
    ("Pay the 30 for the tickets", "Pay the 50 for the tickets", False)])
def test_one_key_word_that_differs_is_another_follow_up(conn, ana, found, saved, same):
    """From the same message: hidden by mistake can't be seen, so in doubt it is suggested again."""
    from tealeaves import follow_ups
    _chat_id, pid, finding = ana
    conn.execute("UPDATE findings SET payload = payload || jsonb_build_object('text', %s::text) WHERE id = %s", (saved, finding))
    follow_ups.save(conn, finding, "done", _today(conn))
    _run(conn, pid, _model([(TABLE, found, {})]))
    assert _suggested(conn) == ([] if same else [found])


def test_a_saved_one_outlives_the_days_a_run_reads_and_is_never_called_done_for_it(conn, ana):
    from tealeaves import follow_ups
    _chat_id, pid, finding = ana
    follow_ups.save(conn, finding, "kept", _today(conn))
    conn.execute("UPDATE messages SET sent_at = sent_at - interval '200 days'")
    conn.execute("UPDATE sessions SET started_at = started_at - interval '200 days', ended_at = ended_at - interval '200 days'")
    assert _run(conn, pid, _model())["loops"] == 0
    assert _suggested(conn) == [] and follow_ups.counts(conn, _today(conn))["kept"] == 1
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["later"] is None


def test_a_later_message_may_have_settled_it_and_the_choice_stays_yours(conn):
    from tealeaves import follow_ups
    from tealeaves.analysis.sessions import build_sessions
    chat, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "lovely"])])
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {})]))
    fid = follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()[0],
                          "kept", _today(conn))["id"]
    # an answer about the message it comes from, an unknown follow-up, an unknown message or another word is dropped
    llm = _model(later=[("F1", "done", TABLE), ("F9", "done", BOOKED), ("F1", "perhaps", BOOKED), ("F1", "done", "not said")])
    assert _run(conn, pid, llm)["possibly_settled"] == 0
    _nothing_read(conn)
    res = _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    assert (res["checked"], res["possibly_settled"]) == (1, 1)
    [o] = follow_ups.listed(conn, "kept", _today(conn))
    assert o["state"] == "kept" and o["later"]["says"] == "Possibly done" and o["later"]["text"] == BOOKED
    assert o["later"]["mid"] == _mid(conn, BOOKED) and o["later"]["mine"]
    # read once: the next run has nothing new to look at, and saying it is still open takes the message off for good
    assert "checked" not in _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    follow_ups.still_open(conn, fid, o["later"]["mid"])
    assert "checked" not in _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["later"] is None
    # messages grouped again: it still leads to the conversation its message is in now
    conn.execute("DELETE FROM sessions WHERE chat_id = %s", (chat,))
    build_sessions(conn, chat, 3)
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["sid"] is not None


def test_a_check_that_fails_keeps_the_new_suggestions_and_reads_the_same_messages_next_time(conn):
    from tealeaves import follow_ups, llm
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, SECOND])])
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {})]))
    follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()[0], "kept", _today(conn))
    conn.commit()

    def fails(error):
        first = _model([(SECOND, "Book a table for the party", {})])

        def answer(user):
            if "Follow-ups:" in first.calls[-1]["messages"][0]["content"]:
                raise error
            return found(user)
        found = first.answers["open_loops"]
        first.answers["open_loops"] = answer
        return first

    with pytest.raises(llm.ModelServerDown):  # holds the job, which runs again whole
        _run(conn, pid, fails(llm.ModelServerDown("the model server is down")))
    conn.rollback()
    assert _suggested(conn) == []
    for error in (llm.LLMError("not JSON"), llm.ModelTooSlow("too slow", server_up=True)):
        res = _run(conn, pid, fails(error))
        assert (res["loops"], res["not_checked"], res["check_error"]) == (1, 1, str(error)) and "checked" not in res
        assert _suggested(conn) == ["Book a table for the party"]
        assert _furthest(conn) == {}
    assert _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))["possibly_settled"] == 1


def test_a_long_conversation_is_read_whole_for_what_settles_a_follow_up(conn, monkeypatch):
    from tealeaves import follow_ups
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "OPEN_LOOPS_MESSAGES", 6)
    said = [f"line {n}" for n in range(40)]
    said[20] = BOOKED  # in the middle, which a search for new follow-ups leaves out
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"] + [f"old {n}" for n in range(30)]), (2, said)])
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {})]))
    fid = follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE kind = 'open_loop'").fetchone()[0],
                          "kept", _today(conn))["id"]
    # read up to the end of the first conversation: what came after is read whole, and what came before isn't read again
    _have_read(conn, NOW - timedelta(days=9) + timedelta(minutes=25))
    llm = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, llm)["possibly_settled"] == 1
    checks = [m["content"] for c in llm.calls if "Follow-ups:" in c["messages"][0]["content"] for m in c["messages"] if m["role"] == "user"]
    read = re.findall(r": (line \d+|old \d+|" + BOOKED + ")$", "\n".join(checks), re.M)
    assert read == [f"old {n}" for n in range(14, 30)] + said
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["id"] == fid


def _saved(conn, pid, text="Book a table for Friday", said=TABLE, state="kept", **extra):
    """A suggestion found in the message that says so, with your choice about it."""
    from tealeaves import follow_ups
    _run(conn, pid, _model([(said, text, extra)]))
    return follow_ups.save(conn, conn.execute(
        "SELECT id FROM findings WHERE kind = 'open_loop' AND superseded_by IS NULL").fetchone()[0], state, _today(conn))["id"]


def _have_read(conn, to):
    """As if a run had read everything sent up to then for every follow-up."""
    conn.execute("""INSERT INTO follow_up_reads (follow_up_id, message_id)
                    SELECT u.id, m.id FROM follow_ups u, messages m WHERE m.sent_at <= %s ON CONFLICT DO NOTHING""", (to,))


def _nothing_read(conn):
    conn.execute("DELETE FROM follow_up_reads")
    conn.execute("DELETE FROM follow_up_read_to")


def _furthest(conn):
    """{follow-up: the newest message that was read for it}."""
    return dict(conn.execute("""SELECT DISTINCT ON (u.id) u.id, m.body FROM follow_ups u, messages m
                                LEFT JOIN follow_up_read_to t ON t.chat_id = m.chat_id
                                WHERE (t.follow_up_id = u.id AND m.id <= t.read_id AND (t.until IS NULL OR m.sent_at <= t.until))
                                   OR EXISTS (SELECT 1 FROM follow_up_reads r WHERE r.follow_up_id = u.id AND r.message_id = m.id)
                                ORDER BY u.id, m.sent_at DESC, m.id DESC""").fetchall())


def _later(conn):
    """The messages that may have settled a follow-up, in the order they were sent."""
    return [r[0] for r in conn.execute("""SELECT m.body FROM follow_up_messages l JOIN messages m ON m.id = l.message_id
                                          WHERE l.role = 'later' ORDER BY m.sent_at, m.id""")]


def _checks(llm):
    return [c for c in llm.calls if "Follow-ups:" in c["messages"][0]["content"]]


def test_nothing_is_written_while_the_model_is_asked(conn, ana):
    """A row written before a call stays locked for as long as the model takes, and your Keep or Done waits for it."""
    _chat_id, pid, _ = ana
    _saved(conn, pid)
    conn.commit()
    llm = _model([(TABLE, "Book a table for Friday", {})])
    ask, written = llm.complete_json, []

    def asked(*args, **kwargs):
        # inside the job's own transaction: an id is only given to one that has written
        written.append(conn.execute("SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation WHERE l.pid = "
                                    "pg_backend_pid() AND l.mode = 'RowExclusiveLock' "
                                    "AND c.relname IN ('findings', 'follow_ups')").fetchone()[0])
        return ask(*args, **kwargs)
    llm.complete_json = asked
    _run(conn, pid, llm)
    assert _checks(llm) and len(written) == len(llm.calls) >= 2 and not any(written)


def test_what_is_in_a_chat_you_keep_out_is_never_read_for_what_settles_it(conn, ana):
    chat, pid, _ = ana
    _saved(conn, pid)
    llm = _model()
    _run(conn, pid, llm)
    assert _checks(llm)
    other, _ = _chat(conn, 88, "Ana's work", [(1, ["hello there", "hi"])])
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (pid, other))  # the same person, elsewhere
    _nothing_read(conn)
    conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (chat,))
    llm = _model()
    _run(conn, pid, llm)
    assert not _checks(llm) and not any("Book a table" in str(c["messages"]) for c in llm.calls)


def test_a_check_counts_as_made_from_the_conversations_its_follow_ups_are_from(conn, monkeypatch):
    """So a request held for your approval is deleted with them, as its text holds the follow-up's words."""
    from tealeaves.analysis import llm_jobs
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "nice"])])
    _saved(conn, pid)
    _have_read(conn, NOW - timedelta(days=5))
    of, run = {}, llm_jobs.Ctx.run

    def noted(self, job, *args, **kwargs):
        of[kwargs.get("schema", job)] = sorted(kwargs["session_ids"])
        return run(self, job, *args, **kwargs)
    monkeypatch.setattr(llm_jobs.Ctx, "run", noted)
    _run(conn, pid, _model())
    assert of["follow_up_check"] == [r[0] for r in conn.execute("SELECT id FROM sessions ORDER BY id")] and len(of["follow_up_check"]) == 2


def test_a_conversation_without_a_summary_can_settle_one_and_only_what_was_read_counts_as_read(conn):
    from tealeaves import follow_ups
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "nice"])])
    fid = _saved(conn, pid)
    _have_read(conn, NOW - timedelta(days=5))
    sid = conn.execute("SELECT id FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()[0]
    conn.execute("DELETE FROM findings WHERE kind = 'summary' AND session_id = %s", (sid,))
    llm = _model(later=[("F1", "done", BOOKED)])
    ask = llm.complete_json

    def asked(*args, **kwargs):  # a message comes in while the model reads
        out = ask(*args, **kwargs)
        conn.execute("UPDATE sessions SET ended_at = %s WHERE id = %s", (NOW, sid))
        return out
    llm.complete_json = asked
    assert _run(conn, pid, llm)["possibly_settled"] == 1
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["later"]
    assert _furthest(conn) == {fid: "nice"}


@pytest.mark.parametrize("dates, given, due", [
    ("relative", "Day 95 Fri", 95), ("relative", "Day 95", 95), ("relative", "2023-10-06", None), ("relative", "soon", None),
    ("absolute", "2026-12-25", date(2026, 12, 25)), ("absolute", "2026-12-25 Fri 18:00", date(2026, 12, 25)),
    ("absolute", "2026-12-251", None), ("absolute", "on 2026-12-25", None), ("absolute", "Day 95", None), ("absolute", None, None)])
def test_a_due_day_is_read_as_the_transcript_writes_days(conn, dates, given, due):
    """With days counted, a model never sees a date: one it gives is made up."""
    from tealeaves.analysis import llm_jobs
    chat, pid = _chat(conn, 77, "Ana", [(1, [TABLE, "great"])])
    ctx = _ctx(conn, llm=_model([(TABLE, "Book a table", {"due": given})]), c=_cfg(anonymiser__dates=dates))
    llm_jobs.job_open_loops(ctx, {"person_id": pid})
    system = ctx.llm.calls[0]["messages"][0]["content"]
    assert ('"due": "Day 14"' in system) == (dates == "relative") and "{day}" not in system
    line = next(ln for m in ctx.llm.calls[0]["messages"] for ln in m["content"].splitlines() if ln.endswith(TABLE))
    assert ("[Day " in line) == (dates == "relative")
    got = conn.execute("SELECT payload->>'due' FROM findings WHERE kind = 'open_loop'").fetchone()[0]
    if isinstance(due, int):
        due = NOW.astimezone(ctx.tz).date() - timedelta(days=90) + timedelta(days=due)
    assert got == (due.isoformat() if due else None)


@pytest.mark.parametrize("messages, kept", [(["#1"], 1), (["1"], 1), (None, 0), ([1, 1, 1, 1, 1], 3), ([99, "x", True], 0)])
def test_a_slip_in_what_a_loop_adds_loses_only_that(conn, messages, kept):
    from jsonschema import validate
    from tealeaves.analysis import llm_jobs
    _chat_id, pid = _chat(conn, 77, "Ana", [(1, [TABLE, "great"])])
    answer = {"text": "Book a table", "owner": "me", "session_ref": "S1", "messages": messages, "due": None}
    if messages != [99, "x", True]:
        validate({"loops": [answer]}, llm_jobs.SCHEMAS["open_loops"])
    _run(conn, pid, FakeLLM({"open_loops": lambda user: {"loops": [answer]}}))
    [(text, ids)] = conn.execute("SELECT payload->>'text', coalesce(payload->'messages', '[]') FROM findings WHERE kind = 'open_loop'")
    assert text == "Book a table" and len(ids) == kept


def test_a_follow_up_with_only_a_name_in_common_is_another_one(conn):
    """Both name Ana, and both are from one message: a decision about one says nothing about the other."""
    both = "I'll book us a table, and send you the photos"
    _chat_id, pid = _chat(conn, 77, "Ana", [(1, [both, "great"])])
    _saved(conn, pid, "Book Ana a table", both, "dismissed")
    _run(conn, pid, _model([(both, "Send Ana the photos", {})]))
    assert _suggested(conn) == ["Send Ana the photos"]
    _run(conn, pid, _model([(both, "Book the table", {})]))
    assert _suggested(conn) == []


def test_a_choice_about_one_that_names_no_message_is_remembered(conn):
    _chat_id, pid = _chat(conn, 77, "Ana", [(1, [TABLE, "great"])])
    _saved(conn, pid, state="done", messages=[])
    _run(conn, pid, _model([(TABLE, "Book the table on Friday", {"messages": []})]))
    assert _suggested(conn) == []


def test_a_choice_made_before_the_prompt_asked_for_the_message_is_remembered(conn):
    """As on an upgrade: the saved one stands at the first message, and the next run names the one it is really from."""
    chat, pid = _chat(conn, 77, "Ana", [(9, ["hello there", "hi", TABLE, "great"]), (1, ["morning", "hi", TABLE, "ok"])])
    _saved(conn, pid, state="dismissed", messages=[])
    sid = conn.execute("SELECT session_id FROM findings WHERE follow_up_id IS NOT NULL").fetchone()[0]
    _run(conn, pid, _model([(TABLE, "Book the table on Friday", {})]))
    same = conn.execute("SELECT session_id FROM findings WHERE superseded_by IS NULL AND kind = 'open_loop'").fetchone()[0] == sid
    assert same and _suggested(conn) == []
    # in another conversation it is another booking, with the same words or not
    conn.execute("UPDATE findings SET follow_up_id = NULL, session_id = (SELECT max(id) FROM sessions WHERE id <> %s)", (sid,))
    from tealeaves import follow_ups
    assert follow_ups.match(conn, pid) == 0 and len(_suggested(conn)) == 1


def test_the_same_words_are_the_same_also_when_they_are_all_small(conn):
    from tealeaves import follow_ups
    assert follow_ups._alike("Be with Ana", "be with  Ana", {"ana"}) == 1.0
    assert follow_ups._alike("Be with Ana", "Be for Ana", {"ana"}) == follow_ups._alike("", "x") == 0.0


def test_a_suggestion_that_a_later_run_replaced_isnt_saved(conn, ana):
    """A page opened before the run still shows it; saved, it would stand beside the new one."""
    from tealeaves import follow_ups
    _chat_id, _pid, finding = ana
    new = conn.execute("""INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload)
                          SELECT kind, 'new', person_id, session_id, route, 'other', prompt_version, payload FROM findings
                          WHERE id = %s RETURNING id""", (finding,)).fetchone()[0]
    conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (new, finding))
    with pytest.raises(LookupError):
        follow_ups.save(conn, finding, "kept", _today(conn))
    assert follow_ups.save(conn, new, "kept", _today(conn))["state"] == "kept"


def test_still_open_takes_off_only_the_message_that_was_shown(conn, ana):
    from tealeaves import follow_ups
    today = _today(conn)
    _chat(conn, 78, "Ben", [(1, [BOOKED, "moved to nine"])])
    fid = follow_ups.save(conn, ana[2], "kept", today)["id"]
    follow_ups.possibly(conn, fid, _mid(conn, BOOKED), "done", "m", "v", None)
    follow_ups.possibly(conn, fid, _mid(conn, "moved to nine"), "moved", "m", "v", None)
    later = lambda: follow_ups.listed(conn, "kept", today)[0]["later"]  # noqa: E731
    assert later()["text"] == "moved to nine"
    follow_ups.still_open(conn, fid, later()["mid"])
    assert later()["text"] == BOOKED and later()["says"] == "Possibly done"


def test_a_check_that_stops_halfway_keeps_what_it_had_read(conn, monkeypatch):
    from tealeaves import follow_ups, llm
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "OPEN_LOOPS_MESSAGES", 4)
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice", "a", "b"]), (2, ["c", "d", "e", "f"])])
    _saved(conn, pid)
    monkeypatch.setattr(llm_jobs.tb, "pack", lambda blocks, bud, **_kw: [[i] for i in range(len(blocks))])   # a call for each
    model = _model(later=[("F1", "done", BOOKED)])
    find = model.answers["open_loops"]

    def answer(user):
        if _checks(model)[-1:] == model.calls[-1:] and ": f" in user:
            raise llm.LLMError("not JSON")
        return find(user)
    model.answers["open_loops"] = answer
    res = _run(conn, pid, model)
    assert (res["possibly_settled"], res["not_checked"], res["check_error"]) == (1, 1, "not JSON")
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["later"]["text"] == BOOKED
    assert _furthest(conn) == {o["id"]: "b" for o in follow_ups.listed(conn, "kept", _today(conn))}   # the next run starts after it


def test_a_long_list_of_saved_ones_is_checked_a_few_at_a_time(conn, monkeypatch):
    from tealeaves import follow_ups
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_AT_ONCE", 2)
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "nice"])])
    ids = [follow_ups.write(conn, _mid(conn, TABLE), f"Thing number {n}", "me", "promise") for n in range(5)]
    _have_read(conn, NOW - timedelta(days=5))
    model = _model(later=[("F2", "done", BOOKED)])
    res = _run(conn, pid, model)
    assert (res["checked"], res["possibly_settled"]) == (5, 2)   # the second of each full pair
    assert [c["messages"][0]["content"].count("Thing number") for c in _checks(model)] == [2, 2, 1]
    settled = {o["id"] for o in follow_ups.listed(conn, "kept", _today(conn)) if o["later"]}
    assert settled == {ids[1], ids[3]}


def test_no_more_groups_are_asked_about_after_slow_answers(conn, monkeypatch):
    from tealeaves import follow_ups, llm
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_AT_ONCE", 1)
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "nice"])])
    for n in range(5):
        follow_ups.write(conn, _mid(conn, TABLE), f"Thing number {n}", "me", "promise")
    model = _model([(TABLE, "Bring the wine", {})])
    find = model.answers["open_loops"]

    def answer(user):
        if _checks(model)[-1:] == model.calls[-1:]:
            raise llm.ModelTooSlow("too slow", server_up=True)
        return find(user)
    model.answers["open_loops"] = answer
    res = _run(conn, pid, model)
    assert len(_checks(model)) == llm_jobs.SLOW_ANSWERS < 5
    assert (res["not_checked"], res["check_error"], res["loops"]) == (5, "too slow", 1) and "checked" not in res


def _long_wait(conn, days):
    """A chat with two messages on each of these many days, and a follow-up written from the first."""
    from tealeaves import follow_ups
    _chat_id, pid = _chat(conn, 77, "Ana", [(days - n, [f"day {n}", f"so {n}"]) for n in range(days)])
    return pid, follow_ups.write(conn, _mid(conn, "day 0"), "Return the ladder", "me", "promise")


def test_one_from_an_old_message_is_caught_up_with_over_several_runs(conn, monkeypatch):
    from tealeaves import follow_ups
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_MESSAGES", 6)
    pid, fid = _long_wait(conn, 10)
    new = follow_ups.write(conn, _mid(conn, "day 9"), "Ask about the wine", "me", "question")
    model = _model([("day 9", "Bring the wine", {})])
    res = _run(conn, pid, model)
    # the newest first, which has one message to read; the old one has its share after it
    assert ["Ask about" in c["messages"][0]["content"] for c in _checks(model)] == [True, False]
    assert (res["checked"], res["still_reading"], res["loops"]) == (1, 1, 1)
    assert _furthest(conn) == {fid: "day 3", new: "so 9"}
    # the rest is read by runs of its own, which look for nothing new, until there is none left
    runs = 0
    while job := conn.execute("DELETE FROM jobs WHERE type = 'open_loops' RETURNING scope").fetchone():
        assert job[0] == {"person_id": pid, "check": True}
        model = _model(later=[("F1", "done", "so 7")])
        res = llm_jobs.job_open_loops(_ctx(conn, llm=model), job[0])
        assert len(_checks(model)) == len(model.calls) == 1 and "loops" not in res
        runs += 1
    assert runs == 3 and res == {"checked": 1, "possibly_settled": 0} and _suggested(conn) == ["Bring the wine"]
    assert _furthest(conn) == {fid: "so 9", new: "so 9"}
    assert {o["id"]: o["later"] and o["later"]["text"] for o in follow_ups.listed(conn, "kept", _today(conn))} == {fid: "so 7", new: None}
    assert "skipped" in llm_jobs.job_open_loops(_ctx(conn, llm=_model()), {"person_id": pid, "check": True})


def test_a_run_that_stops_between_two_messages_with_one_time_reads_the_second_next(conn, monkeypatch):
    """Some exports give times to the minute, so any number of messages can have the same one."""
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_MESSAGES", 4)
    pid, fid = _long_wait(conn, 4)
    conn.execute("UPDATE messages SET sent_at = (SELECT sent_at FROM messages WHERE body = 'day 2') WHERE body = 'so 2'")
    check = {"person_id": pid, "check": True}
    model = _model(later=[("F1", "done", "so 2")])
    assert llm_jobs.job_open_loops(_ctx(conn, llm=model), check)["still_reading"] == 1
    assert _furthest(conn) == {fid: "day 2"} and _later(conn) == []
    assert llm_jobs.job_open_loops(_ctx(conn, llm=model), check) == {"checked": 1, "possibly_settled": 1}
    assert _later(conn) == ["so 2"]


def test_a_group_that_fails_leaves_the_others_their_share(conn, monkeypatch):
    from tealeaves import follow_ups, llm
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_MESSAGES", 4)
    pid, fid = _long_wait(conn, 8)
    follow_ups.write(conn, _mid(conn, "day 5"), "Ask about the wine", "me", "question")
    model = _model()

    def answer(user):
        if "Ask about" in model.calls[-1]["messages"][0]["content"]:
            raise llm.LLMError("not JSON")
        return {"found": []}
    model.answers["open_loops"] = answer
    res = llm_jobs.job_open_loops(_ctx(conn, llm=model), {"person_id": pid, "check": True})
    assert res == {"not_checked": 1, "check_error": "not JSON", "still_reading": 1} and len(_checks(model)) == 2
    assert _furthest(conn) == {fid: "day 2"}   # nothing for the other one


def test_a_run_that_gets_no_further_doesnt_ask_for_another(conn, monkeypatch):
    """Calls and joins aren't read, so they don't count. And where a run is stuck all the same, it ends there."""
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_MESSAGES", 2)
    pid, fid = _long_wait(conn, 4)
    conn.execute("UPDATE messages SET media_type = 'service', body = NULL WHERE body IN ('so 0', 'day 1')")
    check = {"person_id": pid, "check": True}
    assert llm_jobs.job_open_loops(_ctx(conn, llm=_model()), check)["still_reading"] == 1
    assert _furthest(conn) == {fid: "day 2"}
    assert conn.execute("DELETE FROM jobs RETURNING scope").fetchall() == [(check,)]
    monkeypatch.setattr(llm_jobs, "_sessions_with", lambda *a: [])
    llm_jobs.job_open_loops(_ctx(conn, llm=_model()), check)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    # while one waits for your OK, a full run doesn't ask for the same messages again
    monkeypatch.undo()
    conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES ('gpu', 'open_loops', "
                 "jsonb_build_object('person_id', %s::bigint, 'check', true), 'k', 'awaiting_approval')", (pid,))
    model = _model([("day 3", "Bring the wine", {})])
    assert _run(conn, pid, model)["loops"] == 1 and not _checks(model)


def test_what_a_check_read_is_kept_when_the_search_after_it_fails(conn, ana):
    from tealeaves import llm
    _chat_id, pid, _ = ana
    _saved(conn, pid)
    _chat(conn, 78, "Ben", [(1, ["hi", "hello"])])
    conn.commit()
    model = _model()

    def answer(user):
        if _checks(model)[-1:] != model.calls[-1:]:
            raise llm.LLMError("not JSON")
        return {"found": []}
    model.answers["open_loops"] = answer
    with pytest.raises(llm.LLMError):
        _run(conn, pid, model)
    conn.rollback()
    assert list(_furthest(conn).values()) == ["great"]


def test_a_check_you_decline_leaves_the_search_for_new_ones_to_go_on(conn, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "anonymiser.presidio", False)  # also for what is read when it is sent
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import outbound
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (2, [BOOKED, "nice"])])
    _saved(conn, pid)
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from conftest import goes_outside
    goes_outside(conn, "open_loops")
    c = _cfg(analysis__routes={"open_loops": "outside"}, analysis__outside={"enabled": True, "require_preview": "always"},
             anonymiser__presidio=False)
    job = conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key) VALUES ('gpu', 'open_loops', '{}', 'k') RETURNING id").fetchone()[0]
    conn.commit()
    model = _model([(TABLE, "Bring the wine", {})])

    def run():
        return llm_jobs.job_open_loops(llm_jobs.Ctx(conn, c, model, job_id=job), {"person_id": pid})

    def answer(action):
        [(rid,)] = conn.execute("SELECT id FROM outbound_pending WHERE status = 'pending'").fetchall()
        conn.execute("UPDATE jobs SET status = 'awaiting_approval' WHERE id = %s", (job,))
        conn.commit()
        page = _flat(_client().post(f"/requests/waiting/{rid}", data={"action": action}).text)
        return page, conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0]

    model.calls.clear()
    with pytest.raises(outbound.HeldForApproval):
        run()
    [(held,)] = conn.execute("SELECT payload->'holds' FROM outbound_pending").fetchall()
    assert held["follow-ups"] == 1 and held["messages"] >= 2
    assert "1 follow-up" in outbound.counts(None, held)   # what Requests says it holds (#451)
    page, status = answer("reject")
    assert "The rest of the job goes on without it." in page and status == "pending"   # not over
    with pytest.raises(outbound.HeldForApproval):   # the declined one isn't asked for again: this is the search
        run()
    assert answer("approve")[1] == "pending"
    res = run()
    conn.commit()
    assert (res["not_checked"], res["check_error"], res["loops"]) == (1, "you declined the request", 1)
    # one request went out; the check for names in it runs on your own model
    assert [x["route"] for x in model.calls if x["job_type"] != "anonymiser_sweep"] == ["outside"] and not _checks(model)
    assert _furthest(conn) == {}
    # nor when messages that came in since make it another request
    _chat(conn, 77, "Ana", [(1, ["one more", "yes"])], after=4, keep=job)
    with pytest.raises(outbound.HeldForApproval):   # the search, with the new messages
        run()
    assert answer("approve")[1] == "pending"
    res = run()
    conn.commit()
    assert (res["not_checked"], res["loops"]) == (1, 1) and not _checks(model)
    # one that doesn't fit this month's budget leaves the search to go on as well
    send = outbound.send_to_outside

    def too_big(*a, **k):
        if k.get("optional"):
            raise outbound.OverBudget(60_000, 0, 30_000)
        return send(*a, **k)
    monkeypatch.setattr(outbound, "send_to_outside", too_big)
    assert "budget" in run()["check_error"]
    with pytest.raises(outbound.OverBudget):   # a job that only checks waits for the budget: nothing would start it again
        llm_jobs.job_open_loops(llm_jobs.Ctx(conn, c, model, job_id=job), {"person_id": pid, "check": True})
    monkeypatch.setattr(outbound, "send_to_outside", send)
    # the search declined ends the job, and so does any refusal that isn't yours
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    with pytest.raises(outbound.Declined):
        run()
    conn.execute("DELETE FROM outbound_pending")
    refuse = lambda *a, **k: (_ for _ in ()).throw(PermissionError("job involves an excluded person"))  # noqa: E731
    monkeypatch.setattr(outbound, "send_to_outside", refuse)
    with pytest.raises(PermissionError, match="excluded person"):
        run()


def test_a_numbered_line_keeps_its_own_header_through_the_anonymiser():
    from tealeaves.privacy.anonymiser import structure_kept
    raw = "#1 [Day 3 Sun 18:00] Me: see you\n#2 [Day 3 Sun 18:01] Ana: ok"
    assert structure_kept(raw, raw.replace("Ana:", "Person_001:"))
    assert not structure_kept(raw, raw.replace("[Day 3 Sun 18:01]", "[Day 4 Sun 18:01]"))
    assert not structure_kept(raw, raw.replace("Ana:", "Me:"))


def test_the_dashboards_count_what_you_decided(conn, ana):
    from tealeaves import follow_ups
    _chat_id, pid, finding = ana
    seen = lambda: [r[0] for r in conn.execute("SELECT status FROM grafana.open_loops WHERE person_id = %s", (pid,))]  # noqa: E731
    assert seen() == ["open"]
    for state, shown in (("kept", ["open"]), ("done", ["done"]), ("elsewhere", ["done"]), ("dismissed", [])):
        follow_ups.save(conn, finding, state, _today(conn))
        assert seen() == shown, state
    follow_ups.save(conn, finding, "kept", _today(conn))
    conn.execute("UPDATE chats SET excluded = true")
    assert seen() == []


@pytest.mark.parametrize("state, open_, any_", [("kept", ["open"], ["open"]), ("snoozed", ["open"], ["open"]),
                                                ("done", [], ["done"]), ("elsewhere", [], ["done"]), ("dismissed", [], [])])
def test_an_ai_client_is_told_what_you_decided(conn, ana, tmp_path, monkeypatch, state, open_, any_):
    from cryptography.fernet import Fernet
    from tealeaves import follow_ups
    from tealeaves.mcp_server import server
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    _chat_id, _pid, found = ana
    assert [x["status"] for x in server.open_loops()["loops"]] == ["open"]
    follow_ups.save(conn, found, state, _today(conn), _today(conn) + timedelta(days=3) if state == "snoozed" else None)
    conn.commit()
    listed = server.open_loops()
    assert [x["status"] for x in listed["loops"]] == open_ and listed["total"] == len(open_)
    assert [x["status"] for x in server.open_loops(status="any")["loops"]] == any_
    token = server.list_people()["people"][0]["person"]
    assert len(server.person_profile(token)["open_loops"]) == len(open_)


def test_a_person_page_says_which_are_yours_and_which_are_suggestions(conn, ana):
    from tealeaves import follow_ups
    _chat_id, pid, found = ana
    c = _client()

    def section():
        return _flat(c.get(f"/people/{pid}").text.split('id="follow-ups">')[1].split("</section>")[0])

    assert "Suggestions, newest conversation first. A model found them" in section() and "yours" not in section()
    follow_ups.write(conn, _mid(conn, "great"), "Ask for the menu", "me", "question")
    conn.commit()
    both = section()
    assert "Marked Kept or Written by you: yours, and a later run never changes them. The others are suggestions" in both
    assert "Written by you" in both.split("Ask for the menu")[1]
    follow_ups.save(conn, found, "kept", _today(conn))
    conn.commit()
    yours = section()
    assert "You kept or wrote these. A later run never changes them." in yours and "A model found them" not in yours
    assert "Model, not checked" in both and "Model, not checked" not in yours.split("How this was made")[0]


def test_every_day_of_a_follow_up_is_in_your_time_zone(conn, ana, monkeypatch):
    """Messages sent late in the evening in UTC are of the next day in Singapore, on every page that lists them."""
    from tealeaves import follow_ups
    _chat_id, pid, found = ana
    fid = follow_ups.save(conn, found, "kept", _today(conn))["id"]
    follow_ups.set_due(conn, fid, None)
    follow_ups.possibly(conn, fid, _mid(conn, "great"), "done", "m", "v", None)
    conn.execute("UPDATE messages SET sent_at = date_trunc('day', sent_at, 'UTC') + interval '23 hours'")
    conn.commit()
    utc, here = (conn.execute("SELECT to_char(max(sent_at) AT TIME ZONE %s, 'FMDD Mon YYYY') FROM messages",
                              (zone,)).fetchone()[0] for zone in ("UTC", "Asia/Singapore"))
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Singapore")
    for url in (f"/people/{pid}", "/you", "/you/follow-ups?show=kept"):
        [one] = re.findall(r"<li[^>]*>Book a table for Friday.*?</li>", _client().get(url).text, re.S)
        assert _flat(one).count(here) >= 2 and utc not in _flat(one), url   # the message it is from, and the later one


def test_a_deleted_chat_takes_its_follow_ups_and_another_chat_only_its_link(conn, ana):
    from tealeaves import chats, follow_ups
    chat, _pid, finding = ana
    other, _ben = _chat(conn, 78, "Ben", [(1, [BOOKED, "ok"])])
    today = _today(conn)
    fid = follow_ups.save(conn, finding, "kept", today)["id"]
    assert follow_ups.possibly(conn, fid, _mid(conn, BOOKED), "done", "m", "v", None)
    assert follow_ups.listed(conn, "kept", today)[0]["later"]["says"] == "Possibly done"
    chats.delete(conn, other)
    [o] = follow_ups.listed(conn, "kept", today)
    assert o["later"] is None and o["sid"]
    chats.delete(conn, chat)
    assert conn.execute("SELECT (SELECT count(*) FROM follow_ups), (SELECT count(*) FROM follow_up_messages)").fetchone() == (0, 0)


def test_forget_deletes_them_merge_moves_them_and_keeping_out_hides_them(conn, ana):
    from tealeaves import follow_ups, people_merge
    from tealeaves.privacy import forget
    _chat_id, pid, finding = ana
    today = _today(conn)
    follow_ups.save(conn, finding, "kept", today)
    keep = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana B', true) RETURNING id").fetchone()[0]
    people_merge.merge(conn, keep, pid)
    assert [o["pid"] for o in follow_ups.listed(conn, "kept", today)] == [keep]
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (keep,))
    assert follow_ups.counts(conn, today)["kept"] == 0
    conn.execute("UPDATE persons SET excluded = false WHERE id = %s", (keep,))
    assert follow_ups.counts(conn, today)["kept"] == 1
    forget.forget(conn, keep)
    assert conn.execute("SELECT count(*) FROM follow_ups").fetchone()[0] == 0


def test_a_snooze_comes_back_on_its_day(conn, ana):
    from tealeaves import follow_ups
    today = _today(conn)
    fid = follow_ups.save(conn, ana[2], "snoozed", today, today + timedelta(days=3))["id"]
    assert follow_ups.counts(conn, today) == {"kept": 0, "snoozed": 1, "closed": 0}
    assert follow_ups.counts(conn, today + timedelta(days=3)) == {"kept": 1, "snoozed": 0, "closed": 0}
    assert follow_ups.listed(conn, "kept", today + timedelta(days=3))[0]["state"] == "kept"
    for until in (None, today):
        with pytest.raises(ValueError):
            follow_ups.change(conn, fid, "snoozed", today, until)
    with pytest.raises(ValueError):
        follow_ups.change(conn, fid, "maybe", today)
    with pytest.raises(LookupError):
        follow_ups.change(conn, fid + 1, "kept", today)
    with pytest.raises(LookupError):
        follow_ups.save(conn, 10**9, "kept", today)
    with pytest.raises(ValueError):
        follow_ups.undo(conn, fid, "snoozed", None, None)


@pytest.mark.parametrize("one,other", [
    ("Call Tom in the morning", "Call Tom in the evening"), ("Pay the rent this month", "Pay the rent next month"),
    ("Book the car for tomorrow", "Book the car for Friday"), ("Bring the ladder", "Return the ladder")])
def test_another_time_or_the_way_back_is_another_follow_up(one, other):
    from tealeaves import follow_ups as fu
    assert fu._alike(one, other) == 0
    assert fu._alike("Book a table for Friday", "Reserve the table on Friday night") > 0 < fu._alike(one, one + " soon")


def test_a_conversation_that_is_kept_out_offers_no_follow_up(conn, ana):
    sid = conn.execute("SELECT max(id) FROM sessions").fetchone()[0]
    assert "/follow-ups/new?message=" in _client().get(f"/conversations/{sid}").text
    conn.execute("UPDATE chats SET excluded = true")
    conn.commit()
    page = _client().get(f"/conversations/{sid}")
    assert page.status_code == 200 and "/follow-ups/new?message=" not in page.text


def test_small_words_and_other_scripts():
    from tealeaves import follow_ups as fu
    assert fu._alike("I will do it for you", "to be or not") == 0
    assert fu._alike("订一个蛋糕", "订蛋糕") == 1 and fu._alike("订桌子", "订蛋糕") == fu._alike("买酒、订桌", "买酒") == 0
    assert 0 < fu._alike("Ring Mira back", "Call Mira", {"mira", "back"}) < fu._alike("Call", "Call today")
    assert fu.day("2026-02-30") is None and fu.day(3) is None and fu._ids("x") == [] and fu._ids([1, True, "2"]) == [1]


# ---------------------------------------------------------------- pages

def _undo(page):
    """What the Undo button on this page sends."""
    return dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.split('action="/follow-ups/undo"')[1].split("</form>")[0]))


def test_the_buttons_save_say_what_happened_and_undo(conn, ana):
    _chat_id, pid, finding = ana
    c = _client()
    page = c.get("/you").text
    assert f'name="finding" value="{finding}"' in page and "Snooze" in page
    page = c.post("/follow-ups/decide", data={"finding": finding, "state": "kept", "back": "/you"}).text
    flat = _flat(page)
    assert "Kept: “Book a table for Friday”. Undo" in flat
    assert flat.index("Kept by you") < flat.index("Your style") if "Your style" in flat else "Kept by you" in flat
    assert "Perhaps due 25 Dec 2026, the model's guess" in flat
    assert "Undone." in _flat(c.post("/follow-ups/undo", data=_undo(page)).text) and _suggested(conn) == ["Book a table for Friday"]
    # from their own page, and back to it
    r = c.post("/follow-ups/decide", data={"finding": finding, "state": "done", "back": f"/people/{pid}"})
    assert r.url.path == f"/people/{pid}" and "Done: “Book a table for Friday”." in _flat(r.text)
    closed = c.get("/you/follow-ups?show=closed").text
    assert "Keep again" in closed and "Closed (1)" in _flat(closed)
    fid = conn.execute("SELECT id FROM follow_ups").fetchone()[0]
    r = c.post("/follow-ups/decide", data={"saved": fid, "state": "kept", "back": "/you/follow-ups?show=closed"})
    assert r.url.params["show"] == "closed" and "Kept: “" in _flat(r.text)
    c.post("/follow-ups/undo", data=_undo(r.text))
    assert conn.execute("SELECT state FROM follow_ups").fetchone()[0] == "done"


def test_an_old_undo_takes_nothing_back_that_was_changed_since(conn, ana):
    from tealeaves import follow_ups
    c, finding = _client(), ana[2]
    old = _undo(c.post("/follow-ups/decide", data={"finding": finding, "state": "kept", "back": "/you"}).text)
    fid = conn.execute("SELECT id FROM follow_ups").fetchone()[0]
    refused = "That follow-up has changed since then, so nothing was undone."
    c.post("/follow-ups/due", data={"saved": fid, "due": "2027-01-05"})
    assert refused in _flat(c.post("/follow-ups/undo", data=old).text)
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["due"] == date(2027, 1, 5)   # still there, with its date
    done = _undo(c.post("/follow-ups/decide", data={"saved": fid, "state": "done", "back": "/you"}).text)
    assert done["was"] == "kept" and refused in _flat(c.post("/follow-ups/undo", data=old).text)
    c.post("/follow-ups/decide", data={"saved": fid, "state": "dismissed", "back": "/you"})
    for undo in (done, done | {"at": ""}, done | {"at": "yesterday"}, done | {"id": fid + 1}):
        assert refused in _flat(c.post("/follow-ups/undo", data=undo).text)
    assert conn.execute("SELECT state FROM follow_ups").fetchall() == [("dismissed",)]


def test_overview_and_the_persons_page_count_the_same(conn):
    from tealeaves import follow_ups
    from tealeaves.api import figures, overview
    _chat_id, pid = _chat(conn, 77, "Ana", [(1, [TABLE, "great", "I'll bring wine", "I'll send the menu"])])
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {}), ("I'll bring wine", "Bring the wine", {}),
                            ("I'll send the menu", "Send the menu", {"owner": "them"})]))
    today = _today(conn)

    def shown():
        [person] = overview._changes(conn, NOW - timedelta(days=5))
        groups = figures.open_with(conn, pid, "Ana", today)
        return next(ln["text"] for ln in person["lines"] if "follow-ups" in ln["text"]), [g["total"] for g in groups]
    both = ("Possible follow-ups. Your next step: 2. What you're waiting on: 1.", [2, 1])
    assert shown() == both
    follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE payload->>'text' = 'Book a table for Friday'").fetchone()[0],
                    "kept", today)
    assert shown() == both   # yours now, and open all the same
    follow_ups.save(conn, conn.execute("SELECT id FROM findings WHERE payload->>'text' = 'Send the menu'").fetchone()[0],
                    "done", today)
    assert shown() == ("Possible follow-ups. Your next step: 2.", [2, 0])


def test_a_date_a_snooze_and_a_message_that_may_have_settled_it(conn, ana):
    from tealeaves import follow_ups
    c, today = _client(), _today(conn)
    _chat(conn, 78, "Ben", [(1, [BOOKED, "ok"])])
    fid = follow_ups.save(conn, ana[2], "kept", today)["id"]
    follow_ups.possibly(conn, fid, _mid(conn, BOOKED), "moved", "m", "v", None)
    conn.commit()
    page = c.get("/you/follow-ups?show=kept").text
    assert f"Possibly moved to another time. You wrote on {NOW - timedelta(days=1):%-d %b %Y}: “{BOOKED}” Read the conversation" \
        in _flat(page)
    assert f'name="message" value="{_mid(conn, BOOKED)}"' in page
    assert f'?message={_mid(conn, BOOKED)}#m{_mid(conn, BOOKED)}"' in page
    assert "is still open" in _flat(c.post("/follow-ups/still-open", data={"saved": fid, "message": _mid(conn, BOOKED), "back": "/you"}).text)
    until = today + timedelta(days=9)
    assert f"is due on {until:%-d %b %Y}." in _flat(c.post("/follow-ups/due", data={"saved": fid, "due": until}).text)
    assert "has no date now" in _flat(c.post("/follow-ups/due", data={"saved": fid, "due": ""}).text)
    r = c.post("/follow-ups/decide", data={"saved": fid, "state": "snoozed", "until": until, "back": "/you"})
    assert f"is snoozed until {until:%-d %b %Y}. Undo" in _flat(r.text)
    assert f"until {until:%-d %b %Y}" in _flat(c.get("/you/follow-ups?show=snoozed").text)
    r = c.post("/follow-ups/decide", data={"saved": fid, "state": "snoozed", "until": today, "back": "/you"})
    assert "needs a day after today" in _flat(r.text)
    assert "nothing was saved" in _flat(c.post("/follow-ups/decide", data={"finding": 999, "state": "kept"}).text)
    assert c.post("/follow-ups/decide", data={"saved": fid, "state": "maybe"}).status_code == 400
    assert c.post("/follow-ups/undo", data={"id": fid, "was": "maybe"}).status_code == 400
    r = c.post("/follow-ups/decide", data={"saved": fid, "state": "done", "back": "https://example.com/"})
    assert r.url.path == "/you/follow-ups"  # never to another site
    assert "id=\"did\"" not in c.get("/you?did=saved&id=99999").text and "id=\"did\"" not in c.get("/you?did=odd").text


def test_writing_one_from_a_message_the_model_missed(conn, ana):
    _chat_id, pid, _finding = ana
    c, mid = _client(), _mid(conn, "great")
    sid = conn.execute("SELECT id FROM sessions").fetchone()[0]
    talk = c.get(f"/conversations/{sid}").text
    assert f'<li id="m{mid}"' in talk and f'href="/follow-ups/new?message={mid}"' in talk
    form = c.get(f"/follow-ups/new?message={mid}").text
    assert "Ana wrote on" in _flat(form) and "“great”" in _flat(form)
    page = _flat(c.post("/follow-ups/new", data={"message": mid, "text": "Ask for the menu", "owner": "them",
                                                 "kind": "question", "due": "2027-01-05"}).text)
    assert "Kept: “Ask for the menu”." in page and "Undo" not in page.split("Kept by you")[0]
    assert "Due 5 Jan 2027" in page and "guess" not in page and "Next step: Ana." in page
    assert conn.execute("SELECT found_by, model FROM follow_ups").fetchone() == ("you", None)
    r = c.post("/follow-ups/new", data={"message": mid, "text": "  ", "owner": "me", "kind": "plan"})
    assert r.status_code == 400 and "Say what the follow-up is" in r.text and "<option value=\"plan\" selected>" in r.text
    assert c.post("/follow-ups/new", data={"message": mid, "text": "x", "owner": "all"}).status_code == 400
    assert c.get("/follow-ups/new?message=99999").status_code == 404
    assert c.post("/follow-ups/new", data={"message": 99999, "text": "x"}).status_code == 404
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (pid,))
    conn.commit()
    assert c.get(f"/follow-ups/new?message={mid}").status_code == 404  # kept out: nothing is written from their chat


def test_a_link_to_a_message_opens_the_page_it_is_on(conn):
    from tealeaves import ask
    _chat_id, _pid = _chat(conn, 77, "Ana", [(2, [f"line {n}" for n in range(30)])])
    sid = conn.execute("SELECT id FROM sessions").fetchone()[0]
    conv = ask.conversation(conn, sid, 1, per_page=10, message=_mid(conn, "line 25"))
    assert conv["page"] == 3 and _mid(conn, "line 25") in [x["id"] for x in conv["lines"]]
    assert ask.conversation(conn, sid, 1, per_page=10, message=10**9)["page"] == 1


# ---------------------------------------------------------------- messages that come in late (#484)

def _read_for(llm):
    """What the checks were sent to read, in order, without the days."""
    return [line.split(": ", 1)[1] for c in _checks(llm) for m in c["messages"] if m["role"] == "user"
            for line in m["content"].splitlines() if line.startswith("#")]


def _kept(conn):
    """Ana's chat, with a follow-up from nine days ago that was checked up to yesterday: (chat, person, follow-up)."""
    chat, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (1, ["morning", "hello"])])
    fid = _saved(conn, pid)
    assert _run(conn, pid, _model())["checked"] == 1 and _furthest(conn) == {fid: "hello"}
    return chat, pid, fid


def _never_again(conn, pid, fid, text):
    """Still open takes the message off, and no later run reads it again."""
    from tealeaves import follow_ups
    assert _later(conn) == [text]
    mid = conn.execute("SELECT message_id FROM follow_up_messages WHERE role = 'later'").fetchone()[0]
    follow_ups.still_open(conn, fid, mid)
    model = _model(later=[("F1", "done", text)])
    assert "checked" not in _run(conn, pid, model) and not _checks(model) and _later(conn) == []


def test_a_message_imported_later_but_sent_earlier_is_read_once(conn):
    """An older export of the same chat, with a message from between the follow-up and what was read already."""
    _chat_id, pid, fid = _kept(conn)
    _chat(conn, 77, "Ana", [(12, ["long before", "indeed"]), (4, [BOOKED, "nice"])], after=4)
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["possibly_settled"] == 1
    assert _read_for(model) == [BOOKED, "nice"]   # not what was read, nor what was said before the follow-up
    _never_again(conn, pid, fid, BOOKED)


def test_a_late_message_in_a_conversation_that_was_read_brings_only_what_is_before_it(conn, monkeypatch):
    from tealeaves.analysis import llm_jobs
    from tealeaves.analysis.sessions import build_sessions
    monkeypatch.setattr(llm_jobs, "CHECK_BEFORE", 2)
    chat, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (3, [f"line {n}" for n in range(12)])])
    fid = _saved(conn, pid)
    _run(conn, pid, _model())
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                    SELECT chat_id, 'late', true, sent_at + interval '10 seconds', %s FROM messages WHERE body = 'line 5'""", (BOOKED,))
    build_sessions(conn, chat, 3)
    model = _model(later=[("F1", "done", BOOKED), ("F1", "done", "line 5")])
    assert _run(conn, pid, model)["possibly_settled"] == 1
    assert _read_for(model) == ["line 4", "line 5", BOOKED]
    _never_again(conn, pid, fid, BOOKED)   # and "line 5" was read before, so naming it now changes nothing


def test_a_second_chat_with_the_same_person_added_later_is_read(conn):
    _chat_id, pid, fid = _kept(conn)
    other, _ = _chat(conn, 88, "Ana's work", [(12, ["long before", "indeed"]), (4, [BOOKED, "nice"])])
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (pid, other))
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["possibly_settled"] == 1 and _read_for(model) == [BOOKED, "nice"]
    _never_again(conn, pid, fid, BOOKED)


def test_a_chat_that_is_allowed_again_is_read_for_what_was_missed_only(conn):
    from tealeaves import chats
    _chat_id, pid, fid = _kept(conn)
    other, _ = _chat(conn, 88, "Ana's work", [(6, ["seen before", "yes"])])
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (pid, other))
    _run(conn, pid, _model())
    _chat(conn, 88, "Ana's work", [(4, [BOOKED, "nice"])], after=2)
    assert chats.keep_out(conn, other)
    _chat(conn, 77, "Ana", [(0.5, ["evening", "bye"])], after=4)
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["checked"] == 1 and _read_for(model) == ["evening", "bye"]
    assert chats.let_in(conn, other)
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["possibly_settled"] == 1 and _read_for(model) == [BOOKED, "nice"]
    _never_again(conn, pid, fid, BOOKED)


def test_a_message_with_the_same_time_as_one_that_was_read_is_read(conn):
    """The comment on #484: also one with the very time of the message the follow-up comes from."""
    from tealeaves.analysis.sessions import build_sessions
    chat, pid, fid = _kept(conn)
    for n, (body, same) in enumerate(((BOOKED, "hello"), ("Friday then", TABLE))):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                        SELECT chat_id, %s, true, sent_at, %s FROM messages WHERE body = %s""", (f"same{n}", body, same))
    build_sessions(conn, chat, 3)
    model = _model(later=[("F1", "done", BOOKED), ("F1", "done", TABLE)])
    assert _run(conn, pid, model)["possibly_settled"] == 1
    assert {BOOKED, "Friday then"} <= set(_read_for(model))
    _never_again(conn, pid, fid, BOOKED)


def test_an_edited_message_is_read_with_its_new_text_unless_it_was_read_before(conn):
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    chat, pid, fid = _kept(conn)

    def edit(number, body):
        sent = conn.execute("SELECT sent_at FROM messages WHERE platform_message_id = %s", (number,)).fetchone()[0]
        _iid, stats = _import(conn, "api", [ParsedChat(
            platform_chat_id="77", kind="direct", title="Ana", member_count=2, member_count_source="api",
            counterpart_platform_id="user77", counterpart_name="Ana", messages=[ParsedMessage(
                platform_message_id=number, sent_at=sent, edited_at=NOW, sender_platform_id="user1", sender_name="Me", body=body)])])
        assert stats.messages_updated == 1
        build_sessions(conn, chat, 3)

    edit("3", "morning, all")   # it was read as "morning"
    model = _model()
    assert "checked" not in _run(conn, pid, model) and not _checks(model)
    _chat(conn, 77, "Ana", [(4, ["Boked", "nice"])], after=4)
    edit("5", BOOKED)
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["possibly_settled"] == 1 and _read_for(model) == [BOOKED, "nice"]
    _never_again(conn, pid, fid, BOOKED)


def _copy_later(conn, keep, body="It's booked for seven"):
    """The chat with Ana again under another entry, with one message more, merged into the first: the copy's chat."""
    from tealeaves import people_merge
    copy, gone = _chat(conn, 78, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice", body])])
    people_merge.merge_all(conn, (keep, gone), keep)
    return copy


def test_a_merge_brings_the_other_ones_messages_and_still_open_holds_for_a_copy(conn, key):
    """The copy of a message is read once more, as it is another message here, but it can't come back."""
    _chat_id, keep = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"])])
    fid = _saved(conn, keep)
    assert _run(conn, keep, _model(later=[("F1", "done", BOOKED)]))["possibly_settled"] == 1
    _never_again(conn, keep, fid, BOOKED)
    _copy_later(conn, keep)
    model = _model(later=[("F1", "done", BOOKED), ("F1", "done", "It's booked for seven")])
    assert _run(conn, keep, model)["possibly_settled"] == 1
    assert "It's booked for seven" in _read_for(model)
    _never_again(conn, keep, fid, "It's booked for seven")


def test_still_open_holds_for_a_copy_imported_after_the_merge(conn, key):
    from tealeaves import follow_ups, people_merge
    _chat_id, keep = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"])])
    _copy, gone = _chat(conn, 78, "Ana", [(9, [TABLE, "great"])])
    fid = _saved(conn, keep)
    people_merge.merge_all(conn, (keep, gone), keep)
    _run(conn, keep, _model(later=[("F1", "done", BOOKED)]))
    _never_again(conn, keep, fid, BOOKED)
    _chat(conn, 78, "Ana", [(4, [BOOKED, "nice"])], after=2)
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, keep, model)["possibly_settled"] == 0 and BOOKED in _read_for(model) and _later(conn) == []
    # the same words said at another time are another message, and so are other words at that time
    _chat(conn, 77, "Ana", [(2, [BOOKED, "good"])], after=4)
    assert _run(conn, keep, _model(later=[("F1", "done", BOOKED)]))["possibly_settled"] == 1
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["later"]["text"] == BOOKED


def test_still_open_takes_off_both_copies(conn):
    from tealeaves import follow_ups
    _chat_id, keep = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"])])
    fid = _saved(conn, keep)
    _copy_later(conn, keep)
    copies = [r[0] for r in conn.execute("SELECT id FROM messages WHERE body = %s", (BOOKED,))]
    assert all(follow_ups.possibly(conn, fid, mid, "done", "m", "v", None) for mid in copies)
    follow_ups.still_open(conn, fid, copies[0])
    assert _later(conn) == []


def test_a_copy_of_the_message_it_comes_from_cant_settle_it(conn):
    """Saved after the merge, a follow-up has only the one message as its source; the same one in the other chat isn't
    linked. Also for a photo, which has no text."""
    from tealeaves import follow_ups
    _chat_id, keep = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"])])
    _copy_later(conn, keep)
    for body in (TABLE, None):
        conn.execute("UPDATE messages SET body = %s WHERE body = %s", (body, TABLE))
        source, copy = (r[0] for r in conn.execute("SELECT id FROM messages WHERE body IS NOT DISTINCT FROM %s ORDER BY id", (body,)))
        fid = follow_ups.write(conn, source, "Book a table for Friday", "me", "promise")
        assert not follow_ups.possibly(conn, fid, copy, "done", "m", "v", None)
        assert follow_ups.possibly(conn, fid, _mid(conn, "It's booked for seven"), "done", "m", "v", None)
        assert follow_ups.link_copies(conn, keep) == 1   # as a next merge does


def test_still_open_holds_when_the_chat_is_deleted_and_imported_again(conn, key):
    from tealeaves import chats
    from tealeaves.privacy import forget
    _chat_id, pid, fid = _kept(conn)

    def work():
        other, _ = _chat(conn, 88, "Ana's work", [(4, [BOOKED, "nice"])])
        conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (pid, other))
        return other
    other = work()
    _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    _never_again(conn, pid, fid, BOOKED)
    was = _mid(conn, BOOKED)
    chats.delete(conn, other, keep_out=False)
    assert conn.execute("SELECT count(*) FROM follow_up_rejections").fetchone()[0] == 1
    work()
    assert _mid(conn, BOOKED) != was
    model = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, model)["possibly_settled"] == 0 and BOOKED in _read_for(model) and _later(conn) == []
    # it goes with the follow-up, as Forget deletes that
    forget.forget(conn, pid)
    for table in ("follow_ups", "follow_up_rejections", "follow_up_read_to", "follow_up_reads"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table


def _rejected_and_copied(conn):
    """"Still open" about a message that is also in another chat, not linked there: (follow-up, the copy)."""
    from tealeaves import follow_ups
    _chat_id, keep = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"])])
    fid = _saved(conn, keep)
    first = _mid(conn, BOOKED)
    _copy_later(conn, keep)
    assert follow_ups.possibly(conn, fid, first, "done", "m", "v", None)
    follow_ups.still_open(conn, fid, first)
    assert _later(conn) == [] and not follow_ups.possibly(conn, fid, first, "done", "m", "v", None)   # it counts as read
    return fid, conn.execute("SELECT max(id) FROM messages WHERE body = %s", (BOOKED,)).fetchone()[0]


def test_a_rejection_is_hashed_with_the_key_and_for_its_follow_up(conn, key):
    import hashlib
    from tealeaves import follow_ups
    fid, copy = _rejected_and_copied(conn)
    other = follow_ups.write(conn, _mid(conn, "great"), "Thank them", "me", "promise")
    assert follow_ups.possibly(conn, other, copy, "done", "m", "v", None)   # said of the one, not of the other
    follow_ups.still_open(conn, other, copy)
    hashes = {r[0] for r in conn.execute("SELECT text_hash FROM follow_up_rejections")}
    assert len(hashes) == 2 and hashlib.sha256(BOOKED.encode()).hexdigest() not in hashes
    assert not follow_ups.possibly(conn, fid, copy, "done", "m", "v", None)
    # the same second and side with other words, also when only the case differs, is another message
    conn.execute("UPDATE messages SET body = upper(body) WHERE id = %s", (copy,))
    assert follow_ups.possibly(conn, fid, copy, "done", "m", "v", None)


def test_rejections_stop_holding_when_the_key_is_replaced(conn, key):
    from tealeaves import follow_ups
    fid, copy = _rejected_and_copied(conn)
    key()
    assert follow_ups.possibly(conn, fid, copy, "done", "m", "v", None)


@pytest.mark.parametrize("content", [None, "not a key"])
def test_still_open_works_without_the_key(conn, tmp_path, monkeypatch, caplog, content):
    """The link goes and the message counts as read; only what holds for a copy of it is left out, and the log says so."""
    from tealeaves import follow_ups
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    if content:
        (tmp_path / "pseudonym.key").write_text(content)
    fid, copy = _rejected_and_copied(conn)
    assert "pseudonym.key can't be read, so a copy of the message" in caplog.text and BOOKED not in caplog.text
    assert conn.execute("SELECT count(*) FROM follow_up_rejections").fetchone()[0] == 0
    assert follow_ups.possibly(conn, fid, copy, "done", "m", "v", None)


def test_a_rejection_that_cant_be_compared_stops_no_run(conn, key, tmp_path, caplog):
    from tealeaves import follow_ups
    fid, copy = _rejected_and_copied(conn)
    (tmp_path / "pseudonym.key").unlink()
    assert follow_ups.possibly(conn, fid, copy, "done", "m", "v", None) and "can't be told from another" in caplog.text


def test_a_slower_run_never_moves_the_mark_back(conn):
    """It worked out how far the chat was read before another run went further, and writes that after it."""
    import threading
    import time
    from tealeaves import db, follow_ups
    _chat_id, _pid, fid = _kept(conn)
    _chat(conn, 77, "Ana", [(0.5, ["one", "two", "three"])], after=4)
    follow_ups.was_read(conn, [fid], [_mid(conn, "two")])   # past a gap: "one" isn't read
    conn.commit()
    mark = lambda: conn.execute("SELECT read_id FROM follow_up_read_to").fetchone()[0]  # noqa: E731
    before = mark()
    follow_ups.was_read(conn, [fid], [_mid(conn, "one"), _mid(conn, "three")])
    further = mark()
    assert before < _mid(conn, "one") < further == _mid(conn, "three")
    with db.connect() as other:
        slower = threading.Thread(target=lambda: (follow_ups.was_read(other, [fid], []), other.commit()))
        slower.start()
        with db.connect() as looks:
            looks.autocommit = True
            for _ in range(200):   # until it waits for the mark this one has written and not committed
                if looks.execute("SELECT count(*) FROM pg_locks WHERE NOT granted AND pid = %s",
                                 (other.info.backend_pid,)).fetchone()[0]:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the slower run never waited")
        conn.commit()
        slower.join(30)
    assert not slower.is_alive() and mark() == further and follow_ups.first_unread(conn, [fid]) == {}


def test_a_chat_kept_out_while_a_run_plans_its_reading_is_skipped(conn, monkeypatch):
    from tealeaves import chats, follow_ups
    chat, pid, _fid = _kept(conn)
    _chat(conn, 77, "Ana", [(0.5, ["evening", "bye"])], after=4)
    first = follow_ups.first_unread
    calls = []

    def then_kept_out(*args):
        out = first(*args)
        calls.append(out)
        if len(calls) == 2:   # the job's own look, then the one its groups are made from
            chats.keep_out(conn, chat)
        return out
    monkeypatch.setattr(follow_ups, "first_unread", then_kept_out)
    model = _model()
    assert "checked" not in _run(conn, pid, model) and not _checks(model) and calls[1]


def test_what_was_read_without_a_gap_is_kept_as_one_mark(conn):
    """Whatever the order messages came in, one row a chat is left once all of it is read; until then, one a message."""
    from tealeaves import follow_ups
    chat, pid, fid = _kept(conn)
    kept = lambda: (conn.execute("SELECT count(*) FROM follow_up_read_to").fetchone()[0],  # noqa: E731
                    conn.execute("SELECT count(*) FROM follow_up_reads").fetchone()[0])
    assert kept() == (1, 0)
    _chat(conn, 77, "Ana", [(2, ["b1", "b2"]), (5, ["a1", "a2"])], after=4)   # the newer ones came in first
    window, more = follow_ups.unread(conn, [fid], 2)
    assert more and [mid for _at, mid in window] == [_mid(conn, "a1"), _mid(conn, "a2")]
    follow_ups.was_read(conn, [fid], [mid for _at, mid in window])
    assert kept() == (1, 2) and [mid for _at, mid in follow_ups.unread(conn, [fid], 9)[0]] == [_mid(conn, "b1"), _mid(conn, "b2")]
    follow_ups.was_read(conn, [fid], [_mid(conn, "b1"), _mid(conn, "b2")])
    assert kept() == (1, 0) and follow_ups.unread(conn, [fid], 9) == ([], False)


def test_a_large_late_import_is_read_over_several_runs_each_with_its_share(conn, monkeypatch):
    from tealeaves.analysis import llm_jobs
    monkeypatch.setattr(llm_jobs, "CHECK_MESSAGES", 6)
    monkeypatch.setattr(llm_jobs, "CHECK_BEFORE", 0)
    _chat_id, pid, fid = _kept(conn)
    late = [f"late {n}" for n in range(20)]
    _chat(conn, 77, "Ana", [(4, late)], after=4)
    model = _model(later=[("F1", "done", "late 13")])
    assert _run(conn, pid, model)["still_reading"] == 1
    runs = [_read_for(model)]
    while job := conn.execute("DELETE FROM jobs WHERE type = 'open_loops' RETURNING scope").fetchone():
        model = _model(later=[("F1", "done", "late 13")])
        llm_jobs.job_open_loops(_ctx(conn, llm=model), job[0])
        runs.append(_read_for(model))
    assert [len(r) for r in runs] == [6, 6, 6, 2] and sum(runs, []) == late   # each once
    _never_again(conn, pid, fid, "late 13")


def test_an_update_keeps_what_was_read_and_goes_on_from_there(conn):
    """As migration 057 finds follow-ups from before it: only how far each was read is known."""
    from pathlib import Path
    import tealeaves.migrations
    from tealeaves import follow_ups
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, [TABLE, "great"]), (4, [BOOKED, "nice"]), (1, ["morning", "hello"])])
    old = follow_ups.write(conn, _mid(conn, TABLE), "Book a table", "me", "promise")
    new = follow_ups.write(conn, _mid(conn, "morning"), "Say good morning", "me", "promise")
    lost = follow_ups.write(conn, _mid(conn, TABLE), "Find a babysitter", "me", "promise")
    conn.execute("DELETE FROM follow_up_messages WHERE follow_up_id = %s", (lost,))
    closed = follow_ups.write(conn, _mid(conn, TABLE), "Buy a present", "me", "promise")
    follow_ups.change(conn, closed, "done", _today(conn))
    conn.execute("UPDATE follow_ups SET checked_to = (SELECT sent_at FROM messages WHERE body = 'nice') WHERE id = ANY(%s)",
                 ([old, lost, closed],))
    before = conn.execute("SELECT * FROM follow_ups ORDER BY id").fetchall()
    conn.execute("DROP TABLE follow_up_reads, follow_up_read_to, follow_up_rejections")
    conn.execute((Path(tealeaves.migrations.__file__).parent / "057_follow_up_reads.sql").read_text())
    assert conn.execute("SELECT * FROM follow_ups ORDER BY id").fetchall() == before
    assert _furthest(conn) == {old: "nice", lost: "nice"}   # the one never checked has nothing read, and a closed one isn't checked
    assert conn.execute("SELECT count(*) FROM follow_up_read_to").fetchone()[0] == 2
    first = {fid: mid for fid, (_at, mid) in follow_ups.first_unread(conn, [old, new, lost]).items()}
    assert first == {old: _mid(conn, "morning"), new: _mid(conn, "hello"), lost: _mid(conn, "morning")}
    follow_ups.was_read(conn, [old, lost], [_mid(conn, "morning"), _mid(conn, "hello")])
    assert follow_ups.first_unread(conn, [old, lost]) == {}
    assert conn.execute("SELECT count(*), count(until), (SELECT count(*) FROM follow_up_reads) FROM follow_up_read_to").fetchone() == (2, 0, 0)
    for table in ("follow_up_reads", "follow_up_read_to", "follow_up_rejections"):
        assert conn.execute("SELECT has_table_privilege('grafana_ro', %s, 'SELECT')", (table,)).fetchone()[0] is False
