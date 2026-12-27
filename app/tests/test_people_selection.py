"""Acting on the people selected on People (#227): Track, Stop tracking, Keep out, Include again and Merge for several
people at once, what the page then says, and Undo. What the browser keeps while you page and search is checked in
Chromium (e2e/selection.py). Demo names only. Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest

from test_people_page import _client, _direct, _group, _import, _person

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NAMES = ("Ann Example", "Ben Example", "Cat Example", "Dan Example", "Eve Example")


@pytest.fixture()
def people(conn):
    """{first name: id} for five people you have a one-to-one chat with, and Gus, who is only in a group."""
    _import(conn, [_direct(str(10 + i), name, 12 - i) for i, name in enumerate(NAMES)]
            + [_group("20", "Climbing", [("u30", "Gus Example")], 8)])
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return {name.split()[0]: _person(conn, name) for name in (*NAMES, "Gus Example")}


def _flags(conn, pid):
    return conn.execute("SELECT tracked, excluded FROM persons WHERE id = %s", (pid,)).fetchone()


def _jobs(conn, kind):
    return [r[0] for r in conn.execute("SELECT (scope->>'person_id')::int FROM jobs WHERE type = %s ORDER BY id", (kind,))]


def _said(page):
    """The line under "done", as text."""
    m = re.search(r'<div class="undo" id="done".*?</p>', page, re.S)
    return re.sub(r"\s+([.,])", r"\1", " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(0))).split())) if m else None


def _act(client, action, *ids, back=""):
    return client.post("/people/act", data={"action": action, "id": list(ids), "back": back})


def _undo(client, page):
    """Press the Undo that page offers."""
    form = re.search(r'<form[^>]*action="/people/undo".*?</form>', page, re.S).group(0)
    return client.post("/people/undo", data=dict(re.findall(r'name="(\w+)" value="([^"]*)"', form)))


# ---------------------------------------------------------------- the page

def test_rows_are_selected_and_one_bar_acts_on_them(conn, people):
    page = _client().get("/people").text
    table = page.split('class="register everyone-table')[1].split("</table>")[0]
    assert table.count('type="checkbox"') == 6 and "<button" not in table  # no button on any row
    assert (f'<label class="box"><input type="checkbox" name="id" value="{people["Ann"]}" form="pickbar" autocomplete="off">'
            '<span class="visually-hidden">Select Ann Example</span></label>') in table
    bar = page.split('id="pickbar"')[1].split("</form>")[0]
    assert re.findall(r"<button[^>]*>([^<]+)</button>", bar) == ["Clear", "Keep out", "Merge", "Track"]
    assert "Select people to track them, merge them or keep them out." in bar
    assert '<p class="count" role="status" data-count></p>' in bar  # there before it fills, so it is read out
    assert "danger" not in bar and 'formaction="/people/merge" formmethod="get"' in bar  # Merge only opens a page that asks


def test_each_list_offers_what_fits_it(conn, people):
    client = _client()
    _act(client, "track", people["Ann"])
    _act(client, "exclude", people["Ben"])
    buttons = lambda url: re.findall(  # noqa: E731
        r"<button[^>]*>([^<]+)</button>", client.get(url).text.split('id="pickbar"')[1].split("</form>")[0])
    assert buttons("/people?tracked=all") == ["Clear", "Keep out", "Merge", "Stop tracking"]
    assert buttons("/people?who=excluded") == ["Clear", "Merge", "Include again"]


def test_an_account_that_only_reads_sees_the_lists_without_checkboxes(conn, people, monkeypatch):
    from tealeaves.api import signin
    client = _client()
    page = _act(client, "track", people["Ann"]).url
    reader = {"id": 7, "provider": "oidc", "username": "kim", "access": "user", "session_id": 0}
    monkeypatch.setattr(signin, "lookup", lambda token: (dict(reader), False))
    for path in ("/people", "/people?tracked=all", str(page)):
        text = client.get(path).text
        assert "Example" in text and "checkbox" not in text and "pickbar" not in text and "/people/undo" not in text
    for path, data in (("/people/act", {"action": "track", "id": people["Ben"]}),
                       ("/people/undo", {"action": "track", "ids": str(people["Ann"])}),
                       ("/people/merge", {"id": [people["Ann"], people["Ben"]], "keep": people["Ann"]})):
        assert client.post(path, data=data).status_code == 403
    assert _flags(conn, people["Ann"]) == (True, False) and _flags(conn, people["Ben"]) == (False, False)


def test_signed_out_nothing_happens(conn, people, real_sign_in):
    client = _client()
    for path in ("/people/act", "/people/undo", "/people/merge"):
        res = client.post(path, data={"action": "track", "id": people["Ann"]}, follow_redirects=False)
        assert res.status_code == 303 and res.headers["location"].startswith("/sign-in")
    assert client.get("/people/merge", follow_redirects=False).headers["location"].startswith("/sign-in")
    assert _flags(conn, people["Ann"]) == (False, False)


# ---------------------------------------------------------------- tracking

def test_track_several_says_what_comes_next_and_undo_takes_it_back(conn, people):
    client = _client()
    three = [people[n] for n in ("Ann", "Ben", "Cat")]
    res = _act(client, "track", *three)
    assert res.url.fragment == "done"  # the browser puts you at the line that says it
    assert _said(res.text) == ("Tracked Ann Example, Ben Example and Cat Example. Summaries of your conversations with "
                               "them are queued.")
    assert _jobs(conn, "track_changed") == three and len(_jobs(conn, "rollups")) == 1
    assert all(_flags(conn, p) == (True, False) for p in three) and _flags(conn, people["Dan"]) == (False, False)
    res = _undo(client, res.text)
    assert "Stopped tracking Ann Example" in _said(res.text)
    assert all(_flags(conn, p) == (False, False) for p in three)


def test_names_never_go_in_an_address(conn, people):
    res = _act(_client(), "exclude", people["Ann"], people["Ben"])
    assert "Example" not in str(res.url) and "Example" in _said(res.text)


def test_more_than_three_people_are_counted(conn, people):
    res = _act(_client(), "track", *[people[n] for n in ("Ann", "Ben", "Cat", "Dan", "Eve")])
    assert _said(res.text).startswith("Tracked Ann Example, Ben Example, Cat Example and 2 more.")


def test_tracking_someone_only_in_groups_doesnt_promise_summaries(conn, people):
    client = _client()
    assert _said(_act(client, "track", people["Gus"]).text) == (
        "Tracked Gus Example. Summaries are written from one-to-one chats, and you have none with them yet.")
    _act(client, "untrack", people["Gus"])
    assert "Summaries are queued for the one you have a one-to-one chat with." in _said(
        _act(client, "track", people["Gus"], people["Ann"]).text)
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded'")
    conn.commit()
    _act(client, "untrack", people["Gus"], people["Ann"])
    assert "you have none with any of them yet." in _said(_act(client, "track", people["Gus"], people["Ann"]).text)


def test_pressing_twice_never_undoes_it(conn, people):
    """The owner's second press of Track used to turn tracking off."""
    client = _client()
    _act(client, "track", people["Ann"])
    again = _act(client, "track", people["Ann"])
    assert _flags(conn, people["Ann"]) == (True, False)
    assert _said(again.text) == "Nothing changed. 1 person was already tracked."
    assert "/people/undo" not in again.text and len(_jobs(conn, "track_changed")) == 1


