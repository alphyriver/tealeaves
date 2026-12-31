"""Chats, the one list (#223): stored chats and the chats Telegram lists in one table, what happens to each from now on
(pulled, not pulled, kept out), the new chats asked about first, a chat's own page with Delete, and the chats and people
kept out. Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from test_chat_delete import T0, _chat, _import

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime.now(timezone.utc)


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _body(url="/chats"):
    """The page without the menu, whitespace collapsed."""
    return " ".join(_client().get(url).text.split("</nav>", 1)[1].split())


def _table(url="/chats"):
    page = _body(url)
    return page.split('<table class="register chatlist')[1].split(">", 1)[1].split("</table>")[0] if "chatlist" in page else ""


def _row(title, url="/chats"):
    """The row of the chat with this name: (its words after the box that selects it, its HTML)."""
    for tr in re.sub(r'<td class="pick">.*?</td>', "", _table(url)).split("<tr")[1:]:
        text = _flat("<tr" + tr)
        if text.startswith(title + " "):
            return text, tr
    raise AssertionError(f"no row for {title}")


def _dialog(conn, pid, kind="direct", title=None, members=None, last=NOW, include=False, exclude=False, first_seen=None):
    conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at,
                                                  include, exclude, first_seen_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                 (pid, kind, title or f"Chat {pid}", members, last, include, exclude, first_seen or NOW - timedelta(days=30)))


def _mode(conn, mode):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", mode)
    conn.commit()


def _seed(conn):
    _import(conn, "desktop_html", [_chat("h-1", "Ana", "name:Ana", "name:Ana")], "hash-a")
    _import(conn, "api", [_chat("555", "Ben", "user555", "user555"), _chat("556", "Cleo", "user556", "user556")])
    _import(conn, "api", [_chat("h-1", "Ana", "name:Ana", "name:Ana", n=6)])
    ids = {t: conn.execute("SELECT id FROM chats WHERE title = %s", (t,)).fetchone()[0] for t in ("Ana", "Ben", "Cleo")}
    # Telegram knows of newer messages in Ben's chat than are stored, and the pull fetches both chats.
    _dialog(conn, "555", title="Ben", last=T0 + timedelta(days=3), include=True)
    _dialog(conn, "556", title="Cleo", last=T0 + timedelta(minutes=3), include=True)
    _mode(conn, "only")
    return ids


def _flags(conn, pid):
    return conn.execute("SELECT include, exclude FROM telegram_dialogs WHERE platform_chat_id = %s", (pid,)).fetchone()


def _out(conn, chat_id):
    return conn.execute("SELECT excluded, skipped_reason FROM chats WHERE id = %s", (chat_id,)).fetchone()


def _switch(html):
    """Whether a row's switch is on, or None where it has none."""
    m = re.search(r'<input type="checkbox" role="switch"[^>]*>', html)
    return m and " checked" in m[0]


def _choose(pull, **form):
    return _client().post("/chats/pulling", data={"pull": pull, **form}, follow_redirects=False)


# ---------------------------------------------------------------- the list

def test_one_list_says_how_far_each_chat_is_and_what_happens_to_it(conn):
    _seed(conn)
    _dialog(conn, "700", title="Dina", last=T0 + timedelta(days=9))
    conn.execute("UPDATE imports SET finished_at = now(), messages_new = 8, status = 'done' WHERE source = 'api'")
    conn.commit()
    page = _body()
    assert "whether it is pulled from Telegram. 2 of 4 are, when you ask; the last pull, today at " in page and "brought 8 messages." in page
    text, html = _row("Ben")
    assert "Ben Pulled up to 1 Dec 2026; the rest comes with the next pull. Direct 4 messages. " in text
    assert _switch(html) is True and '<span class="visually-hidden">Pull Ben</span>' in html and "Keep out" not in html
    assert _row("Cleo")[0].startswith("Cleo Direct 4 messages.")  # up to date, so there is nothing to say
    text, html = _row("Ana")
    assert text.startswith("Ana Direct 6 messages.")
    chat = _flat(_body(re.search(r'href="(/chats/\d+)"', html)[1]))
    assert re.search(r"Stored\. From Telegram, up to 1 Dec 2026, and an export uploaded \d+ \w+\.", chat), chat
    assert _switch(html) is None and text.endswith("Not pulled")  # not in Telegram's list
    text, html = _row("Dina")
    assert text.startswith("Dina Direct 0 ") and _switch(html) is False and 'name="pid" value="700"' in html and 'href="/chats/' not in html
    order = [_table().index(f">{n}<") for n in ("Ana", "Ben", "Cleo")] + [_table().index("Dina")]
    assert order == sorted(order)  # the most messages first, then the newest


