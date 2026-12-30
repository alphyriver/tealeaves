"""One footer for every list that can grow (#600): 20 rows at first, 50 or 100 when the account chose that, page numbers, and
the same rows again after Back, a shared link, a form or another choice."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_chat_conversations import _chat
from test_overview import _client
from test_run_pins import _run, needs_db

API = Path(__file__).resolve().parents[1] / "tealeaves" / "api"
T0 = datetime(2026, 3, 1, 10, tzinfo=timezone.utc)


# ---------------------------------------------------------------- one of each list, with n rows that share all they can be sorted by

def _fill(conn, query: str, n: int) -> None:
    """The query once for each row, with its number as %(i)s."""
    conn.cursor().executemany(query, [{"i": i, "at": T0} for i in range(n)])


def _persons(conn, n: int, *set_) -> list[int]:
    """People of one name, each with one message on one day."""
    ids = [r[0] for r in conn.execute("INSERT INTO persons (display_name) SELECT 'Twin' FROM generate_series(1, %s) RETURNING id",
                                      (n,)).fetchall()]
    for column in set_:
        conn.execute(f"UPDATE persons SET {column} = true WHERE id = ANY(%s)", (ids,))
    conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id)
                    SELECT 'telegram', id::text, 'direct', 'Twin', id FROM unnest(%s::bigint[]) id""", (ids,))
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                    SELECT id, '1', counterpart_person_id, false, %s, 'made up' FROM chats WHERE counterpart_person_id = ANY(%s)""",
                 (T0, ids))
    return ids


def _everyone(conn, n):
    _persons(conn, n)
    return "/people"


def _tracked(conn, n):
    _persons(conn, n, "tracked")
    return "/people?tracked=all"


def _kept_out(conn, n):
    _persons(conn, n, "excluded")
    return "/people?who=excluded"


def _merge(conn, n):
    one = conn.execute("SELECT min(id) FROM persons").fetchone()[0] or _persons(conn, 1)[0]
    _persons(conn, n)
    return f"/people/{one}/merge"


def _chats(conn, n):
    _persons(conn, n)
    return "/chats"


def _people_out(conn, n):
    conn.execute("INSERT INTO persons (display_name, excluded) SELECT 'Twin', true FROM generate_series(1, %s)", (n,))
    _persons(conn, 1)  # without a chat, Chats has no lists yet
    return "/chats?show=out"


def _conversations(conn, n):
    return f"/chats/{_chat(conn, n=n)[0]}"


def _imports(conn, n):
    _fill(conn, "INSERT INTO imports (platform, source, status, started_at) VALUES ('telegram', 'api', 'done', %(at)s)", n)
    return "/import/history"


def _same_name(conn, n):
    from tealeaves.importers.common import ImportStats, finish_import, start_import
    new = {r[0] for r in conn.execute("""INSERT INTO persons (display_name) SELECT 'Twin ' || i FROM generate_series(1, %s) i,
                                         generate_series(1, 2) RETURNING id""", (n,)).fetchall()}
    iid = start_import(conn, "telegram", "desktop_json", "x.json", "h")
    finish_import(conn, iid, ImportStats(messages_new=1, new_people=new), "done")
    return f"/import/history/{iid}/names"


def _runs(conn, n):
    for _ in range(n):
        _run(conn)
    return "/runs"


def _sent(conn, n):
    _fill(conn, """INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, what, size_bytes, at)
                   VALUES ('outside', 'topics', 'h', 10, 'Send no ' || %(i)s::text, 300, %(at)s)""", n)
    return "/requests/sent"


def _calls(conn, n):
    _fill(conn, """INSERT INTO mcp_calls (tool, status, detail, at) VALUES ('get_person', 'refused', 'call no ' || %(i)s::text, %(at)s)""", n)
    return "/apps/calls"


def _questions(conn, n):
    from tealeaves import ask
    for i in range(n):
        ask.ask(conn, f"question {i}?")
    return "/ask/all"


def _style(conn, n):
    for pid in _persons(conn, n):
        conn.execute("""INSERT INTO metric_rollups (scope, person_id, metric, period, period_start, value)
                        VALUES ('self_by_person', %s, 'messages_sent', 'all', '1970-01-01', 9)""", (pid,))
    return "/you/style"


def _loops(conn, n):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Kit') RETURNING id").fetchone()[0]
    _fill(conn, f"""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload) VALUES ('open_loop',
                    'loop' || %(i)s::text, {pid}, 'local', 'local-reader', 'v1',
                    jsonb_build_object('text', 'Send thing ' || %(i)s::text, 'owner', 'me'))""", n)
    return "/you/follow-ups"


def _entries(conn, n):
    _fill(conn, "INSERT INTO analysis_log (question, expectation, created_at) VALUES ('Q?', 'E.', %(at)s)", n)
    return "/findings"


def _waiting(conn, n):
    _fill(conn, "INSERT INTO outbound_pending (job_type, destination, payload, replacements) VALUES ('topics', 'outside', '{}', '[]')", n)
    return "/requests"


# {list: (what fills it, what tells its rows apart, the parameter with its page)}
LISTS = {
    "everyone": (_everyone, r'<td class="name">.*?href="/people/(\d+)"', "page"),
    "tracked": (_tracked, r'class="who" href="/people/(\d+)"', "tracked_page"),
    "kept out": (_kept_out, r'<td class="name">.*?href="/people/(\d+)"', "page"),
    "merge": (_merge, r'href="/people/\d+/merge/(\d+)"', "page"),
    "chats": (_chats, r'<tr id="(c\d+)">', "page"),
    "people kept out": (_people_out, r'action="/chats/people/(\d+)/include"', "people_page"),
    "conversations": (_conversations, r'href="/conversations/(\d+)"', "page"),
    "imports": (_imports, r'data-import="(\d+)"', "page"),
    "same name": (_same_name, r'<td class="lead">(Twin \d+)</td>', "page"),
    "runs": (_runs, r'data-run="(\d+)"', "page"),
    "sent": (_sent, r"Send no (\d+)", "page"),
    "calls": (_calls, r"call no (\d+)", "page"),
    "questions": (_questions, r">question (\d+)\?</a>", "page"),
    "style": (_style, r'<td class="name"><a href="/people/(\d+)"', "page"),
    "follow-ups": (_loops, r"Send thing (\d+)", "page"),
    "findings": (_entries, r'data-entry="(\d+)"', "page"),
    "waiting": (_waiting, r'name="approve" value="(\d+)"', "page"),
}
every_list = pytest.mark.parametrize("name", LISTS)


def _with(url: str, **params) -> str:
    return url + "".join(f"{'&' if '?' in url or i else '?'}{k}={v}" for i, (k, v) in enumerate(params.items()))


class Page:
    """A list's page as someone sees it: its rows, what its footer says, and where that leads."""

    def __init__(self, name: str, url: str, client=None):
        r = (client or _client()).get(url)
        assert r.status_code == 200, (url, r.text[:200])
        _fill_, row, key = LISTS[name]
        self.rows = re.findall(row, r.text, re.S)
        navs = re.findall(r'<nav class="pg" aria-label="([^"]+)">(.*?)</nav>', r.text, re.S)
        own = [body for label, body in navs if (label == "Pages of the people kept out") == (key == "people_page")]
        self.footer = own[0] if own else ""
        self.links = {re.sub(r"<[^>]+>", "", t): html.unescape(h)
                      for h, t in re.findall(r'<a (?:class="mid" )?href="([^"]+)"[^>]*>(.*?)</a>', self.footer)}
        self.says = (re.findall(r"Showing ([\d,]+ to [\d,]+ of [\d,]+)", self.footer) or [""])[0]
        self.now = re.findall(r'aria-current="page">(\d+)</a>', self.footer)
        self.size = re.findall(r'value="(\d+)" aria-current="true"', self.footer)
        self.back = html.unescape((re.findall(r'name="back" value="([^"]*)"', self.footer) or [""])[0])
        self.text = r.text