def test_stop_tracking_from_the_list_of_tracked_people(conn, people):
    client = _client()
    _act(client, "track", people["Ann"], people["Ben"])
    res = _act(client, "untrack", people["Ann"], back="tracked=all&tracked_page=1")
    assert res.url.path == "/people" and parse_qs(res.url.query.decode())["tracked"] == ["all"]
    assert _said(res.text) == ("Stopped tracking Ann Example. No more summaries are written for them, and those still "
                               "queued are skipped. What was already written stays.")
    res = _act(client, "untrack", people["Ben"], back="tracked=all")  # the last one: the line and its Undo still show
    assert "You don't track anyone." in unescape(res.text) and "Stopped tracking Ben Example." in _said(res.text)
    _undo(client, res.text)
    assert _flags(conn, people["Ben"]) == (True, False) and _jobs(conn, "track_changed")[-1] == people["Ben"]


def test_with_summaries_for_everyone_stopping_doesnt_say_they_end(conn, people):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.tracked_only_llm", False)
    conn.commit()
    client = _client()
    _act(client, "track", people["Ann"])
    assert "Summaries are still written for them" in _said(_act(client, "untrack", people["Ann"]).text)


# ---------------------------------------------------------------- keeping out

def test_keep_out_and_undo_put_everyone_back_as_they_were(conn, people):
    client = _client()
    _act(client, "track", people["Ann"])
    res = _act(client, "exclude", people["Ann"], people["Ben"])
    assert _said(res.text).startswith("Kept out Ann Example and Ben Example. They are left out of every count")
    assert "Any profile picture of them is deleted. Undo doesn't bring it back" in _said(res.text)
    assert _flags(conn, people["Ann"]) == _flags(conn, people["Ben"]) == (False, True)
    _undo(client, res.text)
    assert _flags(conn, people["Ann"]) == (True, False) and _flags(conn, people["Ben"]) == (False, False)