def test_the_filters_count_and_narrow_and_the_search_keeps_them(conn):
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina")
    _dialog(conn, "c1", kind="channel", title="News")
    _dialog(conn, "g1", kind="group", title="Everyone", members=400)
    conn.commit()
    _choose("out", chat=ids["Cleo"])
    page = _body()
    assert '<a href="/chats" aria-current="page">All 4</a>' in page
    assert 'href="/chats?show=night">Pulled when you ask 1</a>' in page
    assert 'href="/chats?show=no">Not pulled 2</a>' in page and 'href="/chats?show=out">Kept out 1</a>' in page
    assert "News" not in page.split("<h2")[0] and "2 more are left out" in page and 'href="/chats?show=left"' in page
    assert [n for n in ("Ana", "Ben", "Cleo", "Dina") if n in _table("/chats?show=no")] == ["Ana", "Dina"]
    assert [n for n in ("Ana", "Ben", "Cleo", "Dina") if n in _table("/chats?show=no&q=DI")] == ["Dina"]
    assert 'name="show" value="no"' in _body("/chats?show=no")
    assert "No chats match “nobody”." in _body("/chats?q=nobody") and 'href="/chats">Clear the search' in _body("/chats?q=nobody")
    left = _body("/chats?show=left")
    assert "News" in left and "Everyone" in left and "More than 50 people" in left and "<input" not in _table("/chats?show=left")
    assert "pickbar" not in left  # nothing here can be chosen, so nothing can be selected
    assert "No chat is pulled." in _flat(_body("/chats?show=night")) or "Ben" in _table("/chats?show=night")
    assert '<a href="/chats" aria-current="page">All 4</a>' in _body("/chats?show=nonsense")


def test_an_empty_filter_says_so(conn):
    _import(conn, "desktop_html", [_chat("h-1", "Ana", "name:Ana", "name:Ana")], "hash-a")
    conn.commit()
    assert "No chat is pulled." in _body("/chats?show=night") and "No chat is kept out." in _body("/chats?show=out")
    page = _body()
    assert "Every chat tealeaves knows about." in page and "All 1</a>" in page and "the last pull" not in page
    assert _row("Ana")[0].endswith("Uploaded only") and _switch(_row("Ana")[1]) is None
    assert "Telegram isn't connected" not in page and "When a new chat appears" not in page  # nothing to pull


def test_nightly_pulls_change_the_words(conn):
    from tealeaves import config as cfg
    _seed(conn)
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    conn.commit()
    page = _body()
    assert "whether it is pulled each night. 2 of 3 are; the last pull" in page and "Pulled each night 2" in page
    ben = conn.execute("SELECT id FROM chats WHERE title = 'Ben'").fetchone()[0]
    assert "<span>Pull this chat each night</span>" in _body(f"/chats/{ben}")
    assert "Cleo is pulled each night, from the next pull on." in _flat(_client().post(
        "/chats/pulling", data={"pull": "night", "pid": "556"}).text)


def test_a_long_list_pages_and_keeps_the_filter_and_search(conn):
    for i in range(42):
        _dialog(conn, f"d{i}", title=f"Person {i:02}", last=NOW - timedelta(days=i))
    _mode(conn, "only")
    first = _body("/chats?q=person&show=no")
    assert "Showing 1 to 20 of 42" in first and "Person 19" in first and "Person 20" not in first
    assert 'href="/chats?q=person&amp;show=no&amp;page=2&amp;rows=20#chatlist" rel="next"' in first
    last = _body("/chats?q=person&show=no&page=99")
    assert "Showing 41 to 42 of 42" in last and "Person 41" in last
    row = _row("Person 41", "/chats?q=person&show=no&page=3")[1]
    assert re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', row) == [
        ("pid", "d41"), ("q", "person"), ("show", "no"), ("page", "3"), ("rows", "20"), ("pull", "no")]
    res = _choose("night", pid="d41", q="person", show="no", page="3", rows="20")
    assert res.headers["location"] == "/chats?q=person&show=no&page=3&rows=20&done=night&at=td41"
    assert "Person 41 is pulled from the next pull on." in _body(res.headers["location"])


