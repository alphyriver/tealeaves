"""One way to search and filter every long list (#384): one macro that decides between a row of links and a dropdown, the same
words, addresses that keep working, and no list with a search or a filter of its own making."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_overview import _client
from test_run_pins import needs_db

TEMPLATES = Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "templates"
LISTS = {"chats.html", "people.html", "person_merge.html", "runs.html", "import_history.html", "you_follow_ups.html"}


def _finder(call: str) -> str:
    from tealeaves.api.pages.shared import templates
    html = templates.env.from_string('{% from "_finder.html" import finder %}{{ finder(' + call + ") }}").render()
    return re.sub(r"\s*\n\s*", "", html)


def test_every_list_with_a_search_or_a_filter_uses_the_shared_code():
    own = re.compile(r'class="[^"]*\b(?:picker|find|showfind)\b|type="search"|<select[^>]*name="(?:show|who|sort)"')
    for page in TEMPLATES.glob("*.html"):
        source = page.read_text()
        if page.name not in ("_finder.html", "_search.html"):  # that one filters no list: it searches the messages, and posts (#295)
            assert not own.search(source), f"{page.name}: use finder() from _finder.html"
        assert (page.name in LISTS) == ("{{ finder(" in source), page.name


def test_up_to_six_choices_are_links_and_more_a_dropdown():
    def some(n):
        return "{" + ", ".join(f"'k{i}': 'Choice {i}'" for i in range(n)) + "}"

    links = _finder(f"'/x', {{'show': 'k1', 'q': 'a&b'}}, shows={some(6)}, show='k1', counts={{'k0': 1200, 'k1': 3}}, anchor='#l', id='l'")
    assert links.count("<a href=") == 6 and "<select" not in links and "<button" not in links
    assert '<nav class="picker" aria-label="Show" id="l-shows">' in links
    assert '<a href="/x?q=a%26b#l">Choice 0 1,200</a>' in links  # the first choice is what the list shows by itself
    assert '<a href="/x?q=a%26b&amp;show=k1#l" aria-current="page">Choice 1 3</a>' in links
    many = _finder(f"'/x', {{'show': 'k1', 'q': 'a&b'}}, shows={some(7)}, show='k1', id='l'")
    assert "<a href=" not in many and many.count("<option") == 7 and '<option value="k1" selected>Choice 1</option>' in many
    assert '<label for="l-shows">Show</label> <select id="l-shows" name="show">' in many and "<button>Show</button>" in many
    assert '<input type="hidden" name="q" value="a&amp;b">' in many  # what was searched for stays


def test_a_search_has_the_same_words_and_keeps_the_filter_and_the_order():
    for what in ("chat", "person"):
        html = _finder(f"'/x', {{'q': 'ana', 'show': 'left', 'sort': 'name'}}, '{what}', id='l'")
        assert f'<label for="l-q">Find a {what}</label> <input type="search" id="l-q" name="q" value="ana">' in html
        assert '<input type="hidden" name="show" value="left"><input type="hidden" name="sort" value="name">' in html
        assert html.count("<button>Find</button>") == 1
    order = _finder("'/x', {'q': 'ana', 'sort': 'name'}, 'person', sorts={'most': 'Most messages', 'name': 'Name'}, sort='name', id='l'")
    assert '<nav class="picker sorting" aria-label="Sort by" id="l-sort">' in order
    assert '<a href="/x?q=ana">Most messages</a><a href="/x?q=ana&amp;sort=name" aria-current="page">Name</a>' in order


@needs_db
@pytest.mark.parametrize("address, says", [
    ("/people?q=ana&who=groups&sort=name&page=2", ['name="q" value="ana"', 'who=groups#everyone" aria-current="page">Only in groups',
                                                   'aria-current="page">Name</a>']),
    ("/chats?q=ana&show=out", ['name="q" value="ana"', 'aria-current="page">Kept out']),
    ("/runs?show=pinned", ['<option value="pinned" selected>Pinned</option>']),
    ("/import/history?show=uploads", ['?show=uploads" aria-current="page">Uploaded exports</a>']),
    ("/you/follow-ups?show=plans", ['<option value="plans" selected>Possible plans (0)</option>'])])
def test_an_address_from_before_still_opens_what_it_did(conn, address, says):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Two')")
    conn.commit()
    page = _client().get(address)
    assert page.status_code == 200
    for words in says:
        assert words in page.text, words