def test_with_pictures_off_keeping_out_says_nothing_about_them(conn, people):
    from tealeaves import config as cfg
    from tealeaves import people_actions, photos
    off = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, _nested(photos.SETTING, False)))
    people_actions.act(conn, "exclude", [people["Ann"]])
    assert "picture" not in people_actions.note(conn, off, "exclude", [people["Ann"]])["next"]


def _nested(key: str, value) -> dict:
    for part in reversed(key.split(".")):
        value = {part: value}
    return value


def test_include_again_from_the_people_kept_out(conn, people):
    client = _client()
    _act(client, "exclude", people["Ann"], people["Ben"])
    res = _act(client, "include", people["Ann"], people["Cat"], back="who=excluded")
    assert _said(res.text) == ("Included again: Ann Example. They are counted again from the next figures on. "
                               "1 person was not kept out.")
    assert _flags(conn, people["Ann"]) == (False, False) and "who=excluded" in str(res.url)
    # someone tracked and kept out at once, as older versions allowed: included again, their summaries are queued
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (people["Ben"],))
    conn.commit()
    _act(client, "include", people["Ben"])
    assert _jobs(conn, "track_changed") == [people["Ben"]]


def test_with_everyone_kept_out_the_list_and_undo_are_still_there(conn, people):
    client = _client()
    res = _act(client, "exclude", *people.values())
    assert "You keep out everyone you have messages with." in res.text and "/people/undo" in res.text
    assert '<option value="excluded">Kept out (6)</option>' in res.text


# ---------------------------------------------------------------- a selection that no longer fits

def test_only_those_it_fits_are_changed_and_the_rest_are_accounted_for(conn, people):
    from tealeaves.privacy.forget import forget
    client = _client()
    _act(client, "track", people["Ann"])
    _act(client, "exclude", people["Ben"])
    forget(conn, people["Cat"])
    conn.commit()
    res = _act(client, "track", *[people[n] for n in ("Ann", "Ben", "Cat", "Dan")], 999999)
    assert _said(res.text) == (
        "Tracked Dan Example. Summaries of your conversations with them are queued. 1 person was already tracked. "
        "1 person is kept out, so is not tracked. Include them again first. 2 people are no longer here.")
    assert _flags(conn, people["Ben"]) == (False, True) and _flags(conn, people["Cat"])[0] is False
    _undo(client, res.text)  # only what this press changed
    assert _flags(conn, people["Ann"]) == (True, False) and _flags(conn, people["Dan"]) == (False, False)


def test_you_are_never_untracked_kept_out_or_merged(conn, people):
    from tealeaves import db
    me = db.me_person_id(conn)
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (me,))
    conn.commit()
    client = _client()
    for action in ("untrack", "exclude"):
        assert _said(_act(client, action, me).text) == "Nothing changed. 1 person is no longer here."
    assert _flags(conn, me) == (True, False)
    res = client.post("/people/merge", data={"id": [me, people["Ann"]], "keep": people["Ann"]})
    assert "Merging takes at least two people who are still here." in _said(res.text)


def test_nobody_selected_too_many_and_nonsense_change_nothing(conn, people, monkeypatch):
    from tealeaves import people_actions
    client = _client()
    assert _said(_act(client, "track").text) == "Nobody was selected, so nothing changed."
    assert _said(client.post("/people/act", data={"action": "track", "id": ["x", "-1", "²", "9" * 30]}).text) == (
        "Nobody was selected, so nothing changed.")
    monkeypatch.setattr(people_actions, "MOST", 2)
    for res in (_act(client, "track", *people.values()),
                client.get("/people/merge", params={"id": list(people.values())})):
        assert "people at once" in _said(res.text) and "data-acted" not in res.text  # the selection stays
    assert client.post("/people/act", data={"action": "forget", "id": people["Ann"]}).status_code == 400
    assert client.post("/people/undo", data={"action": "forget", "ids": "1"}).status_code == 400
    assert not _jobs(conn, "track_changed")