def test_the_latest_message_is_told_in_words():
    from tealeaves.api.chats_page import latest
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    ago = {0: "Today", 1: "Yesterday", 3: "3 days ago", 8: "Last week", 22: "3 weeks ago", 40: "Last month",
           90: "Sep", 400: "Nov 2025"}
    assert {d: latest(now - timedelta(days=d), now) for d in ago} == ago and latest(None, now) == ""


# ---------------------------------------------------------------- choosing

def test_keeping_a_chat_out_and_letting_it_back_in(conn):
    ids = _seed(conn)
    res = _choose("out", chat=ids["Ben"])
    assert res.status_code == 303 and res.headers["location"] == f"/chats?done=out&at=c{ids['Ben']}"
    assert _out(conn, ids["Ben"]) == (True, "excluded") and _flags(conn, "555") == (False, True)
    page = _body(res.headers["location"])
    assert "Kept out Ben. Its 4 messages stay stored but left out of analysis, and no pull or upload adds to it." in page
    assert "Ben Its 4 messages stay stored but left out of analysis." in _row("Ben")[0]
    assert "1 of 3 is, when you ask" in page and "Kept out 1</a>" in page
    conn.execute("DELETE FROM jobs")
    conn.commit()
    _choose("out", chat=ids["Ben"])  # again: it stays out, and nothing is worked out again
    assert _out(conn, ids["Ben"]) == (True, "excluded") and conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    res = _choose("no", chat=ids["Ben"])
    assert _out(conn, ids["Ben"]) == (False, None) and _flags(conn, "555") == (False, True)
    assert "Ben isn&#39;t pulled. Its 4 messages stay stored." in _body(res.headers["location"])
    _choose("night", chat=ids["Ben"])
    assert _flags(conn, "555") == (True, False)


def test_keeping_a_direct_chat_out_works_its_person_out_again(conn):
    """#237: the person's summaries, open loops, topics and labels are queued, so they follow the chats that count."""
    ids = _seed(conn)
    ben = conn.execute("SELECT counterpart_person_id FROM chats WHERE id = %s", (ids["Ben"],)).fetchone()[0]
    for pull in ("out", "night"):
        conn.execute("DELETE FROM jobs")
        conn.commit()
        _choose(pull, chat=ids["Ben"])
        queued = {(t, s.get("person_id")) for t, s in conn.execute("SELECT type, scope FROM jobs")}
        assert {("track_changed", ben), ("open_loops", ben), ("topics", ben), ("person_labels", ben),
                ("rollups", None), ("index_passages", None), ("self_profile", None)} | (
                    {("classify", None)} if pull == "night" else set()) == queued, pull  # its messages have no mood yet (#599)


def test_a_chat_kept_out_stays_out_of_later_imports(conn):
    ids = _seed(conn)
    _choose("out", chat=ids["Cleo"])
    _, stats = _import(conn, "api", [_chat("556", "Cleo", "user556", "user556", n=8)])
    assert stats.chats_skipped == 1
    assert conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (ids["Cleo"],)).fetchone()[0] == 4


def test_a_chat_never_stored_can_be_kept_out_before_anything_comes_in(conn):
    from tealeaves import telegram_account as tg
    _dialog(conn, "700", title="Dina")
    _mode(conn, "all_except")
    assert tg.pulled_count(conn, "all_except", 50) == 1
    res = _choose("out", pid="700")
    cid = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '700'").fetchone()[0]
    assert res.headers["location"] == f"/chats?done=out&at=c{cid}" and _out(conn, cid) == (True, "excluded")
    assert "Kept out Dina. No pull or upload brings it in." in _body(res.headers["location"])
    assert tg.pulled_count(conn, "all_except", 50) == 0
    _, stats = _import(conn, "desktop_json", [_chat("700", "Dina", "user700", "user700")], "hash-d")
    assert stats.chats_skipped == 1 and conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    _choose("night", pid="700")  # by its Telegram id still, from a page opened before
    assert _out(conn, cid) == (False, None) and _flags(conn, "700") == (True, False)
    _, stats = _import(conn, "api", [_chat("700", "Dina", "user700", "user700")])
    assert conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (cid,)).fetchone()[0] == 4


