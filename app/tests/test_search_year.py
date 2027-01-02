"""Choosing a year on the Search page (#295): the years that have the words, with their numbers, and a search within one. Invented chats
only. Needs DATABASE_URL (see conftest.py)."""
import html
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from test_cov_llm_jobs import needs_db
from test_models_on_your_network import wire  # noqa: F401
from test_passage_vectors import net  # noqa: F401
from test_search import signed_in, talks  # noqa: F401  (fixtures)
from test_search_meaning import close, index, later, means, model, working  # noqa: F401

from tealeaves import embedding, jobs, people_actions, search, search_asks, search_history, search_index as si
from tealeaves.analysis.sessions import build_sessions

pytestmark = [needs_db, pytest.mark.real_reader_place]

UTC = ZoneInfo("UTC")


@pytest.fixture()
def say(talks):  # noqa: F811
    """A conversation of its own for each text, from a time on. Gives the ids of the messages."""
    def say(chat, at, *texts, apart=timedelta(days=1)):
        who, ids = talks.ben if chat == talks.with_ben else talks.ada, []
        for n, text in enumerate(texts):
            ids.append(talks.conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                   VALUES (%s, %s, %s, false, %s, %s) RETURNING id""", (chat, f"{at}-{n}-{text}", who, at + n * apart, text)).fetchone()[0])
        build_sessions(talks.conn, chat, 3)
        talks.conn.commit()
        si.build(talks.conn)
        return ids
    return say


def on(year, month=3, day=1, *time, tz=UTC):
    return datetime(year, month, day, *time, tzinfo=tz)


def best(found):
    return {name: [c.best for c in f.conversations if c.fits] for name, f in found.items()}


def agrees(talks, typed, person=None, tz="UTC"):  # noqa: F811
    """Each number is what choosing that year shows as fitting, and the row stays as it was."""
    years = talks.find(typed, person, tz=tz).years
    assert list(years) == sorted(years, reverse=True)
    for year, many in years.items():
        found = talks.find(typed, person, year=year, tz=tz)
        assert sum(f.fitting for f in found.values()) == many > 0 and found.years == years, year
        shown = [c for f in found.values() for c in f.conversations]
        assert sum(c.fits for c in shown) == many and {c.started_at.astimezone(ZoneInfo(tz)).year for c in shown} == {year}
    return years


# ---------------------------------------------------------------- by words

@pytest.mark.parametrize("typed", ["kayak", "kayak trip", '"kayak trip"', "kayka"])
def test_each_number_is_what_choosing_the_year_shows(talks, say, typed):  # noqa: F811
    say(talks.with_ada, on(2017), "a kayak trip", "the kayak trip again")
    say(talks.with_ben, on(2017), "my kayak trip")
    say(talks.with_ada, on(2019), "one more kayak trip", "nothing of it")
    say(talks.group, on(2021), "kayak trip for all")
    for person in (None, talks.ada):
        assert agrees(talks, typed, person) == {2021: 1, 2019: 1, 2017: 3}


@pytest.mark.parametrize("tz, years", [("UTC", {2019: 1, 2018: 1}), ("Asia/Tokyo", {2019: 2}), ("America/New_York", {2018: 2})])
def test_the_year_is_that_of_the_start_in_the_apps_time_zone(talks, say, tz, years):  # noqa: F811
    say(talks.with_ada, on(2018, 12, 31, 20), "fireworks")
    say(talks.with_ben, on(2019, 1, 1, 1), "fireworks")
    assert agrees(talks, "fireworks", tz=tz) == years


def test_one_that_goes_on_past_midnight_is_of_the_year_it_began_in(talks, say):  # noqa: F811
    say(talks.with_ada, on(2018, 12, 31, 23, 30), "hello", "fireworks", apart=timedelta(hours=1))
    assert agrees(talks, "fireworks") == {2018: 1}
    assert talks.find("fireworks", year=2019)["others"].fitting == 0


def test_a_years_matches_arent_hidden_by_better_ones_of_other_years(talks, say, monkeypatch):  # noqa: F811
    old, = say(talks.with_ada, on(2015), "kayak " + "and much else that was said then " * 3)
    say(talks.with_ada, on(2020), *["kayak tent"] * 15)
    monkeypatch.setattr(search, "LOOKED", 10)
    for typed in ("kayak tent", "kayak"):
        assert [c.best for c in talks.find(typed, year=2015)["others"].conversations] == [old]


def test_where_not_all_are_counted_the_years_have_no_numbers(talks, say, monkeypatch):  # noqa: F811
    monkeypatch.setattr(search, "FEW", 0)
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, most=3))
    say(talks.with_ada, on(2020), *["marathon training"] * 4)
    one, = say(talks.with_ben, on(2018), "marathon training")
    say(talks.with_ben, on(2016), "marathon")
    years = {2020: None, 2018: None}
    found = talks.find("marathon training")
    assert found.years == years and found["others"].fitting is None
    found = talks.find("marathon training", year=2018)
    assert found.years == years and best(found) == {"others": [one]} and found["others"].fitting == 1
    found = talks.find("marathon training", year=2020)
    assert found.years == years and found["others"].fitting is None and len(found["others"].conversations) == 3


def test_a_phrase_that_is_in_many_leaves_out_no_year_that_has_it(talks, say, monkeypatch):  # noqa: F811
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, most=3))
    say(talks.with_ada, on(2020), *["a red boat"] * 510, apart=timedelta(hours=4))
    one, = say(talks.with_ben, on(2018), "and much more that was said of the red boat")
    say(talks.with_ben, on(2016), "a boat that is red, and much more that was said")  # its words: not all are read, to see that it isn't there
    say(talks.with_ben, on(2014), "a boat")
    years = {2020: None, 2018: None, 2016: None}
    assert talks.find('"red boat"').years == years
    found = talks.find('"red boat"', year=2018)
    assert found.years == years and best(found) == {"others": [one]} and found["others"].fitting == 1
    found = talks.find('"red boat"', year=2016)
    assert found.years == years and best(found) == {"others": []} and len(found["others"].conversations) == 1


@pytest.fixture()
def slow(monkeypatch):
    """Reading the passages of a phrase is stopped by the database from the nth time on, and then the whole time is over."""
    def slow(nth):
        reads, as_it_is = [], search._Phrases._read

        def read(self, hits):
            if any(h.passage_id not in self.has for h in hits):
                reads.append(len(hits))
                if len(reads) >= nth:
                    self.clock.end = time.monotonic() + 0.2
                    self.of = replace(self.of, texts="SELECT id, pg_sleep(5)::text FROM passages WHERE id = ANY(%(ids)s)")
            return as_it_is(self, hits)
        monkeypatch.setattr(search._Phrases, "_read", read)
        return reads
    return slow


@pytest.fixture()
def boats(talks, say):  # noqa: F811
    """In each of two years one that has the phrase, which is looked at first, and 510 that only have its words."""
    for year in (2018, 2020):
        say(talks.with_ada, on(year), *["the boat is red"] * 510, apart=timedelta(hours=4))
    return {year: say(talks.with_ben, on(year, 12), "a red boat")[0] for year in (2018, 2020)}


def test_what_a_phrase_found_is_shown_when_the_time_ends(talks, boats, slow):  # noqa: F811
    reads = slow(2)
    began = time.monotonic()
    found = talks.find('"red boat"')
    assert time.monotonic() - began < 3 and len(reads) >= 2
    assert boats[2020] in best(found)["others"] and found["others"].fitting is None and found.years == {2020: None, 2018: None}


def test_also_when_it_ends_in_the_year_that_was_chosen(talks, boats, slow):  # noqa: F811
    slow(2)
    found = talks.find('"red boat"', year=2018)
    assert best(found) == {"others": [boats[2018]]} and found["others"].fitting is None and found.years == {2020: None, 2018: None}


def test_the_year_that_was_chosen_comes_before_the_row_of_years(talks, boats, slow):  # noqa: F811
    slow(3)  # the year has 511, in two parts
    found = talks.find('"red boat"', year=2018)
    assert best(found) == {"others": [boats[2018]]} and found["others"].fitting == 1 and found.years == {2020: None, 2018: None}


def test_the_page_says_that_the_time_ended_and_not_that_nothing_is_there(talks, boats, slow, signed_in):  # noqa: F811
    web = signed_in()
    slow(2)
    page = web.post("/search", data={"q": '"red boat"', "person": str(talks.ben)})
    assert page.status_code == 200 and "<mark>red</mark>" in page.text and [v for v, _, _ in row(page)] == ["", "2020", "2018"]
    assert page.text.count("There wasn't time to look at all of them.") == 1  # the others': all of Ben's were looked at
    assert "Nothing has these words" not in page.text


def test_a_year_without_the_phrase_still_shows_its_closest(talks, say, slow):  # noqa: F811
    say(talks.with_ada, on(2020), "a red boat")
    say(talks.with_ada, on(2018), "the boat is red")
    slow(2)
    found = talks.find('"red boat"', year=2018)
    assert best(found) == {"others": []} and len(found["others"].conversations) == 1 and found.years == {2020: None, 2018: None}


@pytest.mark.parametrize("year", [None, 2018])
def test_a_phrase_that_isnt_found_in_time_is_stopped(talks, boats, slow, year):  # noqa: F811
    slow(1)
    with pytest.raises(search.TooLong):
        talks.find('"red boat"', year=year)


def test_showing_what_was_found_has_a_limit_too(talks, boats, slow, monkeypatch):  # noqa: F811
    slow(2)
    monkeypatch.setattr(search, "SHOWING", 0.3)
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, messages=search.PAGE.messages.replace("ORDER BY", "AND pg_sleep(5) IS NOT NULL ORDER BY")))
    began = time.monotonic()
    with pytest.raises(search.TooLong):
        talks.find('"red boat"')
    assert time.monotonic() - began < 3


def test_a_phrase_that_nobody_wrote_has_no_years(talks, say):  # noqa: F811
    say(talks.with_ada, on(2020), "a boat that is red")
    say(talks.with_ada, on(2018), "a boat that is red")
    found = talks.find('"red boat"', year=2018)
    assert found.years == {} and [c.started_at.year for c in found["others"].conversations] == [2018]


# ---------------------------------------------------------------- by meaning

def test_by_meaning_the_year_comes_before_the_closest_are_picked(talks, say, conn, model, monkeypatch):  # noqa: F811
    old, = say(talks.with_ada, on(2015), "a movie and the anything else")
    say(talks.with_ada, on(2020), *[f"movie cinema {n}" for n in range(8)])
    index(conn)
    monkeypatch.setattr(search, "CANDIDATES", 5)
    assert old not in close(conn, "film")["others"]
    assert close(conn, "film", year=2015) == {"others": [old]}
    assert close(conn, "film", talks.ada, year=2015) == {"theirs": [old], "others": []}
    assert close(conn, "film", year=2016) == {"others": []}


def test_by_meaning_too_the_time_zone_counts(talks, say, conn, model):  # noqa: F811
    mid, = say(talks.with_ada, on(2018, 12, 31, 20), "that movie")
    index(conn)
    assert close(conn, "film", year=2018) == {"others": [mid]} == close(conn, "film", year=2019, tz="Asia/Tokyo")
    assert mid not in close(conn, "film", year=2018, tz="Asia/Tokyo")["others"]


# ---------------------------------------------------------------- the page

def row(page) -> list[tuple[str, str, bool]]:
    """(the value, what it says, whether it is the chosen one) of each button."""
    return [(value, html.unescape(re.sub("<[^>]+>", "", says)), chosen == "true") for value, chosen, says in re.findall(
        r'<button form="search-form" name="year" value="(\d*)" aria-pressed="(true|false)">(.*?)</button>', page.text)]


@pytest.fixture()
def kayaks(talks, say):  # noqa: F811
    say(talks.with_ada, on(2017), "a kayak for two", "a kayak for three")
    say(talks.with_ben, on(2020), "my kayak leaks")


def test_the_page_has_the_years_over_the_results(kayaks, signed_in, conn):  # noqa: F811
    web = signed_in()
    page = web.post("/search", data={"q": "kayak"})
    assert row(page) == [("", "All years", True), ("2020", "2020, 1 conversation", False), ("2017", "2017, 2 conversations", False)]
    assert page.text.index("All years") < page.text.index('id="with-anyone"')
    assert "year=" not in page.text  # buttons, and no link
    page = web.post("/search", data={"q": "kayak", "year": "2017"})
    assert row(page) == [("", "All years", False), ("2020", "2020, 1 conversation", False), ("2017", "2017, 2 conversations", True)]
    assert "for two" in page.text and "for three" in page.text and "leaks" not in page.text


def test_a_single_year_has_no_row_unless_it_is_chosen(kayaks, signed_in):  # noqa: F811
    web = signed_in()
    assert row(web.post("/search", data={"q": "leaks"})) == []
    assert row(web.post("/search", data={"q": "leaks", "year": "2020"})) == [("", "All years", False), ("2020", "2020, 1 conversation", True)]
    page = web.post("/search", data={"q": "leaks", "year": "2017"})  # other words, and the year as it was
    assert [(value, chosen) for value, _, chosen in row(page)] == [("", False), ("2020", False), ("2017", True)]
    assert "2017, 0 conversations" in row(page)[2] and "Nothing has these words in 2017." in page.text and "leaks</mark>" not in page.text


@pytest.mark.parametrize("year", ["1999", "9999", "0000", "-2017", "2017.0", " 2017", "20170", "abc", "\u0662\u0660\u0661\u0667", "2017 OR 1=1"])
def test_a_wrong_year_counts_as_none(kayaks, signed_in, year):  # noqa: F811
    web = signed_in()
    page = web.post("/search", data={"q": "kayak", "year": year})
    assert page.status_code == 200 and row(page) == row(web.post("/search", data={"q": "kayak"})) and row(page)[0][2] and "leaks" in page.text


def test_nor_does_a_year_that_only_someone_kept_out_has(kayaks, talks, signed_in, conn):  # noqa: F811
    people_actions.act(conn, "exclude", [talks.ben])
    conn.commit()
    page = signed_in().post("/search", data={"q": "kayak", "year": "2020"})
    assert row(page) == [] and "for two" in page.text and "leaks" not in page.text


def test_the_page_goes_by_the_time_zone_that_is_set(talks, say, signed_in, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Tokyo")
    say(talks.with_ada, on(2018, 12, 31, 20), "fireworks")
    say(talks.with_ben, on(2018, 12, 31, 10), "fireworks")
    page = signed_in().post("/search", data={"q": "fireworks", "year": "2019"})
    assert [value for value, _, _ in row(page)] == ["", "2019", "2018"] and "1 Jan 2019" in page.text and "31 Dec 2018" not in page.text


def test_the_year_isnt_kept_with_the_search_nor_logged(kayaks, signed_in, conn, caplog):  # noqa: F811
    caplog.set_level("DEBUG")
    web = signed_in()
    account = re.search(r'data-account="(\d+)"', web.get("/search").text)[1]
    web.post("/search", data={"q": "kayak", "account": account})
    web.post("/search", data={"q": "kayak", "account": account, "year": "2017"})
    conn.rollback()
    assert search_history.recent(conn, int(account)) == ["kayak"]
    assert "kayak" not in caplog.text and "2017" not in caplog.text


@pytest.mark.parametrize("quick", [True, False])
def test_close_in_meaning_keeps_to_the_year_also_when_it_is_filled_in_later(talks, say, signed_in, conn, model, monkeypatch, request, quick):  # noqa: F811
    say(talks.with_ada, on(2017), "that movie in the old cinema")
    say(talks.with_ben, on(2020), "another movie in town", "the film is out")
    index(conn)
    if quick:
        request.getfixturevalue("working")
    else:
        monkeypatch.setattr(search_asks, "WAIT", 0)
        monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    web = signed_in()
    page = web.post("/search", data={"q": "film", "year": "2017"})
    assert "Nothing has these words in 2017." in page.text and [v for v, _, _ in row(page)] == ["", "2020", "2017"]
    if not quick:
        assert "Close in meaning" not in page.text and 'data-year="2017"' in page.text
        conn.rollback()
        conn.execute("UPDATE search_asks SET typed = NULL, answered_at = now(), embedding_model_id = %s, vector = %s::halfvec(1024)",
                     (embedding.current(conn), str(means("film"))))
        conn.commit()
        page = later(web, page, year="2017")
    assert "that movie in the old cinema" in page.text and "another movie" not in page.text and "film is out" not in page.text