def test_an_error_part_way_leaves_everyone_as_they_were(conn, people, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves import people_actions
    from tealeaves.api.app import app
    calls = []

    def fails_second_time(conn, pid):
        calls.append(pid)
        if len(calls) == 2:
            raise RuntimeError("storage")
    monkeypatch.setattr(people_actions.photos, "delete", fails_second_time)
    res = TestClient(app, raise_server_exceptions=False).post(
        "/people/act", data={"action": "exclude", "id": [people["Ann"], people["Ben"], people["Cat"]]})
    assert res.status_code == 500 and len(calls) == 2
    assert all(_flags(conn, people[n]) == (False, False) for n in ("Ann", "Ben", "Cat"))


def test_the_line_only_says_what_is_still_so(conn, people):
    client = _client()
    url = str(_act(client, "track", people["Ann"], people["Ben"]).url)
    _act(client, "untrack", people["Ben"])
    assert "Tracked Ann Example." in _said(client.get(url).text)  # the address opened again later
    _act(client, "untrack", people["Ann"])
    assert _said(client.get(url).text) is None
    assert _said(client.get("/people?done=forget&ids=1").text) is None
    assert _said(client.get("/people?done=merge&ids=999999").text) is None


@pytest.mark.parametrize("back", ["https://example.net/", "//example.net", "/people/../settings", "next=//example.net"])
def test_an_action_never_leads_to_another_place(conn, people, back):
    res = _client().post("/people/act", data={"action": "track", "id": people["Ann"], "back": back}, follow_redirects=False)
    to = urlsplit(res.headers["location"])
    assert (to.scheme, to.netloc, to.path) == ("", "", "/people") and "example.net" not in to.query


def test_you_come_back_to_the_list_as_it_was(conn, people):
    client = _client()
    page = client.get("/people?q=example&who=direct&sort=name&page=1").text
    back = unescape(re.search(r'name="back" value="([^"]*)"', page.split('id="pickbar"')[1]).group(1))
    assert parse_qs(back) == {"q": ["example"], "who": ["direct"], "sort": ["name"]}
    res = _act(client, "track", people["Ann"], back=back)
    assert res.url.path == "/people" and {"q": "example", "who": "direct", "sort": "name"}.items() <= dict(res.url.params).items()
    assert back in unescape(res.text.split('action="/people/undo"')[1].split("</form>")[0])


# ---------------------------------------------------------------- one person's own page

def test_a_persons_page_shows_the_state_apart_from_the_button(conn, people):
    client = _client()
    head = lambda text: text.split('<header class="masthead"')[1].split("</header>")[0]  # noqa: E731
    pid = people["Ann"]
    page = head(client.get(f"/people/{pid}").text)
    assert ">Track</button>" in page and ">Keep out</button>" in page and "Tracked" not in page and "danger" not in page
    res = _act(client, "track", pid, back=str(pid))
    assert res.url.path == f"/people/{pid}" and _said(res.text).startswith("Tracked Ann Example. Summaries of your")
    page = head(res.text)
    assert '<span class="tag agree">Tracked</span>' in page and ">Stop tracking</button>" in page
    assert ">Tracked</button>" not in page and "Not tracked yet." not in res.text
    res = _act(client, "exclude", pid, back=str(pid))
    page = head(res.text)
    assert '<span class="tag">Kept out</span>' in page and re.findall(r"<button[^>]*>([^<]+)<", page) == ["Include again"]
    res = _undo(client, res.text)  # back on their page, tracked as before
    assert res.url.path == f"/people/{pid}" and ">Stop tracking</button>" in res.text


# ---------------------------------------------------------------- merging

def _confirm(client, *ids, **more):
    return client.get("/people/merge", params={"id": list(ids), **more})


def _merge_form(page):
    form = page.split('<form method="post" action="/people/merge"')[1].split("</form>")[0]
    data = {}
    for name, value in re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form):
        data.setdefault(name, []).append(unescape(value))
    return form, data