def test_changes_to_a_chat_that_is_gone_or_to_nothing_are_refused(conn):
    ids = _seed(conn)
    gone = "/chats?error=That+chat+no+longer+exists."
    for chat in ("999999", "\u00b2", "9" * 19):
        assert _choose("out", chat=chat).headers["location"] == gone
    assert _choose("night", pid="nobody").headers["location"] == gone
    assert _choose("out", pid="nobody").headers["location"] == gone
    assert "error=Choose+whether" in _choose("maybe", chat=ids["Ben"]).headers["location"]
    assert "error=Choose+whether" in _choose("out", which="shown").headers["location"]  # never everything at once
    assert _out(conn, ids["Ben"]) == (False, None)


def test_every_chat_shown_can_be_changed_at_once(conn):
    from tealeaves import telegram_account as tg
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina")
    _dialog(conn, "701", title="Dan")
    _dialog(conn, "g1", kind="group", title="Dancers", members=400)  # too big, so never in it
    conn.commit()
    _choose("out", chat=ids["Cleo"])
    assert "Change all 3 at once" in _body() and "Change all" not in _body("/chats?q=dina")
    res = _choose("night", which="shown", q="da", show="no")
    assert res.headers["location"] == "/chats?q=da&show=no&msg=1+chat+is+pulled+from+the+next+pull+on."
    assert tg.selection(conn)[0] == {"555", "701"}
    res = _choose("no", which="shown")
    assert "3+chats+aren%27t+pulled.+What+is+stored+stays." in res.headers["location"]
    assert tg.selection(conn) == (set(), {"555", "556", "700", "701"}) and _out(conn, ids["Cleo"])[0]


# ---------------------------------------------------------------- the switch, and the bar for several (#343)

def test_a_ticked_switch_sends_on_and_an_unticked_one_off(conn):
    """Without scripts the form is sent as the browser would: "no" always, and "night" after it when it is ticked."""
    from tealeaves import telegram_account as tg
    _seed(conn)
    form = _row("Ben")[1]
    assert form.index('name="pull" value="no"') < form.index('name="pull" value="night"') and "<noscript><button>Save" in form
    c = _client()
    c.post("/chats/pulling", data={"pid": "555", "pull": ["no"]})
    assert "555" not in tg.selection(conn)[0]
    c.post("/chats/pulling", data={"pid": "555", "pull": ["no", "night"]})
    assert "555" in tg.selection(conn)[0]


def test_what_a_switch_brings_back_is_all_on_the_page(conn):
    """htmx takes these parts from the answer by id. The switch isn't one of them, so a second press is never lost."""
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina")
    conn.commit()
    for url, row in (("/chats", "t700"), ("/chats?show=no", "t700"), (f"/chats/{ids['Ben']}", f"c{ids['Ben']}")):
        page = _body(url)
        form = next(f for f in page.split('<form class="pulls"')[1:] if f'id="pull-{row}"' in f).split("</form>")[0]
        parts = re.search(r'hx-select-oob="([^"]+)"', form)[1].split(",")
        assert 'hx-swap="none"' in form and "#chats-said:innerHTML" in parts and f"#pull-{row}" not in parts
        for part in parts:
            assert f'id="{part[1:].split(":")[0]}"' in page, (url, part)


def test_a_chat_switched_in_a_filter_keeps_its_row_until_the_next_visit(conn):
    _seed(conn)
    _dialog(conn, "700", title="Dina")
    conn.commit()
    res = _choose("night", pid="700", show="no")
    after = res.headers["location"]
    assert after == "/chats?show=no&done=night&at=t700"
    assert "Nothing stored yet" in _row("Dina")[0] and "Nothing stored yet" not in _row("Dina", after)[0]
    assert _switch(_row("Dina", after)[1]) is True and "Not pulled 1</a>" in _body(after)
    assert "Dina" not in _table("/chats?show=no")


def test_a_chat_kept_out_is_let_back_in_from_its_row(conn):
    ids = _seed(conn)
    _choose("out", chat=ids["Ben"])
    text, html = _row("Ben")
    assert _switch(html) is None and "Kept out Include again : Ben" in text and f'hx-select="#c{ids["Ben"]}"' in html
    res = _choose("in", chat=ids["Ben"], show="out")
    assert _out(conn, ids["Ben"]) == (False, None) and _flags(conn, "555") == (False, True)
    assert _switch(_row("Ben", res.headers["location"])[1]) is False
    _choose("night", chat=ids["Ben"])
    _choose("in", chat=ids["Ben"])  # again, from an old page: it was let in already, and stays pulled
    assert _flags(conn, "555") == (True, False)
    _choose("out", chat=ids["Ana"])
    assert "until you switch" not in _body(f"/chats/{ids['Ana']}")  # an upload has no switch
    res = _choose("in", chat=ids["Ana"])
    assert "Ana is included again. Its 6 messages count from the next figures on.</p>" in _body(res.headers["location"])
    assert _choose("in", pid="nobody").headers["location"] == "/chats?error=That+chat+no+longer+exists."


