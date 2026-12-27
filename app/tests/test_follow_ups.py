"""Follow-ups the owner decided about (#289): what is saved, what a later run may and may not do with it, and what goes
with a deleted chat. The conversations are made up."""
import os
import re
from datetime import date, timedelta
from html import unescape

import pytest

pytest.importorskip("psycopg")

from test_cov_llm_jobs import NOW, FakeLLM, _ctx, _summarise  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TABLE = "I'll book a table for Friday"
SECOND = "I'll book a table for the party in May too"
BOOKED = "Booked, Friday at seven"


def _chat(conn, key, name, parts):
    """A one-to-one chat with a conversation for each of parts: (days ago, [what was said]), theirs and yours in turn,
    yours first. Returns its id and the person's."""
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs, n = [], 0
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
    conn.execute("DELETE FROM jobs")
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
def ana(conn):
    """Ana's chat with one suggestion found in it: (chat, person, the suggestion's id)."""
    chat, pid = _chat(conn, 77, "Ana", [(5, [TABLE, "great"])])
    _run(conn, pid, _model([(TABLE, "Book a table for Friday", {"due": "2026-12-25"})]))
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
    assert follow_ups.save(conn, finding, "done", today) == {"id": o["id"], "was": "kept", "until": None, "state": "done"}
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


def test_a_saved_one_outlives_the_days_a_run_reads_and_is_never_called_done_for_it(conn, ana):
    from tealeaves import follow_ups
    _chat_id, pid, finding = ana
    follow_ups.save(conn, finding, "kept", _today(conn))
    conn.execute("UPDATE messages SET sent_at = sent_at - interval '200 days'")
    conn.execute("UPDATE sessions SET started_at = started_at - interval '200 days', ended_at = ended_at - interval '200 days'")
    conn.execute("UPDATE follow_ups SET checked_to = checked_to - interval '200 days'")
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
    conn.execute("UPDATE follow_ups SET checked_to = %s", (NOW - timedelta(days=8),))
    res = _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    assert (res["checked"], res["possibly_settled"]) == (1, 1)
    [o] = follow_ups.listed(conn, "kept", _today(conn))
    assert o["state"] == "kept" and o["later"]["says"] == "Possibly done" and o["later"]["text"] == BOOKED
    assert o["later"]["mid"] == _mid(conn, BOOKED) and o["later"]["mine"]
    # read once: the next run has nothing new to look at, and saying it is still open takes the message off for good
    assert "checked" not in _run(conn, pid, _model(later=[("F1", "done", BOOKED)]))
    follow_ups.still_open(conn, fid)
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
            if len(first.calls) > 1:
                raise error
            return found(user)
        found = first.answers["open_loops"]
        first.answers["open_loops"] = answer
        return first

    before = conn.execute("SELECT checked_to FROM follow_ups").fetchone()
    with pytest.raises(llm.ModelServerDown):  # holds the job, which runs again whole
        _run(conn, pid, fails(llm.ModelServerDown("the model server is down")))
    conn.rollback()
    assert _suggested(conn) == []
    for error in (llm.LLMError("not JSON"), llm.ModelTooSlow("too slow", server_up=True)):
        res = _run(conn, pid, fails(error))
        assert (res["loops"], res["not_checked"], res["check_error"]) == (1, 1, str(error)) and "checked" not in res
        assert _suggested(conn) == ["Book a table for the party"]
        assert conn.execute("SELECT checked_to FROM follow_ups").fetchone() == before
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
    conn.execute("UPDATE follow_ups SET checked_to = %s", (NOW - timedelta(days=9) + timedelta(minutes=25),))
    llm = _model(later=[("F1", "done", BOOKED)])
    assert _run(conn, pid, llm)["possibly_settled"] == 1
    checks = [m["content"] for c in llm.calls[1:] for m in c["messages"] if m["role"] == "user"]
    read = re.findall(r": (line \d+|old \d+|" + BOOKED + ")$", "\n".join(checks), re.M)
    assert read == [f"old {n}" for n in range(14, 30)] + said
    assert follow_ups.listed(conn, "kept", _today(conn))[0]["id"] == fid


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
        follow_ups.undo(conn, fid, "snoozed", None)


def test_small_words_and_other_scripts():
    from tealeaves import follow_ups as fu
    assert fu._alike("I will do it for you", "to be or not") == 0
    assert fu._alike("订一张桌子", "订桌子") > 0.5
    assert fu.day("2026-02-30") is None and fu.day(3) is None and fu._ids("x") == [] and fu._ids([1, True, "2"]) == [1]


# ---------------------------------------------------------------- pages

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
    undo = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.split('action="/follow-ups/undo"')[1].split("</form>")[0]))
    assert "Undone." in _flat(c.post("/follow-ups/undo", data=undo).text) and _suggested(conn) == ["Book a table for Friday"]
    # from their own page, and back to it
    r = c.post("/follow-ups/decide", data={"finding": finding, "state": "done", "back": f"/people/{pid}"})
    assert r.url.path == f"/people/{pid}" and "Done: “Book a table for Friday”." in _flat(r.text)
    closed = c.get("/you/follow-ups?show=closed").text
    assert "Keep again" in closed and "Closed 1" in _flat(closed)
    fid = conn.execute("SELECT id FROM follow_ups").fetchone()[0]
    r = c.post("/follow-ups/decide", data={"saved": fid, "state": "kept", "back": "/you/follow-ups?show=closed"})
    assert r.url.params["show"] == "closed" and "Kept: “" in _flat(r.text)
    undo = dict(re.findall(r'name="(\w+)" value="([^"]*)"', r.text.split('action="/follow-ups/undo"')[1].split("</form>")[0]))
    c.post("/follow-ups/undo", data=undo)
    assert conn.execute("SELECT state FROM follow_ups").fetchone()[0] == "done"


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
    assert f'?message={_mid(conn, BOOKED)}#m{_mid(conn, BOOKED)}"' in page
    assert "is still open" in _flat(c.post("/follow-ups/still-open", data={"saved": fid, "back": "/you"}).text)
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