def test_merge_asks_first_and_says_who_goes_and_what_stays(conn, people):
    three = [people[n] for n in ("Ann", "Ben", "Cat")]
    page = _confirm(_client(), *three, back="q=example").text
    flat = " ".join(re.sub(r"<[^>]+>", " ", page).split())
    assert "Merge 3 people into Ann Example?" in flat and "The 3 become one person." in flat and "This can't be undone: the way back is a backup from before." in flat
    assert "Kept: Ann Example :" in flat and flat.count("Merged in and then deleted:") == 2
    assert "messages, chats, group memberships, conversation summaries and life events move to the kept person" in flat
    form, data = _merge_form(page)
    assert '<button class="danger">Merge into one person</button> <a href="/people?q=example">Cancel</a>' in form
    assert data == {"id": [str(p) for p in three], "keep": [str(three[0])], "back": ["q=example"]}
    assert re.findall(r'type="radio" name="name" value="([^"]+)"( checked)?', form) == [
        ("Ann Example", " checked"), ("Ben Example", ""), ("Cat Example", "")]
    assert conn.execute("SELECT count(*) FROM persons WHERE id = ANY(%s)", (three,)).fetchone()[0] == 3  # not yet


def test_three_people_become_one(conn, people, monkeypatch):
    from tealeaves.api.pages import people as web
    forgotten = []

    def forget_series(c, pid):
        forgotten.append(pid)
        raise OSError("metrics are down")  # said in the log; the merge stands
    monkeypatch.setattr(web.push, "forget_person", forget_series)
    client = _client()
    three = [people[n] for n in ("Ann", "Ben", "Cat")]
    messages = conn.execute("SELECT count(*) FROM messages WHERE sender_person_id = ANY(%s)", (three,)).fetchone()[0]
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (people["Cat"],))
    conn.commit()
    _, data = _merge_form(_confirm(client, *three, back="sort=name").text)
    res = client.post("/people/merge", data={**data, "name": "Ben Example"})
    assert _said(res.text) == "Merged into Ben Example. Figures are counted again." and "data-acted" in res.text
    assert res.url.path == "/people" and "sort=name" in str(res.url)
    rows = conn.execute("SELECT id, display_name, nicknames, tracked FROM persons WHERE id = ANY(%s)", (three,)).fetchall()
    assert rows == [(people["Ann"], "Ben Example", ["Ann Example", "Cat Example"], True)]
    assert conn.execute("SELECT count(*) FROM messages WHERE sender_person_id = %s", (people["Ann"],)).fetchone()[0] == messages
    assert conn.execute("SELECT count(*) FROM chats WHERE counterpart_person_id = %s", (people["Ann"],)).fetchone()[0] == 3
    assert forgotten == [people["Ben"], people["Cat"]]


def test_pressing_merge_twice_merges_once(conn, people):
    client = _client()
    _, data = _merge_form(_confirm(client, people["Ann"], people["Ben"]).text)
    client.post("/people/merge", data=data)
    again = client.post("/people/merge", data=data)
    assert _said(again.text) == "Nothing was merged. Merging takes at least two people who are still here."
    assert _flags(conn, people["Ann"]) and _flags(conn, people["Cat"])


def test_a_merge_stops_when_someone_changed_after_the_page_opened(conn, people):
    client = _client()
    three = [people[n] for n in ("Ann", "Ben", "Cat")]
    _, data = _merge_form(_confirm(client, *three).text)
    # an import finds Ben's Telegram id: Ben would stay now, not Ann, so the page showed the wrong thing
    conn.execute("UPDATE handles SET platform_user_id = 'name:' || person_id WHERE person_id = ANY(%s)",
                 ([people["Ann"], people["Cat"]],))
    conn.commit()
    res = client.post("/people/merge", data=data)
    flat = " ".join(unescape(re.sub(r"<[^>]+>", " ", res.text)).split())
    assert "Nothing was merged: something about these people changed" in flat and "Merge 3 people into Ben Example?" in flat
    # and one of them is gone: those left can still be merged, and the page says one is left out
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (people["Cat"],))
    conn.commit()
    res = client.post("/people/merge", data={**data, "keep": people["Ben"]})
    flat = " ".join(unescape(re.sub(r"<[^>]+>", " ", res.text)).split())
    assert "1 of the people you selected is no longer here, so that one is left out." in flat
    assert "Merge Ann Example into Ben Example?" in flat and "The two become one person." in flat
    res = client.post("/people/merge", data={"id": [people["Ann"], people["Ben"]], "keep": people["Ben"], "name": "Someone"})
    assert "Nothing was merged: something" in unescape(res.text)  # a name that is neither of theirs
    assert conn.execute("SELECT count(*) FROM persons WHERE id = ANY(%s)", (three,)).fetchone()[0] == 3