def _picked(pull, *keys, **form):
    return _choose(pull, which="picked", id=list(keys), **form)


def test_rows_are_selected_and_the_bar_acts_on_them(conn):
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina")
    conn.commit()
    bar = lambda url: re.findall(r"<button[^>]*>([^<]+)</button>",  # noqa: E731
                                 _body(url).split('id="pickbar"')[1].split("</form>")[0])
    _choose("out", chat=ids["Cleo"])
    assert bar("/chats") == ["Clear", "Keep out", "Don't pull", "Pull"]
    assert bar("/chats?show=out") == ["Clear", "Include again"]
    boxes = re.findall(r'<input type="checkbox" name="id" value="(\w+)" form="pickbar"', _table())
    assert sorted(boxes) == sorted([f"c{i}" for i in ids.values()] + ["t700"])
    assert '<span class="visually-hidden">Select Dina</span>' in _table()

    res = _picked("night", f"c{ids['Ben']}", f"c{ids['Cleo']}", f"c{ids['Ana']}", "t700", "c999999", q="", show="")
    assert res.headers["location"] == "/chats?done=night&n=2&out=1&fixed=1&lost=1#done"
    assert ('id="done" tabindex="-1" data-acted>2 chats are pulled from the next pull on. 1 is kept out, so not pulled. '
            "Include it again first. 1 isn&#39;t in Telegram&#39;s chat list, so can&#39;t be pulled. 1 is no longer here.</p>"
            ) in _body(res.headers["location"])
    assert _flags(conn, "555") == (True, False) == _flags(conn, "700") and _out(conn, ids["Cleo"])[0]

    res = _picked("no", f"c{ids['Ben']}", "t700", q="e", show="night", page="2")
    assert res.headers["location"] == "/chats?q=e&show=night&page=2&done=no&n=2#done"
    assert "2 chats aren&#39;t pulled. What is stored stays." in _body(res.headers["location"])
    assert _flags(conn, "555") == (False, True) == _flags(conn, "700")


def test_several_are_kept_out_and_included_again(conn):
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina", include=True)
    conn.commit()
    res = _picked("out", f"c{ids['Ben']}", "t700")
    dina = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '700'").fetchone()[0]
    assert _out(conn, ids["Ben"]) == (True, "excluded") == _out(conn, dina) and _out(conn, ids["Cleo"]) == (False, None)
    assert _flags(conn, "700") == (False, True) == _flags(conn, "555")
    assert "2 chats are kept out. What is stored stays, left out of analysis" in _body(res.headers["location"])
    assert "Nothing changed. 2 are kept out, so not pulled. Include them again first." in _body(
        _picked("night", f"c{ids['Ben']}", "t700").headers["location"])  # t700 still finds the chat, stored since
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'rollups'").fetchone()[0] == 1
    res = _picked("in", f"c{ids['Ben']}", f"c{dina}", show="out")
    assert res.headers["location"] == "/chats?show=out&done=in&n=2#done"
    assert "2 chats are included again, and count from the next figures on." in _body(res.headers["location"])
    assert _out(conn, ids["Ben"]) == (False, None) == _out(conn, dina)


def test_the_bar_with_nothing_or_too_much_selected_changes_nothing(conn):
    ids = _seed(conn)
    assert "error=No+chat+was+selected" in _choose("night", which="picked").headers["location"]
    assert "select+up+to+500" in _picked("out", *[f"c{i}" for i in range(501)], f"c{ids['Ben']}").headers["location"]
    assert _out(conn, ids["Ben"]) == (False, None)
    assert "done" not in _body("/chats?done=nonsense&n=3").split("<table")[0]