@pytest.fixture()
def account(conn, monkeypatch):
    """Sign in as an account of its own: account("ana") is the client of that one, with the rows it chose."""
    from conftest import SIGNED_IN
    from tealeaves.api import signin

    def sign_in(who: str = "ana"):
        aid = conn.execute("""INSERT INTO accounts (provider, subject, username, access) VALUES ('oidc', %s, %s, 'admin')
                              ON CONFLICT (provider, subject) DO UPDATE SET username = excluded.username RETURNING id""",
                           (who, who)).fetchone()[0]
        conn.commit()

        def lookup(_token):
            rows = conn.execute("SELECT list_rows FROM accounts WHERE id = %s", (aid,)).fetchone()[0]
            conn.commit()
            return {**SIGNED_IN, "id": aid, "rows": rows}, False
        monkeypatch.setattr(signin, "lookup", lookup)
        return _client()
    return sign_in


def _choose(client, page: Page, rows: int) -> str:
    r = client.post("/rows", data={"back": page.back, "rows": str(rows)}, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


# ---------------------------------------------------------------- the edges, on every list

@needs_db
@every_list
def test_the_footer_comes_with_the_21st_row(conn, name):
    fill, _row, key = LISTS[name]
    url = fill(conn, 0) if name != "conversations" else None
    if url:
        conn.commit()
        page = Page(name, url)
        assert (page.rows, page.footer) == ([], "")
        assert Page(name, _with(url, **{key: 3})).rows == []
    url = fill(conn, 20)
    conn.commit()
    page = Page(name, url)
    assert len(page.rows) == 20 and page.footer == ""
    _one_more(conn, name, fill)
    page = Page(name, url if name != "conversations" else (url := fill(conn, 21)))
    first = page.rows
    assert len(first) == 20 and page.says == "1 to 20 of 21" and page.now == ["1"] and page.size == ["20"]
    assert list(page.links) == ["1", "2", "Next"] and page.links["Next"] == page.links["2"]
    last = Page(name, page.links["Next"])
    assert len(last.rows) == 1 and last.says == "21 to 21 of 21" and not set(last.rows) & set(first)
    assert last.links["Previous"] == last.links["1"] and Page(name, last.links["Previous"]).rows == first
    # past the end is the last page; what isn't a page or a choice counts as not given
    assert Page(name, _with(url, **{key: 99})).rows == Page(name, _with(url, **{key: "9" * 18})).rows == last.rows
    for odd in ({key: 0}, {key: -1}, {key: "abc"}, {key: ""}, {key: "9" * 30}, {"rows": 7}, {"rows": "abc"}, {"rows": 21}):
        assert Page(name, _with(url, **odd)).rows == first, odd


def _one_more(conn, name, fill):
    if name == "conversations":
        conn.execute("DELETE FROM chats")
        conn.execute("DELETE FROM persons")
    elif name == "merge":
        _persons(conn, 1)
    elif name == "same name":  # one import has them all
        report = conn.execute("SELECT report FROM imports ORDER BY id DESC LIMIT 1").fetchone()[0]
        from psycopg.types.json import Jsonb
        report["same_name"].append([r[0] for r in conn.execute(
            "INSERT INTO persons (display_name) VALUES ('Twin 21'), ('Twin 21') RETURNING id").fetchall()])
        conn.execute("UPDATE imports SET report = %s", (Jsonb(report),))
    elif name == "people kept out":
        conn.execute("INSERT INTO persons (display_name, excluded) VALUES ('Twin', true)")
    elif name == "follow-ups":
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload) SELECT 'open_loop', 'more',
                        person_id, 'local', 'local-reader', 'v1', '{"text": "Send thing 20", "owner": "me"}' FROM findings LIMIT 1""")
    elif name in ("sent", "calls"):
        table, col = {"sent": ("outbound_log", "what"), "calls": ("mcp_calls", "detail")}[name]
        cols = {"sent": "destination, purpose, payload_hash, token_count, size_bytes, at", "calls": "tool, status, at"}[name]
        conn.execute(f"INSERT INTO {table} ({cols}, {col}) SELECT {cols}, replace({col}, 'no 0', 'no 20') FROM {table} "
                     f"WHERE {col} LIKE '%%no 0'")
    elif name == "questions":
        from tealeaves import ask
        ask.ask(conn, "question 20?")
    else:
        fill(conn, 1)
    conn.commit()


@needs_db
@every_list
def test_every_row_is_on_one_page(conn, name):
    """At each number of rows, though the rows share a name, a time and a count."""
    url = LISTS[name][0](conn, 105)
    conn.commit()
    for size, pages in ((20, 6), (50, 3), (100, 2)):
        seen, at = [], _with(url, rows=size)
        for n in range(1, pages + 1):
            page = Page(name, at)
            assert page.says == f"{size * (n - 1) + 1} to {min(size * n, 105)} of 105" and page.size == [str(size)]
            seen += page.rows
            at = page.links.get("Next")
        assert at is None and len(seen) == len(set(seen)) == 105, (size, len(seen), len(set(seen)))


@needs_db
@every_list
def test_a_choice_holds_and_keeps_the_place(conn, name, account):
    url = LISTS[name][0](conn, 105)
    ana = account()
    third = Page(name, _with(url, **{LISTS[name][2]: 3}), ana)
    assert third.says == "41 to 60 of 105"
    to = _choose(ana, third, 50)  # the page with the first row that showed
    assert "rows=" not in to and "page=" not in to and urlsplit(to).fragment, to
    first = Page(name, to, ana)
    assert first.says == "1 to 50 of 105" and first.size == ["50"] and third.rows[0] in first.rows
    second = Page(name, first.links["Next"], ana)
    to = _choose(ana, second, 20)
    assert parse_qs(urlsplit(to).query)[LISTS[name][2]] == ["3"] and Page(name, to, ana).rows[10] == second.rows[0]
    # every link leads to the top of the list, which is there
    for link in [*third.links.values(), third.back]:
        assert f'id="{urlsplit(link).fragment}"' in third.text, link


# ---------------------------------------------------------------- the choice

@needs_db
def test_the_choice_is_one_for_every_list_and_each_account_has_its_own(conn, account):
    urls = {name: LISTS[name][0](conn, 60) for name in ("runs", "sent", "findings")}
    ana = account("ana")
    _choose(ana, Page("runs", urls["runs"], ana), 50)
    assert all(len(Page(n, u, ana).rows) == 50 for n, u in urls.items())
    link = Page("runs", urls["runs"], ana).links["2"]
    theirs = Page("runs", link, ana).rows
    ben = account("ben")
    assert len(Page("runs", urls["runs"], ben).rows) == 20
    shared = Page("runs", link, ben)  # the same rows, and nothing is saved
    assert shared.rows == theirs and shared.size == ["50"]
    assert len(Page("runs", shared.links["Previous"], ben).rows) == 50  # so are those before them
    assert len(Page("sent", urls["sent"], ben).rows) == 20
    assert conn.execute("SELECT username, list_rows FROM accounts ORDER BY username").fetchall() == [("ana", 50), ("ben", None)]


@needs_db
def test_a_longer_page_keeps_the_footer_so_the_choice_can_be_changed_back(conn, account):
    url = _runs(conn, 30)
    ana = account()
    to = _choose(ana, Page("runs", url, ana), 100)
    page = Page("runs", to, ana)
    assert len(page.rows) == 30 and page.says == "1 to 30 of 30" and page.links == {} and page.size == ["100"]
    assert len(Page("runs", _choose(ana, page, 20), ana).rows) == 20


@needs_db
@pytest.mark.parametrize("back, to", [
    ("https://elsewhere.example/runs?page=2", "/"), ("//elsewhere.example", "/"), ("", "/"), ("/\\elsewhere.example", "/"),
    ("/runs?show=topics&page=4&rows=20#runs", "/runs?show=topics&page=2&rows=50#runs"),
    ("/runs?page=abc&rows=7", "/runs"), ("/people?q=a%26b&page=3&rows=100", "/people?q=a%26b&page=5&rows=50")])
def test_the_way_back_stays_on_this_site(conn, account, back, to):
    r = account().post("/rows", data={"back": back, "rows": "50"}, follow_redirects=False)
    assert r.headers["location"] == to
    assert conn.execute("SELECT list_rows FROM accounts").fetchone()[0] == 50


@needs_db
def test_only_the_three_numbers_are_saved(conn, account):
    ana = account()
    for odd in ("7", "", "abc", "-20", "9" * 30):
        r = ana.post("/rows", data={"back": "/runs?page=2&rows=50", "rows": odd}, follow_redirects=False)
        assert r.headers["location"] == "/runs?page=2&rows=50"
    assert ana.post("/rows", data={"rows": "50"}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert conn.execute("SELECT list_rows FROM accounts").fetchone()[0] is None
    conn.execute("UPDATE accounts SET list_rows = 7")  # not one of them, as after a version with others
    conn.commit()
    url = _runs(conn, 25)
    conn.commit()
    assert len(Page("runs", url, ana).rows) == 20


# ---------------------------------------------------------------- search, filters and forms

@needs_db
@pytest.mark.parametrize("name, url", [
    ("everyone", "/people?q=twin&who=direct&sort=name"), ("chats", "/chats?q=twin"), ("runs", "/runs?show=topics"),
    ("imports", "/import/history?show=pulls"), ("follow-ups", "/you/follow-ups?show=offered")])
def test_a_search_or_a_filter_works_over_every_row_and_starts_at_the_first_page(conn, name, url):
    LISTS[name][0](conn, 45)
    conn.commit()
    given = parse_qs(urlsplit(url).query)
    page = Page(name, _with(url, page=2))
    assert page.says == "21 to 40 of 45"
    for link in [*page.links.values(), page.back]:
        assert {k: v for k, v in parse_qs(urlsplit(link).query).items() if k not in ("page", "rows")} == given, link
    find = page.text.split('class="showfind')[1].split("\n</div>")[0]
    assert "page=" not in find and 'name="page"' not in find and 'name="rows"' not in find


def _form(page: Page, action: str) -> dict:
    """The hidden fields of the first form that posts there."""
    form = re.search(rf'<form[^>]*action="{action}"[^>]*>(.*?)</form>', page.text, re.S)[1]
    return {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form)}


def _place(location: str) -> dict:
    q = parse_qs(urlsplit(location).query)
    return {k: q[k][0] for k in ("page", "tracked_page", "rows") if k in q}


@needs_db
def test_what_is_done_on_a_page_comes_back_to_it(conn):
    client = _client()

    def after(name, url, to, **data):
        page = Page(name, url)
        to = re.search(rf'action="({to})"', page.text)[1]
        return _place(client.post(to, data=_form(page, to) | data, follow_redirects=False).headers["location"])

    here = {"page": "2", "rows": "20"}
    for name in ("everyone", "runs", "follow-ups", "findings", "waiting"):
        LISTS[name][0](conn, 45)
    cid, kit, sids = _chat(conn, n=1)  # a suggestion is kept with the message it is from
    conn.execute("""UPDATE findings SET session_id = %s, chat_id = %s, person_id = %s, payload = payload || jsonb_build_object('messages',
                    (SELECT jsonb_agg(id) FROM messages WHERE chat_id = %s)) WHERE kind = 'open_loop'""", (sids[0], cid, kit, cid))
    conn.commit()
    pid = Page("everyone", "/people?page=2").rows[0]
    assert after("everyone", "/people?page=2", "/people/act", action="track", id=pid) == here
    assert after("chats", "/chats?page=2", "/chats/pulling", pull="out", id=Page("chats", "/chats?page=2").rows[0]) == here
    conn.execute("UPDATE chats SET kind = 'group', size_confirm_needed = true")
    conn.commit()
    assert after("chats", "/chats?page=2", r"/chats/\d+/confirm-size", members="5") == here
    assert after("runs", "/runs?page=2&rows=20", r"/runs/\d+/pin") == here
    assert after("follow-ups", "/you/follow-ups?page=2", "/follow-ups/decide", state="kept") == here
    assert after("findings", "/findings?page=2", r"/findings/\d+/delete") == here
    assert after("runs", "/findings?page=2", r"/runs/\d+/pin") == here  # the runs under the entries
    assert after("waiting", "/requests?page=2", "/requests/waiting",
                 decline=Page("waiting", "/requests?page=2").rows[0]) == here
    # and through the preview of a request
    page = Page("waiting", "/requests?page=2")
    link = html.unescape(re.search(r'href="(/requests/waiting/[^"]+)"', page.text)[1])
    preview = client.get(link).text
    assert 'href="/requests?page=2&amp;rows=20#waiting"' in preview
    sent = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', preview))
    r = client.post(urlsplit(link).path, data=sent | {"action": "reject"}, follow_redirects=False)
    assert _place(r.headers["location"]) == here
    r = client.get(link, follow_redirects=False)  # it is gone now
    assert "no+longer+waiting" in r.headers["location"] and _place(r.headers["location"]) == here


@needs_db
def test_a_link_to_an_entry_opens_the_page_it_is_on(conn):
    _entries(conn, 45)
    run = _run(conn)
    oldest = conn.execute("SELECT min(id) FROM analysis_log").fetchone()[0]
    conn.execute("UPDATE analysis_log SET run_id = %s WHERE id = %s", (run, oldest))
    conn.commit()
    client = _client()
    link = re.search(r'href="(/findings\?entry=\d+#entry-\d+)"', client.get(f"/runs/{run}").text)[1]
    page = Page("findings", link)
    assert str(oldest) in page.rows and page.says == "41 to 45 of 45"
    assert "entry=" not in page.back and all("entry=" not in link for link in page.links.values())
    r = client.post(f"/findings/{oldest}/finding", data={"finding": "F.", **_form(page, f"/findings/{oldest}/finding")},
                    follow_redirects=False)
    assert Page("findings", r.headers["location"]).rows == page.rows
    assert Page("findings", "/findings?entry=999999&page=2").says == "21 to 40 of 45"  # deleted since


# ---------------------------------------------------------------- the footer itself

def _footer(page: int, pages: int) -> str:
    from tealeaves.api.pages.shared import templates
    p = {"key": "page", "page": page, "pages": pages, "size": 20, "own": 20, "first": 1, "last": 2, "total": pages * 20 + 1}
    return templates.env.from_string('{% from "_pager.html" import pager %}{{ pager("/x", p) }}').render(p=p)


def _numbers(page: int, pages: int, phone: bool) -> str:
    """The pages as they show, with … for a gap."""
    found = re.findall(r'<(?:a|span)(?: class="([^"]+)")?[^>]*>(\d+|…)</', _footer(page, pages))
    return " ".join(f"[{t}]" if t == str(page) else t for c, t in found if c != ("mid" if phone else "gap fold"))


@pytest.mark.parametrize("page, pages, wide, phone", [
    (1, 2, "[1] 2", "[1] 2"), (1, 3, "[1] 2 3", "[1] … 3"), (2, 3, "1 [2] 3", "1 [2] 3"), (3, 3, "1 2 [3]", "1 … [3]"),
    (1, 200, "[1] 2 3 … 200", "[1] … 200"), (4, 7, "1 2 3 [4] 5 6 7", "1 … [4] … 7"),
    (5, 9, "1 … 3 4 [5] 6 7 … 9", "1 … [5] … 9"), (4, 8, "1 2 3 [4] 5 6 … 8", "1 … [4] … 8"),
    (199, 200, "1 … 197 198 [199] 200", "1 … [199] 200"), (200, 200, "1 … 198 199 [200]", "1 … [200]")])
def test_the_numbers_that_show_and_a_gap_where_some_dont(page, pages, wide, phone):
    assert _numbers(page, pages, False) == wide and _numbers(page, pages, True) == phone


def test_the_footer_works_by_keyboard_and_says_what_each_part_is():
    footer = _footer(2, 3)
    assert re.findall(r"<(?:a|button)[^>]*>([^<]+)</", footer) == ["Previous", "1", "2", "3", "Next", "20", "50", "100"]
    assert '<form method="post" action="/rows">' in footer and '<div role="group" aria-label="Rows on a page">' in footer  # a form can't be a group
    assert footer.count('aria-current="true"') == 1
    assert '<a aria-disabled="true">Next</a>' in _footer(3, 3)
    css = (API / "static" / "tealeaves.css").read_text()
    phone = css[css.index("@media (max-width: 640px) {\n"):]
    assert ".pg a, .pg .gap, .pg button { min-width: 44px; min-height: 44px; }" in phone
    assert ".pg .mid { display: none; }" in phone and ".pg .fold { display: inline-flex; }" in phone


# ---------------------------------------------------------------- one rule

def test_no_page_cuts_a_list_in_a_way_of_its_own():
    """The sums are in one place, every list cut with them has the footer, and the footer is written once. The messages of a
    conversation are the exception: they are read, so they have pages of one length (ask.conversation)."""
    sums = re.compile(r"-\(-(?:total|len)|\bpage\s*-\s*1\b|\bOFFSET\b.*\bpage\b|\bpages\s*=")
    for path in sorted(API.rglob("*.py")):
        if path.name not in ("shared.py", "rows.py"):
            for line in path.read_text().splitlines():
                assert not sums.search(line), f"{path.name}: cut the list with _paged() or _page_of(): {line.strip()}"
    cut = {p.name: len(re.findall(r"= _(?:paged|page_of)\(|=_page_of\(", p.read_text())) for p in (API / "pages").glob("*.py")}
    shown = sum(p.read_text().count("{{ pager(") for p in (API / "templates").glob("*.html"))
    assert sum(n for name, n in cut.items() if name != "shared.py") + 1 == shown + 1 == len(LISTS), (cut, shown)
    for path in (API / "templates").glob("*.html"):
        source = path.read_text()
        assert "50 to a page" not in source, path.name
        assert path.name == "_pager.html" or '<nav class="pg"' not in source, f"{path.name}: use pager() from _pager.html"