def test_merging_with_someone_kept_out_says_the_result_is(conn, people):
    client = _client()
    _act(client, "exclude", people["Cat"])
    page = " ".join(_confirm(client, *[people[n] for n in ("Ann", "Ben", "Cat")]).text.split())
    assert "The merged person stays kept out, because at least one of them is." in page


def test_one_person_cant_be_merged(conn, people):
    from tealeaves import people_merge
    for ids in ([people["Ann"]], [people["Ann"], people["Ann"]], [people["Ann"], 999999], []):
        res = _confirm(_client(), *ids)
        assert _said(res.text) == "Nothing was merged. Merging takes at least two people who are still here."
    with pytest.raises(ValueError):
        people_merge.merge_all(conn, [people["Ann"]], people["Ann"])


# ---------------------------------------------------------------- the tracked people at the top

def test_the_four_that_changed_most_lead_and_say_why(conn, people):
    from tealeaves.api import overview
    now = datetime.now(timezone.utc)
    ids = list(people.values())[:5]
    conn.execute("UPDATE persons SET tracked = true WHERE id = ANY(%s)", (ids,))
    chats = dict(conn.execute("SELECT counterpart_person_id, id FROM chats WHERE kind = 'direct'").fetchall())

    made = iter(range(1, 1000))

    def talks(name, days_ago):
        for d in days_ago:
            at = now - timedelta(days=d)
            conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                                  message_count, gap_hours, content_hash,
                                                  initiator_is_me) VALUES (%s, %s, %s, %s, %s, 1, 3, 'x', true)""",
                         (chats[people[name]], at, at, *[next(made)] * 2))
    conn.execute("DELETE FROM sessions")
    since = now - timedelta(days=7)
    talks("Ann", [8 + i * 3.5 for i in range(24)] + [1, 4])  # 2 a week, and 2 this week: as usual
    talks("Ben", [1 + i * 0.25 for i in range(20)])          # 20 conversations out of nowhere
    talks("Cat", [8 + i * 1.4 for i in range(60)])           # 5 a week, and none this week
    last = {people["Dan"]: now - timedelta(days=3), people["Eve"]: now - timedelta(days=1)}
    order = lambda **kw: [(p["pid"], p["text"]) for p in overview.changed_most(  # noqa: E731
        conn, since, kw.get("quieter", {}), last, kw.get("limit", 4))]
    got = order()
    assert [g[0] for g in got] == [people[n] for n in ("Ben", "Cat", "Ann", "Eve")]
    assert got[0][1].startswith("20 new conversations one to one") and got[1][1].startswith("No conversations one to one")
    assert got[3][1] == "Nothing new."
    # someone much quieter than their own past year comes before all of them, with that as the reason
    assert order(quieter={people["Dan"]: "Quieter than usual: 1 message."}, limit=2) == [
        (people["Dan"], "Quieter than usual: 1 message."), got[0]]
    # a chat that isn't analysed counts in neither column: not in what changed, nor in the number of conversations
    conn.commit()
    ben = lambda: re.search(r">Ben Example</a>.*?</tr>", _client().get("/people").text, re.S)[0]  # noqa: E731
    assert "20 new conversations" in ben() and '<td class="talks">20<' in ben()
    conn.execute("UPDATE chats SET skipped_reason = 'group_too_large' WHERE id = %s", (chats[people["Ben"]],))
    conn.execute("UPDATE persons SET tracked = (id = %s)", (people["Ben"],))
    conn.commit()
    assert "new conversations" not in ben() and '<td class="talks">0<' in ben()


def test_people_reads_your_last_visit_without_starting_one(conn, people):
    from tealeaves import auth
    from tealeaves.api import overview
    auth.ensure_builtin(conn)
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'builtin'").fetchone()[0]
    t0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    assert overview.last_visit(conn, acc, t0) is None and overview.last_visit(conn, None, t0) is None
    overview.visit(conn, acc, t0)
    assert overview.last_visit(conn, acc, t0 + timedelta(days=1)) == t0
    t1 = t0 + timedelta(days=2)
    overview.visit(conn, acc, t1)
    assert overview.last_visit(conn, acc, t1 + timedelta(minutes=5)) == t0  # the visit under way, as the Overview says it
    assert overview.visit(conn, acc, t1 + timedelta(minutes=6)) == t0  # and none was started by asking