def test_the_first_switch_under_the_old_all_mode_turns_off_only_its_own_chats(conn):
    """set_pull turns the old mode into one with a switch per chat, once, however many chats are changed together."""
    from tealeaves import telegram_account as tg
    ids = _seed(conn)
    _dialog(conn, "700", title="Dina")
    _mode(conn, "all")
    _picked("no", f"c{ids['Ben']}", "t700")
    assert tg.selection(conn) == (set(), {"555", "700"}) and _switch(_row("Cleo")[1]) is True


def test_what_was_done_to_several_reads_right_for_one():
    from tealeaves.api.chats_page import said_many
    assert said_many("in", 1, True) == "1 chat is included again, and counts from the next figures on."
    assert said_many("night", 1, True) == "1 chat is pulled each night, from the next pull on."
    assert said_many("night", 0, True, fixed=2, lost=2) == ("Nothing changed. 2 aren't in Telegram's chat list, so can't be "
                                                            "pulled. 2 are no longer here.")


# ---------------------------------------------------------------- new chats

def test_new_chats_are_asked_about_first(conn):
    from tealeaves import telegram_account as tg
    _dialog(conn, "1", title="Old friend", first_seen=NOW - timedelta(days=30))
    _dialog(conn, "2", title="Hana Sato", first_seen=NOW - timedelta(hours=1))
    _dialog(conn, "3", kind="group", title="Book club", members=14, first_seen=NOW - timedelta(hours=1))
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    _mode(conn, "ask")
    asked = _body().split('id="new"')[1].split("</section>")[0]
    assert "2 new chats since the last pull" in asked and "Hana Sato" in asked and "Book club" in asked and "Old friend" not in asked
    assert 'aria-label="Don\'t pull Hana Sato"' in asked and "Pull all" not in asked
    assert "Hana Sato</b>, a direct chat" in asked and "Book club</b>, a group of 14 people" in asked
    assert '<span>Chats</span><span class="count">2 new</span>' in _client().get("/chats").text  # the menu says it too
    assert "Hana Sato new Direct" in _row("Hana Sato")[0]
    assert 'href="/chats#new">Decide about 2 chats</a>' in _client().get("/").text
    _choose("no", pid="2")
    asked = _body().split('id="new"')[1].split("</section>")[0]
    assert "1 new chat since the last pull" in asked and "Nothing is read from it until" in asked and "Hana Sato" not in asked
    res = _choose("night", which="waiting")
    assert "1+chat+is+pulled" in res.headers["location"] and tg.selection(conn) == ({"3"}, {"2"})
    assert 'id="new"' not in _body() and "new</span></a>" not in _client().get("/chats").text


def test_a_new_chat_kept_out_is_not_asked_about(conn):
    from tealeaves import telegram_account as tg
    _dialog(conn, "1", first_seen=NOW - timedelta(days=30))
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    _import(conn, "desktop_json", [_chat("2", "Hana", "user2", "user2")], "hash-h")
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded'")
    _dialog(conn, "2", title="Hana", first_seen=NOW - timedelta(hours=1))
    assert tg.waiting_new_chats(conn, 50) == []


def test_more_than_six_new_chats_are_counted(conn):
    _dialog(conn, "0", first_seen=NOW - timedelta(days=30))
    for i in range(1, 9):
        _dialog(conn, str(i), title=f"New {i}", first_seen=NOW - timedelta(hours=1))
    conn.execute("INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %s)",
                 (NOW - timedelta(days=1),))
    _mode(conn, "ask")
    asked = _body().split('id="new"')[1].split("</section>")[0]
    assert asked.count(' name="pid" ') == 6 and "And 2 more, marked new in the list." in asked and "Pull all 8" in asked


def test_what_happens_to_new_chats_is_chosen_under_the_list(conn):
    from tealeaves import config as cfg
    _dialog(conn, "1")
    _mode(conn, "only")
    c = _client()
    assert re.search(r'value="skip" checked', c.get("/chats").text)
    c.post("/chats/new-chats", data={"answer": "ask"})
    assert cfg.Config.load(conn).get("import.platforms.telegram.selection") == "ask"
    assert "New chats are pulled from the next pull on." in c.post("/chats/new-chats", data={"answer": "pull"}).text
    assert "Pick one of the three" in c.post("/chats/new-chats", data={"answer": "maybe"}).text


# ---------------------------------------------------------------- a chat's own page, and Delete

