"""The last searches of each account (#295): what is kept, whose they are, what clears them and where they never are. The list under
the box itself is checked in a browser (e2e/search.py). Needs DATABASE_URL (see conftest.py)."""
import html
import logging
import os
import re
import threading
import traceback
from pathlib import Path

import psycopg
import pytest

from tealeaves import auth, chats, db, search, search_history as history
from tealeaves.privacy import forget
from test_search import client, flat, signed_in, talks  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

APP = Path(history.__file__).resolve().parents[1]
LIVE = {"X-Tealeaves-Live": "1"}


class Account:
    """One account at its browser."""

    def __init__(self, conn, signed_in, access="admin"):
        self.web = signed_in(access)
        self.id = conn.execute("SELECT max(id) FROM accounts").fetchone()[0]

    def search(self, q, **more):
        return self.web.post("/search", data={"q": q, "account": self.id, **more})

    def asked(self):
        answer = self.web.get(f"/search/recent?account={self.id}", headers=LIVE)
        assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
        return answer.json()

    @property
    def list(self):
        return self.asked()["searches"]

    def change(self, what, **data):
        return self.web.post(f"/search/recent/{what}", data={"account": self.id, **data}, headers=LIVE)


@pytest.fixture()
def own(conn, signed_in):  # noqa: F811
    return Account(conn, signed_in)


@pytest.fixture()
def reader(conn, signed_in):  # noqa: F811
    return Account(conn, signed_in, "user")


def rows(conn) -> int:
    conn.rollback()
    return conn.execute("SELECT count(*) FROM recent_searches").fetchone()[0]


# ---------------------------------------------------------------- what is kept

def test_the_newest_ten_are_kept(own, conn):
    for n in range(12):
        own.search(f"kayak {n}")
    assert own.list == [f"kayak {n}" for n in range(11, 1, -1)] and rows(conn) == 10


def test_the_same_words_are_one_search(own):
    for typed in ("Red Boat", "zoë", "  red   BOAT ", "ZOE\u0308", '"red boat"', "red\nboat"):
        own.search(typed)
    assert own.list == ["red boat", '"red boat"', "ZOE\u0308"]


def test_only_a_search_that_was_sent_and_made_is_kept(own, monkeypatch):
    own.search("?! …")  # no word in it
    own.search("")
    own.web.get("/search?q=kayak")
    own.search("kayak", again="1")  # search.js, after Back
    own.web.post("/search", data={"q": "a page from before the update"})
    assert own.list == []
    for _ in range(search.AT_ONCE + search.WAITING):
        search._queue.acquire()
    try:
        assert own.search("too busy").status_code == 503
    finally:
        for _ in range(search.AT_ONCE + search.WAITING):
            search._queue.release()
    assert own.list == []
    monkeypatch.setattr(search, "SECONDS", 0)  # one that was stopped may be tried again with fewer words
    assert own.search("took too long").status_code == 503 and own.list == ["took too long"]


def test_a_long_or_odd_one_is_kept_as_one_line(own):
    own.search("kayak\x00 \x1b[1m" + "é" * 400)
    kept, = own.list
    assert len(kept) <= search.LONGEST and kept.startswith("kayak [1mé") and kept.isprintable()
    own.search("<b>'; DROP TABLE accounts; --")
    assert own.list[0] == "<b>'; DROP TABLE accounts; --"