def test_a_chat_has_a_page_of_its_own_with_delete(conn):
    ids = _seed(conn)
    page = _body(f"/chats/{ids['Ben']}")
    assert ">Ben</h1>" in page and "Direct chat. 4 messages stored, all from 1 December 2026" in _flat(page)
    assert f'class="button-link danger" href="/chats/{ids["Ben"]}/delete">Delete this chat</a>' in page
    assert _switch(page) is True and "Pull this chat when I ask" in page
    assert '<button name="pull" value="out">Keep out</button>' in page and "Include again" not in page
    assert "/delete" not in _table()  # Delete left the list
    res = _choose("out", chat=ids["Ben"], back="chat")
    assert res.headers["location"] == f"/chats/{ids['Ben']}?done=out"
    page = _body(res.headers["location"])
    assert "Kept out Ben." in page and "Direct chat, kept out." in _flat(page)
    assert _switch(page) is None and "<h2>Kept out</h2>" in page
    res = _choose("in", chat=ids["Ben"], back="chat")
    page = _body(res.headers["location"])
    assert "Ben is included again. Its 4 messages count from the next figures on. It isn&#39;t pulled until you switch it on." in page
    assert _switch(page) is False
    assert "only grows when you upload a newer export" in _body(f"/chats/{ids['Ana']}")
    assert "That+chat+no+longer+exists" in _client().get("/chats/999999", follow_redirects=False).headers["location"]


def test_the_page_of_a_chat_with_nothing_stored(conn):
    _import(conn, "api", [_chat("c9", "News", "user9", "user9", n=0)])
    conn.execute("UPDATE chats SET kind = 'channel', skipped_reason = 'channel'")
    conn.commit()
    cid = conn.execute("SELECT id FROM chats").fetchone()[0]
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, skipped_reason) VALUES ('telegram', 's1', 'saved', 'saved_messages')")
    conn.commit()
    assert "Saved Messages Saved Messages" in _row("Saved Messages", "/chats?show=left")[0]  # Telegram gives it no name
    page = _flat(_body(f"/chats/{cid}"))
    assert "Channel, left out of analysis. Nothing is stored from it." in page and "Keep out" not in page


def test_delete_asks_for_the_chat_name(conn):
    ids = _seed(conn)
    client = _client()
    page = client.get(f"/chats/{ids['Cleo']}/delete").text
    assert "Delete Cleo?</h1>" in page and "Type <b>Cleo</b> to confirm." in page
    assert "from Telegram pulls" in page and "0 conversations" not in page
    res = client.post(f"/chats/{ids['Cleo']}/delete", data={"confirm": "delete", "keep_out": "1"}, follow_redirects=False)
    assert "Type+the+chat%27s+name" in res.headers["location"]
    assert conn.execute("SELECT deleted_at FROM chats WHERE id = %s", (ids["Cleo"],)).fetchone()[0] is None
    res = client.post(f"/chats/{ids['Cleo']}/delete", data={"confirm": " cleo ", "keep_out": "1"}, follow_redirects=False)
    assert "Deleted+4+messages" in res.headers["location"]
    kept = _table("/chats?show=out")
    assert "Deleted chat" in kept and "Cleo" not in kept and re.search(r"On \d+ \w+ \d{4}\. Nothing from it is stored", kept)
    assert "/delete" not in kept and f'action="/chats/{ids["Cleo"]}/include-again"' in kept
    assert "is+deleted" in client.get(f"/chats/{ids['Cleo']}", follow_redirects=False).headers["location"]
    assert _choose("night", chat=ids["Cleo"]).headers["location"] == "/chats?error=That+chat+no+longer+exists."


def test_a_forgotten_persons_chat_offers_nothing(conn):
    ids = _seed(conn)
    conn.execute("UPDATE chats SET excluded = true, deleted_at = now(), skipped_reason = 'forgotten', title = NULL WHERE id = %s",
                 (ids["Ben"],))
    conn.commit()
    text, html = _row("A forgotten person's chat", "/chats?show=out")
    assert "Stays out while that person is forgotten." in text and "<form" not in html


# ---------------------------------------------------------------- people kept out, and who may change things

def test_people_kept_out_are_listed_with_the_chats_kept_out(conn):
    _seed(conn)
    assert "Nobody." in _body("/chats?show=out") and "People kept out" not in _body()
    ben = conn.execute("UPDATE persons SET excluded = true WHERE display_name = 'Ben' RETURNING id").fetchone()[0]
    conn.execute("UPDATE persons SET forgotten_at = now(), display_name = 'Forgotten person' WHERE display_name = 'Cleo'")
    conn.commit()
    people = _body("/chats?show=out").split('id="people"')[1]
    assert f'href="/people/{ben}">Ben</a>' in people and "A forgotten person" in people and "Forgotten on" in people
    assert "Kept out of profiles" in people
    assert people.count("/include") == 1 and "Kept out entirely" not in _client().get("/requests").text
    res = _client().post(f"/chats/people/{ben}/include", follow_redirects=False)
    assert res.headers["location"].startswith("/chats?show=out&msg=Included+again")
    assert conn.execute("SELECT excluded FROM persons WHERE id = %s", (ben,)).fetchone()[0] is False
    assert "can%27t+be+included" in _client().post("/chats/people/999999/include", follow_redirects=False).headers["location"]


def test_everyone_kept_out_or_forgotten_can_be_reached(conn):
    """#600: with more than 8 people the list led to the Kept out filter on People, which has nobody you forgot."""
    _seed(conn)
    for i in range(41):
        conn.execute("INSERT INTO persons (display_name, excluded) VALUES (%s, true)", (f"Person {i:02}",))
    for i in range(12):
        conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('Forgotten person', now() - %s * interval '1 day')", (i,))
    conn.commit()
    pages = [_body(f"/chats?show=out&people_page={p}").split('id="people"')[1] for p in (1, 2, 3)]
    assert "Showing 1 to 20 of 53" in pages[0] and "who=excluded" not in "".join(pages)
    assert sum(p.count("A forgotten person") for p in pages) == 12
    assert [n for p in pages for n in re.findall(r">(Person \d\d)</a>", p)] == [f"Person {i:02}" for i in range(41)]
    assert 'aria-label="Pages of the people kept out"' in pages[0]
    # Include again comes back to the same rows, and the list of chats above keeps its own page
    row = pages[2].split("<form")[1]
    sent = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', row))
    assert sent == {"show": "out", "people_page": "3", "rows": "20"}
    res = _client().post(re.search(r'action="([^"]+)"', row)[1], data=sent, follow_redirects=False)
    assert res.headers["location"].startswith("/chats?show=out&rows=20&people_page=3&msg=Included+again")


def test_the_two_lists_of_what_is_kept_out_keep_each_others_page(conn):
    for i in range(45):
        _dialog(conn, f"d{i}", title=f"Chat {i:02}", exclude=False)
        conn.execute("INSERT INTO persons (display_name, excluded) VALUES (%s, true)", (f"Person {i:02}",))
    conn.commit()
    _client().post("/chats/pulling", data={"pull": "out", "which": "picked", "id": [f"td{i}" for i in range(45)]})
    page = _body("/chats?show=out&page=2&people_page=3&rows=20")
    chats, people = page.split('id="people"')
    assert "Showing 21 to 40 of 45" in chats and "Showing 41 to 45 of 45" in people
    assert 'href="/chats?people_page=3&amp;show=out&amp;page=3&amp;rows=20#chatlist" rel="next"' in chats
    assert 'href="/chats?page=2&amp;show=out&amp;people_page=2&amp;rows=20#people" rel="prev"' in people
    # a longer page starts both lists where they were
    back = re.search(r'action="/rows".*?name="back" value="([^"]+)"', people)[1].replace("&amp;", "&")
    res = _client().post("/rows", data={"back": back, "rows": "50"}, follow_redirects=False)
    assert res.headers["location"] == "/chats?show=out#people"
    back = back.replace("rows=20", "rows=50").replace("people_page=3", "people_page=1")
    res = _client().post("/rows", data={"back": back, "rows": "20"}, follow_redirects=False)
    assert res.headers["location"] == "/chats?show=out&page=3&rows=20#people"


def test_an_account_that_only_reads_sees_the_choice_as_words(conn, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    ids = _seed(conn)
    _choose("out", chat=ids["Cleo"])
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    assert _row("Ben")[0].endswith("When I ask") and _row("Cleo")[0].endswith("Kept out") and _row("Ana")[0].endswith("Not pulled")
    assert "<input" not in _table() and "<button" not in _table() and "pickbar" not in _body() and "selection.js" not in _body()
    page = _body(f"/chats/{ids['Ben']}")
    assert "/delete" not in page and "/chats/pulling" not in page and "Pulled when I ask." in _flat(page)