def test_two_at_once_make_no_eleventh(own, conn):
    def one(n):
        with db.tx() as c:
            assert history.may_keep(c)
            history.keep(c, own.id, f"kayak {n}")
    threads = [threading.Thread(target=one, args=(n,)) for n in range(20)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert rows(conn) == 10


# ---------------------------------------------------------------- whose it is

def test_nobody_sees_anothers(own, reader):
    own.search("harpsichord")
    reader.search("trombone")
    assert own.list == ["harpsichord"] and reader.list == ["trombone"]
    for a, theirs in ((own, "trombone"), (reader, "harpsichord")):
        for page in ("/", "/search", "/search?recent=1", "/settings/account", "/settings/signin", "/status"):
            assert theirs not in a.web.get(page).text, page
    # A list goes to the page of its own account only, also when another one signed in since in the same browser
    assert own.web.get(f"/search/recent?account={reader.id}").status_code == 409
    assert own.web.get("/search/recent").status_code == 409
    for what in ("remove", "clear", "keep"):
        answer = own.web.post(f"/search/recent/{what}", data={"account": reader.id, "q": "trombone"}, headers=LIVE)
        assert answer.status_code == 409 and not answer.content, what
        plain = own.web.post(f"/search/recent/{what}", data={"account": reader.id, "q": "harpsichord"}, follow_redirects=False)
        assert plain.headers["location"] == "/search"
    own.web.post("/search", data={"q": "typed on the other one's page", "account": reader.id})
    assert own.list == ["harpsichord"] and reader.list == ["trombone"]


def test_a_read_only_account_changes_its_own_and_nothing_else(own, reader, conn):
    own.search("harpsichord")
    for typed in ("one", "two", "three"):
        reader.search(typed)
    assert reader.change("remove", q="TWO").json()["searches"] == ["three", "one"]
    assert reader.change("clear").json() == {"kept": True, "searches": [], "demo": ""}
    assert reader.change("keep").json()["kept"] is False and own.asked() == {"kept": True, "searches": ["harpsichord"], "demo": ""}
    assert reader.web.post("/search/recent/other", data={"account": reader.id}).status_code == 403
    assert reader.web.post("/settings/account", data={}).status_code == 403


def test_who_is_not_signed_in_gets_nothing(own):
    own.search("harpsichord")
    own.web.cookies.clear()
    assert own.web.get(f"/search/recent?account={own.id}", headers=LIVE).status_code == 401
    assert own.change("clear").status_code == 401


def test_another_site_cannot_change_it(own):
    own.search("harpsichord")
    for what in ("remove", "clear", "keep"):
        answer = own.web.post(f"/search/recent/{what}", data={"account": own.id, "q": "harpsichord"}, headers={"Origin": "https://elsewhere.example"})
        assert answer.status_code == 403
    assert own.list == ["harpsichord"]


# ---------------------------------------------------------------- what takes it away

def test_off_keeps_nothing_and_clears_the_list(own, reader, conn):
    own.search("harpsichord")
    reader.search("trombone")
    assert own.change("keep").json() == {"kept": False, "searches": [], "demo": ""}
    own.search("kayak")
    assert own.list == [] and rows(conn) == 1 and reader.list == ["trombone"]
    assert own.change("keep", on="1").json()["kept"] is True
    own.search("kayak")
    assert own.list == ["kayak"]


def test_forgetting_and_deleting_clear_every_list(own, reader, talks, conn):  # noqa: F811
    def both():
        own.search("harpsichord"), reader.search("trombone")
        assert rows(conn) == 2
    both()
    forget.forget(conn, talks.ada)
    assert rows(conn) == 2  # it was taken back, and the searches with it
    forget.forget(conn, talks.ada)
    conn.commit()
    assert rows(conn) == 0
    both()
    chats.delete(conn, talks.with_ben)
    conn.commit()
    assert rows(conn) == 0
    both()
    own.web.post(f"/chats/{talks.group}/delete", data={"confirm": conn.execute("SELECT title FROM chats WHERE id = %s", (talks.group,)).fetchone()[0]
                                                        or "delete"})
    assert rows(conn) == 0


def test_keeping_someone_out_clears_nothing(own, talks, conn):  # noqa: F811
    own.search("harpsichord")
    own.web.post(f"/people/{talks.ada}/flags", data={"action": "exclude"})
    assert rows(conn) == 1


def test_a_search_during_a_forget_leaves_nothing(own, talks, conn):  # noqa: F811
    """One that began before is waited for and cleared; one that begins meanwhile isn't kept."""
    with db.connect() as searching:
        assert history.may_keep(searching)
        history.keep(searching, own.id, "Ada Example")
        done = threading.Event()

        def forgets():
            with db.tx() as c:
                forget.forget(c, talks.ada)
            done.set()
        t = threading.Thread(target=forgets)
        t.start()
        assert not done.wait(0.7)
        searching.commit()
        t.join()
    assert rows(conn) == 0
    with db.connect() as forgetting:
        forget.forget(forgetting, talks.ben)
        assert own.search("Ben Example").status_code == 200
        forgetting.commit()
    assert rows(conn) == 0
    own.search("kayak")
    assert own.list == ["kayak"]


def test_forgetting_someone_without_a_chat_of_their_own_clears_every_list(own, reader, talks, conn):  # noqa: F811
    alone = conn.execute("INSERT INTO persons (display_name) VALUES ('Example Alone') RETURNING id").fetchone()[0]
    conn.commit()
    own.search("Example Alone"), reader.search("trombone")
    assert rows(conn) == 2
    forget.forget(conn, alone)
    conn.commit()
    assert rows(conn) == 0


def session(conn, account: int) -> None:
    conn.execute("INSERT INTO auth_sessions (token_hash, account_id, expires_at) VALUES (uuid_send(gen_random_uuid()), %s, now() + interval '1 day')", (account,))


def waits(first, then) -> bool:
    """Whether the second transaction waits for the first one, which is committed after a moment. Both are done at the end."""
    done = threading.Event()

    def second():
        with db.tx() as c:
            then(c)
        done.set()
    with db.connect() as c:
        first(c)
        t = threading.Thread(target=second)
        t.start()
        waited = not done.wait(0.7)
        c.commit()
        t.join()
    return waited


def test_a_search_during_the_switch_leaves_nothing(own, conn):
    assert waits(lambda c: history.switch(c, own.id, False), lambda c: history.keep(c, own.id, "harpsichord"))
    assert rows(conn) == 0


@pytest.mark.parametrize("provider", ["builtin", "oidc"])
def test_a_search_while_its_way_to_sign_in_is_turned_off_leaves_nothing(conn, provider):
    """The account is still an admin then, so that it can come back with its sign-in."""
    ids = {}
    for p in ("builtin", "oidc"):
        ids[p] = conn.execute("""INSERT INTO accounts (provider, subject, username, access) VALUES (%s, 'x', 'x', 'admin')
                                 ON CONFLICT (provider, subject) DO UPDATE SET access = 'admin' RETURNING id""", (p,)).fetchone()[0]
    who = ids[provider]

    def off(c):
        if provider == "builtin":
            auth.set_builtin(c, False)
        else:
            auth.save_oidc(c, enabled=False, issuer="", client_id="", allow_kind="group", allow_value="")

    def keep(c):
        history.keep(c, who, "harpsichord")
    for first, then in ((keep, off), (off, keep)):
        session(conn, who)
        conn.commit()
        assert waits(first, then)
        assert rows(conn) == 0


def test_an_account_that_cannot_sign_in_any_more_has_no_list(conn):
    def someone(provider="oidc"):
        conn.execute("INSERT INTO auth_config (id) VALUES (1) ON CONFLICT DO NOTHING")
        who = conn.execute("""INSERT INTO accounts (provider, subject, username, access) VALUES (%s, 'x', 'x', 'admin')
                              ON CONFLICT (provider, subject) DO UPDATE SET access = 'admin' RETURNING id""", (provider,)).fetchone()[0]
        session(conn, who)
        history.keep(conn, who, "harpsichord")
        assert history.recent(conn, who) == ["harpsichord"]
        return who
    other = conn.execute("INSERT INTO accounts (provider, subject, username, access) VALUES ('oidc', 'y', 'y', 'admin') RETURNING id").fetchone()[0]
    session(conn, other)
    history.keep(conn, other, "trombone")
    for goes in (lambda who: auth.decide(conn, who, "turned_away"), lambda who: auth.oidc_account(conn, "x", "x", "turned_away"),
                 lambda who: auth.turn_away_subject(conn, "x"), lambda who: conn.execute("DELETE FROM accounts WHERE id = %s", (who,))):
        who = someone()
        goes(who)
        assert history.recent(conn, who) == [] and history.recent(conn, other) == ["trombone"]
        history.keep(conn, who, "from a page that was still open")
        assert history.recent(conn, who) == []
    who = someone("builtin")
    auth.set_builtin(conn, False)
    assert history.recent(conn, who) == [] and history.recent(conn, other) == ["trombone"]
    auth.save_oidc(conn, enabled=False, issuer="", client_id="", allow_kind="group", allow_value="")
    assert history.recent(conn, other) == []


# ---------------------------------------------------------------- where it never is

def test_it_is_in_no_address_log_error_or_page(own, monkeypatch, caplog):
    secret = "zanzibarian"
    caplog.set_level(logging.DEBUG)
    answers = [own.search(secret), own.change("remove", q="nothing like it"), own.web.get(f"/search/recent?account={own.id}")]
    assert not [a for r in answers for a in (str(r.url), *map(str, r.headers.values())) if secret in a]
    assert not any(secret in own.web.get(path).text for path in ("/", "/search", "/settings/account", "/status"))
    assert own.list == [secret]
    plain = own.web.post("/search/recent/remove", data={"account": own.id, "q": secret}, follow_redirects=False)
    assert plain.headers["location"] == "/search?recent=1#recent"
    real = history.remove

    def broken(conn, *a):
        real(conn, *a)
        conn.execute("SELECT 1 / (SELECT count(*) FROM recent_searches WHERE typed = %s AND false)", (secret,))
    monkeypatch.setattr(history, "remove", broken)
    with pytest.raises(psycopg.errors.DivisionByZero) as failed:  # which the server logs
        own.search(secret)
    said = "".join(traceback.format_exception(failed.value)) + "\n".join(logging.Formatter().format(r) for r in caplog.records)
    assert "division by zero" in said and secret not in said


def test_the_database_shows_it_to_nobody_else(own, conn):
    own.search("harpsichord")
    conn.rollback()
    conn.execute("SET LOCAL ROLE grafana_ro")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT count(*) FROM public.recent_searches")
    conn.rollback()
    conn.execute("ANALYZE recent_searches")
    assert not conn.execute("SELECT 1 FROM pg_stats WHERE tablename = 'recent_searches' AND attname = 'typed'").fetchone()
    for f in [*(APP / "tealeaves" / "mcp_server").glob("*.py"), *(APP / "tealeaves" / "metrics").glob("*.py"), *(APP / "grafana").rglob("*.json"),
              *(APP / "tealeaves" / "notebooks").glob("*.py")]:
        assert "recent_searches" not in f.read_text() and "search_history" not in f.read_text(), f.name


def test_a_role_with_every_new_table_has_not_this_one(conn):
    """A role that the owner gave each new table to, as some do for their own tools."""
    sql = (APP / "tealeaves/migrations/068_recent_searches.sql").read_text()
    conn.execute("CREATE ROLE tl_recent_test")
    try:
        conn.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO tl_recent_test, PUBLIC")
        conn.execute("DROP TABLE recent_searches")
        conn.execute("ALTER TABLE accounts DROP COLUMN keep_searches")
        conn.execute(sql)
        for role in ("tl_recent_test", "grafana_ro"):
            assert not conn.execute("SELECT has_table_privilege(%s, 'recent_searches', 'SELECT')", (role,)).fetchone()[0]
    finally:
        conn.rollback()


def test_the_backup_leaves_it_out():
    sh = (APP / "postgres" / "backup.sh").read_text()
    assert "recent_searches" in re.search(r"^LEFT_OUT=\((.*?)\)", sh, re.M)[1].split()


# ---------------------------------------------------------------- the pages

def test_a_page_has_the_box_but_not_the_list(own, talks):  # noqa: F811
    own.search("harpsichord")
    for path in ("/", "/search", f"/people/{talks.ada}"):
        page = own.web.get(path).text
        assert "harpsichord" not in page and f'<input type="hidden" name="account" value="{own.id}">' in page and "recent.js" in page, path
    assert '<noscript><p><a href="/search?recent=1#recent">' in own.web.get("/search").text


def test_without_javascript_they_are_ordinary_forms(own):
    def page():
        text = own.web.get("/search?recent=1")
        assert text.headers["cache-control"] == "no-store"
        return text.text.split('<section id="recent"')[1].split("</section>")[0]

    def press(button, **also):
        form = next(f for f in re.findall(r"<form.*?</form>", page(), re.S) if button in f)
        data = {k: html.unescape(v) for k, v in re.findall(r'name="(\w+)" value="([^"]*)"', form)}
        return own.web.post(re.search('action="([^"]+)"', form)[1], data=data)
    assert "None yet." in page() and "Clear all" not in page()
    own.search('the "red" <b>boat</b>')
    own.search("kayak")
    assert "&lt;b&gt;boat" in page()
    press(">kayak</button>")
    assert own.list == ["kayak", 'the "red" <b>boat</b>']
    back = press("Remove<span class=\"visually-hidden\"> the &#34;red")
    assert own.list == ["kayak"] and "Recent searches" in back.text
    press("Clear all")
    assert own.list == []
    press("Stop keeping my searches")
    assert "Your searches aren't kept." in html.unescape(page())
    press("Keep my searches")
    assert own.asked()["kept"] is True


def test_a_read_only_account_finds_the_switch_on_the_search_page(own, reader, conn):
    """It can't open Settings, and the box opens nothing while nothing is kept."""
    form = lambda page: re.search(r'<form id="keep-again"[^>]*>', page)  # noqa: E731
    assert " hidden" in form(reader.web.get("/search").text)[0]
    own.change("keep"), reader.change("keep")
    assert form(own.web.get("/search").text) is None
    for page in (reader.web.get("/search"), reader.search("kayak")):
        assert " hidden" not in form(page.text)[0]
    assert form(reader.web.get("/").text) is None and form(reader.web.get("/search?recent=1").text) is None
    on = reader.web.post("/search/recent/keep", data={"account": reader.id, "on": "1", "page": "search"}, follow_redirects=False)
    assert on.headers["location"] == "/search" and reader.asked()["kept"] and not own.asked()["kept"]


def test_the_switch_in_settings(own, conn):
    own.search("harpsichord")
    page = own.web.get("/settings/account").text
    box = re.search(r'<input[^>]*form="keep-searches"[^>]*>', page)[0]
    assert " checked" in box and 'role="switch"' in box and "Your last 10, shown under the search box. Off deletes them." in page
    assert page.index('id="keep-searches"') > page.index("savebar")  # not a form within the section's
    off = own.web.post("/search/recent/keep", data={"account": own.id, "page": "settings"}, follow_redirects=False)
    assert off.headers["location"] == "/settings/account#searches" and rows(conn) == 0
    assert " checked" not in re.search(r'<input[^>]*form="keep-searches"[^>]*>', own.web.get("/settings/account").text)[0]


def test_what_goes_is_said_before(own, talks):  # noqa: F811
    for path in (f"/people/{talks.ada}", f"/chats/{talks.with_ada}/delete"):
        removes = re.search(r'data-key="removes">(.*?)</ul>', own.web.get(path).text, re.S)[1]
        assert "The recent searches of every account" in removes, path


def test_the_demo_keeps_nothing_and_shows_examples(own, conn, monkeypatch):
    own.search("harpsichord")
    own.change("clear")
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    own.search("something a visitor typed")
    shown = own.asked()
    assert shown["searches"] == list(history.EXAMPLES) and len(shown["searches"]) == 3 and "keeps no searches" in shown["demo"]
    for what in ("remove", "clear", "keep"):
        assert own.change(what, q=history.EXAMPLES[0]).status_code == 403
    page = own.web.get("/search?recent=1").text
    assert history.EXAMPLES[0] in page and "Remove<" not in page and "Stop keeping" not in page
    assert " disabled" in re.search(r'<input[^>]*form="keep-searches"[^>]*>', own.web.get("/settings/account").text)[0]
    assert rows(conn) == 0 and history.kept(conn, own.id)


def test_each_example_finds_something_in_the_demo(seeded, conn):
    for typed in history.EXAMPLES:
        assert any(c.fits for c in search.find(search.PAGE, conn, typed)["others"].conversations), typed
