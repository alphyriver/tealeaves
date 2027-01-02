"""Searching the messages by their words (#295): the search itself (search.py), then its page. Invented chats only; the
conversations and questions of its test set are in search_testset.json. Needs DATABASE_URL (see conftest.py)."""
import contextlib
import html
import logging
import os
import random
import re
import threading
import time
import traceback
from dataclasses import replace

import psycopg
import pytest
from cryptography.fernet import Fernet

import search_testset
from tealeaves import auth, chats, people_actions, search, search_index as si
from tealeaves.analysis.sessions import build_sessions
from tealeaves.privacy import forget
from test_search_index import Archive

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


class Talks(Archive):
    """That archive with what a test has people say, each time as a conversation of its own."""
    day = 100

    def __init__(self, conn):
        super().__init__(conn)
        for who in (self.ada, self.ben):
            conn.execute("INSERT INTO chat_members (chat_id, person_id) VALUES (%s, %s)", (self.group, who))
        conn.commit()

    def talk(self, chat, *lines, day=None):
        """lines: a text by the other one, or (who, text). Returns the ids of the messages."""
        Talks.day += 1
        day = Talks.day if day is None else day
        other = self.ben if chat == self.with_ben else self.ada
        ids = [self.say(chat, *((other, n) if isinstance(line, str) else (line[0], n)), day=day, text=line if isinstance(line, str) else line[1])
               for n, line in enumerate(lines)]
        build_sessions(self.conn, chat, 3)
        self.conn.commit()
        si.build(self.conn)
        return ids

    def find(self, typed, person=None, **kw):
        found = search.find(search.PAGE, self.conn, typed, person, **kw)
        self.conn.rollback()
        return found

    def fitting(self, typed, person=None):
        """The first message shown of each conversation that has the words, in both lists."""
        return [c.best for found in self.find(typed, person).values() for c in found.conversations if c.fits]


@pytest.fixture()
def talks(conn):
    return Talks(conn)


def text(message) -> str:
    return "".join(part for part, _ in message.parts)


def marked(found) -> list[str]:
    return [part for c in found.conversations for m in c.messages for part, is_word in m.parts if is_word]


# ---------------------------------------------------------------- the test set

def test_every_question_by_words_is_answered_in_the_first_three(seeded, conn):
    """Among the demo's 12,000 messages. Those by meaning are in test_search_set.py. "Nothing has these words" is said where
    nothing has."""
    ids, people = search_testset.store(conn)
    places = {}
    for q in search_testset.QUESTIONS:
        found = search.find(search.PAGE, conn, q["typed"], people[q["with"]] if "with" in q else None)
        conn.rollback()
        if q["by"] == "words":
            at = [c.id for c in found["others"].conversations]
            places[q["typed"]] = at.index(ids[q["expected"]]) + 1 if ids[q["expected"]] in at else None
        elif q["by"] == "nothing":
            assert not any(c.fits for c in found["others"].conversations) and not found["others"].fitting, q["typed"]
    assert len(places) == 12 and all(place and place <= 3 for place in places.values()), places


# ---------------------------------------------------------------- words

BOTH_WAYS = {  # as one person writes it, and as another does
    "Arabic vowel signs": ("مُحَمَّد", "محمد"), "a stretched Arabic word": ("مرحـــبا", "مرحبا"),
    "Hebrew vowel signs": ("שָׁלוֹם", "שלום"), "the Persian joiner": ("می‌خواهم", "میخواهم"),
    "accents": ("Zoë", "zoe"), "a capital": ("KAYAK", "kayak"), "don't": ("don’t", "dont"), "Khmer line ends": ("សួស្តី\u200bបង", "សួស្តីបង")}


@pytest.mark.parametrize("one, other", BOTH_WAYS.values(), ids=BOTH_WAYS)
def test_a_word_is_found_however_it_is_written(talks, one, other):
    first, = talks.talk(talks.with_ada, f"a {one} b")
    second, = talks.talk(talks.with_ben, f"a {other} b")
    for typed in (one, other):
        found = talks.find(typed)["others"]
        assert {c.best for c in found.conversations if c.fits} == {first, second}
        assert {si.words(m)[0] for m in marked(found)} == {si.words(one)[0]}


def test_a_word_with_the_persian_joiner_is_found_by_its_parts_as_well(talks):
    mid, = talks.talk(talks.with_ada, "کتاب‌ها اینجاست")
    assert all(talks.fitting(typed) == [mid] for typed in ("کتاب ها", "کتابها", "کتاب‌ها", "کتاب"))


def test_the_hamza_makes_another_word():
    assert si.words("سأل") != si.words("سال")


@pytest.mark.parametrize("letter, message", [("喝", "明天喝茶"), ("茶", "明天喝茶"), ("猫", "猫"), ("猫", "我的猫"), ("김", "김치 좋아"), ("ฟ", "กาแฟ")])
def test_a_single_letter_of_a_script_without_spaces_is_found(talks, letter, message):
    mid, = talks.talk(talks.with_ada, message)
    talks.talk(talks.with_ben, "周末爬山")
    found = talks.find(letter)["others"]
    assert [c.best for c in found.conversations] == [mid] and marked(found) == [letter]


def test_letters_of_two_words_are_found_with_others_between_them(talks):
    apart, = talks.talk(talks.with_ada, "周末我们去爬山吧")
    whole, = talks.talk(talks.with_ben, "周末爬山")
    assert talks.fitting("周末爬山") == [whole, apart]


@pytest.mark.parametrize("typed, message", [
    ("dentsit", "the dentist called"), ("dentists", "my dentist"), ("walking", "we walked home"), ("moved", "they are moving"),
    ("Hauser", "drei Häuser"), ("recieve", "I will receive it"), ("umbrela", "take the umbrella")])
def test_other_forms_and_misspellings(talks, typed, message):
    for n in range(12):
        talks.talk(talks.with_ben, f"nothing {n}")
    mid, = talks.talk(talks.with_ada, message)
    assert talks.fitting(typed) == [mid]


def test_of_several_words_that_were_meant_the_rare_one_comes_first(talks):
    for n in range(30):
        talks.talk(talks.with_ben, f"see you later {n}", "where is the bus")
    ladder, = talks.talk(talks.with_ada, "borrow my ladder, it is behind the shed")
    found = talks.find("where is the lader")["others"].conversations
    assert found[0].best == ladder and marked(search.Found(found[:1], None))[0] == "ladder"
    assert any("later" in marked(search.Found([c], None)) for c in found[1:])  # which may be meant as well


def test_two_words_that_are_both_in_use_are_not_taken_for_each_other(talks):
    for n in range(120):  # in a small archive no word is rare enough to look for misspellings
        talks.say(talks.with_ada, talks.ada, 0, day=2000 + n, text="nothing")
    book, = talks.talk(talks.with_ada, "I will book the court")
    talks.talk(talks.with_ben, "I will look for it, count me in")
    found = talks.find("book the court")["others"]
    assert [c.best for c in found.conversations] == [book] and marked(found) == ["book", "court"]


def test_a_number_is_only_itself(talks):
    talks.talk(talks.with_ada, "room 4711 please")
    assert talks.fitting("4712") == [] and talks.fitting("4711")


def test_a_phrase_is_found_as_it_was_typed(talks):
    mid, *_ = talks.talk(talks.with_ada, "See you, at the RED boat!")
    talks.talk(talks.with_ben, "the red paint for your boat", "see you at home")
    talks.talk(talks.with_ben, "see you at the", "red boat")  # in two messages
    found = talks.find('"see you at the red boat"')["others"]
    assert [c.best for c in found.conversations if c.fits] == [mid] and found.fitting == 1
    assert talks.fitting("“red boat” see") and mid in talks.fitting("“red boat” see")


def test_a_phrase_that_nobody_wrote_gives_the_closest(talks):
    mid, = talks.talk(talks.with_ada, "the boat was red")
    found = talks.find('"red boat"')["others"]
    assert [(c.best, c.fits) for c in found.conversations] == [(mid, False)] and not found.fitting


def test_a_phrase_in_a_script_without_spaces(talks):
    mid, = talks.talk(talks.with_ada, "这个周末爬山吧")
    talks.talk(talks.with_ben, "周末去爬山")
    assert talks.fitting('"周末爬山"') == [mid]


@pytest.mark.parametrize("typed", ["", "   ", "?!", "👍", '""', "\x00", "\u200c"])
def test_without_a_word_there_is_nothing_to_search(talks, typed):
    with pytest.raises(search.NothingTyped, match="^Type at least one word or number.$"):
        talks.find(typed)


@pytest.mark.parametrize("typed", ["' OR 1=1 --", "a:* & !b | (c)", "%s %(among)s {}", "\\' \\\\ $1", "<b>'kayak'</b>", '"', "'''", '"a" "b" "',
                                   "kayak\x00paddle", "x" * 5000, " ".join(f"word{n}" for n in range(200)), "\ud7ff\u0301", "%", "_"])
def test_whatever_is_typed_is_only_words(talks, typed):
    talks.talk(talks.with_ada, "a kayak and a paddle")
    try:
        talks.find(typed, talks.ada)
    except search.NothingTyped:
        pass


# ---------------------------------------------------------------- which are found, and their order

def test_the_person_is_a_hint_and_never_a_filter(talks):
    mid, = talks.talk(talks.with_ben, "who has the blue kayak")
    found = talks.find("blue kayak", talks.ada)
    assert not any(c.fits for c in found["theirs"].conversations)
    assert [c.best for c in found["others"].conversations if c.fits] == [mid]
    theirs, = talks.talk(talks.with_ada, "I sold the blue kayak")
    in_group, = talks.talk(talks.group, (talks.ben, "a blue kayak, anyone?"))
    found = talks.find("blue kayak", talks.ada)
    assert {c.best for c in found["theirs"].conversations} == {theirs, in_group}  # the group has Ada in it
    assert [c.best for c in found["others"].conversations] == [mid]


def test_someone_untracked_and_long_ago_is_found(talks, conn):
    mid, = talks.talk(talks.with_ada, "the clarinet is here", day=-4000)
    assert conn.execute("SELECT tracked FROM persons WHERE id = %s", (talks.ada,)).fetchone() == (False,)
    assert talks.fitting("clarinet") == [mid]


def test_a_typed_name_brings_up_the_chat_with_them(talks, conn):
    mid, = talks.talk(talks.with_ada, "allergic to nuts")
    other, = talks.talk(talks.with_ben, "allergic to nuts")
    assert talks.fitting("ada nuts") == [mid]
    nameless = talks.find("ada nuts", names=False)["others"].conversations
    assert {c.best for c in nameless} == {mid, other} and not any(c.fits and c.best == mid for c in nameless if c.best == other)
    conn.execute("UPDATE persons SET nicknames = '{Bumblebee}' WHERE id = %s", (talks.ben,))
    conn.commit()
    assert talks.fitting("bumblebee nuts") == [other]


def test_all_of_the_words_in_one_message_come_first(talks):
    apart = talks.talk(talks.with_ada, "the allotment gate", "some keys")
    whole = talks.talk(talks.with_ben, "the allotment keys", "some gate")
    assert [c.best for c in talks.find("allotment keys")["others"].conversations][0] == whole[0]
    assert {c.id for c in talks.find("allotment keys")["others"].conversations if c.fits} == {
        r[0] for r in talks.conn.execute("SELECT id FROM sessions WHERE first_message_id = ANY(%s)", ([apart[0], whole[0]],))}


def test_the_lists_are_short_and_say_how_many_there_are(talks):
    for n in range(14):
        talks.talk(talks.with_ada, f"another marathon {n}")
    found = talks.find("marathon")["others"]
    assert (len(found.conversations), found.fitting) == (search.MOST, 14)


def test_the_same_fit_as_when_every_passage_is_compared(talks, conn, monkeypatch):
    """Which passages are left out as they can't fit (_looked_at) changes nothing about which do."""
    monkeypatch.setattr(search, "FEW", 0)
    rng = random.Random(295)
    kinds = [f"word{n}" for n in range(30)]
    for n in range(60):
        talks.say(rng.choice([talks.with_ada, talks.with_ben, talks.group]), talks.me, 0, day=1000 + n,
                  text=" ".join(rng.choices(kinds, weights=range(1, 31), k=rng.randint(2, 7))))
    for chat in (talks.with_ada, talks.with_ben, talks.group):
        build_sessions(conn, chat, 3)
    conn.commit()
    si.build(conn)
    for n in range(40):
        typed = " ".join(rng.sample(kinds, rng.randint(1, 6)))
        terms = search._terms(search.PAGE, conn, [], typed, conn.execute("SELECT count(*) FROM passages").fetchone()[0])
        of = lambda found: {(h.session_id, h.every) for h in found[0] if h.fits}  # noqa: E731
        pruned = search._looked_at(terms)[-1]
        assert not pruned[1]
        assert of(search._compared(search.PAGE, conn, terms, None, None, *pruned)) == of(search._compared(search.PAGE, conn, terms, None, None, terms, False)), typed


def test_with_common_words_only_those_with_every_word_are_looked_at_first(talks, monkeypatch):
    """As they come first anyway. The rest is looked at when they don't fill the list."""
    monkeypatch.setattr(search, "FEW", 0)
    both = [talks.talk(talks.with_ada, "marathon training")[0] for _ in range(3)]
    for _ in range(3):
        talks.talk(talks.with_ben, "marathon")
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, most=3))
    found = talks.find("marathon training")["others"]
    assert {c.best for c in found.conversations} == {*both} and found.fitting is None
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, most=6))
    found = talks.find("marathon training")["others"]
    assert found.fitting == 3 and {c.best for c in found.conversations} == {*both}


@pytest.mark.parametrize("typed", ["茶", "茶 kayak", "茶水"])
def test_a_letter_that_is_in_very_many_pairs_is_looked_up_for_each(talks, monkeypatch, typed):
    letter, = talks.talk(talks.with_ada, "喝茶 饮茶 茶水 kayak")
    talks.talk(talks.with_ben, "周末爬山")
    usual = talks.find(typed)
    monkeypatch.setattr(search, "MANY", 1)
    assert talks.find(typed) == usual and usual["others"].conversations[0].best == letter


# ---------------------------------------------------------------- how much a search may take

COMMON_LETTERS = "\u7684\u4e00\u662f\u4e0d\u4e86\u5728\u4eba\u6709\u6211\u4ed6\u8fd9\u4e2d\u4e2a\u4eec\u6765\u4e0a\u5927\u4e3a"


@pytest.mark.parametrize("typed", [
    " ".join(f'"{c}"' for c in COMMON_LETTERS), " ".join(COMMON_LETTERS), COMMON_LETTERS, f'"{COMMON_LETTERS}"',
    " ".join(f'"w{n}"' for n in range(50)), " ".join(f"w{n}" for n in range(50)), '"' + " ".join(f"w{n}" for n in range(50)) + '"'])
def test_no_text_makes_more_than_a_dozen_terms(talks, conn, typed):
    """Quoted or not, and however many letters a phrase has (a review found one that took 0.7 GB)."""
    talks.talk(talks.with_ada, "".join(f"{c}{d}" for c in COMMON_LETTERS for d in "\u7684\u4e00\u5c71"))
    terms = search._terms(search.PAGE, conn, *search._apart(typed), 100)
    assert 0 < len(terms) <= search.WORDS and sum(bool(t.letter) for t in terms) <= search.LETTERS


def test_a_long_phrase_is_still_found_whole(talks):
    words = [f"word{n}" for n in range(20)]
    mid, = talks.talk(talks.with_ada, " ".join(words))
    talks.talk(talks.with_ben, " ".join(words[::-1]))
    assert talks.fitting('"' + " ".join(words) + '"') == [mid]


def test_a_search_is_stopped_in_time_and_says_so(talks, signed_in, conn, monkeypatch, caplog):
    talks.talk(talks.with_ada, "the zanzibarian kayak")
    slow = search.PAGE.messages.replace("ORDER BY", "AND pg_sleep(5) IS NOT NULL ORDER BY")
    monkeypatch.setattr(search, "PAGE", replace(search.PAGE, messages=slow))
    monkeypatch.setattr(search, "SECONDS", 0.5)
    caplog.set_level(logging.DEBUG)
    began = time.monotonic()
    page = signed_in().post("/search", data={"q": "zanzibarian"})
    assert time.monotonic() - began < 4 and page.status_code == 503
    assert "This search took too long. Try fewer words, or less common ones." in page.text and 'value="zanzibarian"' in page.text
    assert "zanzibarian" not in "\n".join(logging.Formatter().format(r) for r in caplog.records)
    typed = "zanzibarian"
    with pytest.raises(search.TooLong) as stopped:
        search.find(search.PAGE, conn, typed)
    assert "zanzibarian" not in "".join(traceback.format_exception(stopped.value))
    monkeypatch.setattr(search, "SECONDS", 0)
    conn.rollback()
    with pytest.raises(search.TooLong):
        search.find(search.PAGE, conn, typed)


def test_a_phrase_shows_what_it_found_when_the_time_is_over(talks, monkeypatch):
    talks.talk(talks.with_ada, "a red boat")
    calls = []

    def clock():
        calls.append(1)
        if len(calls) == 2:
            raise search.TooLong
    passage = talks.conn.execute("SELECT id FROM passages WHERE words @@ 'boat'").fetchone()[0]
    hits = [search._Hit(1, passage, False, True, True, 1.0, None, None, 2020)] + [search._Hit(1, -n, False, True, True, 1.0, None, None, 2019) for n in range(1, 1001)]
    found, whole = search._Phrases(search.PAGE, talks.conn, ["red boat"], clock).best(hits)
    assert [h.passage_id for h in found] == [passage] and not whole


def test_only_a_few_search_at_once(talks, signed_in, monkeypatch):
    """The others wait, not too long and not too many, and are told so; every other page stays open."""
    monkeypatch.setattr(search, "PATIENCE", 0.05)
    c, taken = signed_in(), []
    with contextlib.ExitStack() as all_of_them:
        for _ in range(search.AT_ONCE):
            all_of_them.enter_context(search.turn())
        page = c.post("/search", data={"q": "hello"})
        assert page.status_code == 503 and "Other searches are still running. Try again in a moment." in page.text and 'value="hello"' in page.text
        assert c.get("/search").status_code == c.get("/people").status_code == 200
        monkeypatch.setattr(search, "PATIENCE", 5)
        waiting = [threading.Thread(target=lambda: all_waited(taken)) for _ in range(search.WAITING)]
        for t in waiting:
            t.start()
        until = time.monotonic() + 5
        while search._queue._value and time.monotonic() < until:
            time.sleep(0.01)
        with pytest.raises(search.Busy), search.turn():
            pass  # as many wait as may: refused at once
    for t in waiting:
        t.join()
    assert len(taken) == search.WAITING and c.post("/search", data={"q": "hello"}).status_code == 200


def all_waited(taken):
    with search.turn():
        taken.append(1)


def test_counting_what_there_is_takes_no_place_of_a_search(talks, signed_in, monkeypatch):
    """And one that is refused counts nothing."""
    c, free = signed_in(), []
    monkeypatch.setattr(search, "covered", lambda conn: free.append(search._turns._value))
    page = flat(c.post("/search", data={"q": "hello"}).text)
    assert free == [search.AT_ONCE] and "Conversations" in page and "essages." not in page
    with contextlib.ExitStack() as all_of_them:
        for _ in range(search.AT_ONCE + search.WAITING):
            assert search._queue.acquire(blocking=False)
            all_of_them.callback(search._queue.release)
        page = c.post("/search", data={"q": "hello"})
        assert page.status_code == 503 and 'value="hello"' in page.text and len(free) == 1


def test_when_counting_takes_too_long_the_page_shows_what_it_found(talks, signed_in, monkeypatch):
    talks.talk(talks.with_ada, "the kayak")
    monkeypatch.setattr(search, "COUNTING", 0.05)
    monkeypatch.setattr(search, "_covered", lambda conn: conn.execute("SELECT pg_sleep(5)"))
    page = flat(signed_in().post("/search", data={"q": "kayak"}).text)
    assert "Ada Example" in page and "the kayak" in page and "Searched" not in page and "No messages have come in" not in page


def test_a_search_leaves_the_transaction_as_it_was(talks, conn, monkeypatch):
    """Its limit and its other settings are for its own queries, not for those of whoever searched."""
    talks.talk(talks.with_ada, "a red kayak")
    names = ("statement_timeout", "jit", "work_mem", "enable_seqscan", "pg_trgm.similarity_threshold")

    def settings():
        return [conn.execute("SELECT current_setting(%s, true)", (n,)).fetchone()[0] for n in names]
    conn.execute("SELECT set_config('pg_trgm.similarity_threshold', '0.3', false)")
    before = settings()
    conn.execute("CREATE TEMP TABLE mine ON COMMIT DROP AS SELECT 1 AS n")
    assert search.find(search.PAGE, conn, "kayka")["others"].conversations and search.covered(conn).messages
    assert settings() == before and conn.execute("SELECT n FROM mine").fetchone() == (1,)
    monkeypatch.setattr(search, "_named", lambda conn, terms: conn.execute("SELECT pg_sleep(5)"))
    monkeypatch.setattr(search, "SECONDS", 0.3)
    with pytest.raises(search.TooLong):
        search.find(search.PAGE, conn, "kayak")
    assert settings() == before and conn.execute("SELECT n FROM mine").fetchone() == (1,)


# ---------------------------------------------------------------- what may be found

GOES = {
    "the person is kept out": lambda a: people_actions.act(a.conn, "exclude", [a.ada]),
    "the person is forgotten": lambda a: forget.forget(a.conn, a.ada),
    "the chat is kept out": lambda a: chats.keep_out(a.conn, a.with_ada),
    "the chat is deleted": lambda a: chats.delete(a.conn, a.with_ada),
    "the message is deleted": lambda a: a.conn.execute("DELETE FROM messages WHERE body LIKE '%%harpsichord%%'"),
}


@pytest.mark.parametrize("does", GOES.values(), ids=GOES)
def test_what_is_kept_out_or_gone_is_not_found(talks, conn, does):
    """At once, before the worker has done anything, and after it."""
    talks.talk(talks.with_ada, "my harpsichord", "it is old")
    assert talks.fitting("harpsichord") and talks.fitting('"my harpsichord"')
    does(talks)
    conn.commit()
    for _ in range(2):
        for typed in ("harpsichord", '"my harpsichord"', "Ada harpsichord", "harpsichrod"):
            assert talks.find(typed, talks.ada)["others"].conversations == talks.find(typed, talks.ada)["theirs"].conversations == []
        si.build(conn)


def test_in_a_group_the_messages_of_someone_kept_out_are_not_shown(talks, conn):
    talks.talk(talks.group, (talks.ada, "my harpsichord"), (talks.ben, "that harpsichord is loud"), (talks.ada, "it is not"))
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    si.build(conn)
    found = talks.find("harpsichord", talks.ben)["theirs"].conversations
    assert [[text(m) for m in c.messages] for c in found] == [["that harpsichord is loud"]]
    # and also when the index still had them
    conn.execute("UPDATE passages SET words = words || 'my'::tsvector WHERE id = (SELECT max(id) FROM passages)")
    assert not any("my" in text(m) for f in search.find(search.PAGE, conn, "harpsichord").values() for c in f.conversations for m in c.messages)


@pytest.mark.parametrize("change", ["skipped_reason = 'group_size>30'", "skipped_reason = 'channel'", "deleted_at = now()", "excluded = true"])
def test_a_chat_that_does_not_count_is_not_found(talks, conn, change):
    talks.talk(talks.group, (talks.ben, "the trombone"))
    assert talks.fitting("trombone")
    conn.execute(f"UPDATE chats SET {change} WHERE id = %s", (talks.group,))
    conn.commit()
    assert not talks.find("trombone")["others"].conversations


def test_what_is_searched_is_said(talks, conn):
    everything = search.covered(conn)
    assert everything == search.Covered(0 + everything.messages, 0, 0, 0, False) and everything.messages == 49
    si.build(conn)
    assert search.covered(conn).ready == 49
    talks.say(talks.with_ada, talks.ada, 1, day=300)
    build_sessions(conn, talks.with_ada, 3)
    conn.commit()
    half = search.covered(conn)
    assert (half.ready, half.messages) == (49, 50)
    chats.keep_out(conn, talks.with_ben)
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    si.build(conn)
    left = search.covered(conn)
    in_group = conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s AND sender_person_id <> %s", (talks.group, talks.ada)).fetchone()[0]
    assert (left.messages, left.ready, left.chats_out, left.people_out) == (in_group, in_group, 2, 1)
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('cpu', 'post_import', 'x')")
    assert search.covered(conn).coming


def test_all_is_never_said_while_some_is_missing(talks, conn):
    """Someone kept out wrote most of a group: their messages are in neither figure."""
    for n in range(4):
        talks.talk(talks.group, *[(talks.ada, f"ada {n} {i}") for i in range(6)], (talks.ben, f"kettle {n}"))
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    si.build(conn)
    whole = search.covered(conn)
    assert whole.ready == whole.messages
    done = [r[0] for r in conn.execute("SELECT session_id FROM passage_sessions ORDER BY 1")]
    conn.execute("DELETE FROM passage_sessions")
    seen = []
    for sid in done:
        now = search.covered(conn)
        assert now.messages == whole.messages and now.ready < now.messages
        seen.append(now.ready)
        conn.execute("INSERT INTO passage_sessions (session_id, content_hash, version) SELECT id, content_hash, %s FROM sessions WHERE id = %s",
                     (si.VERSION, sid))
    assert seen == sorted(seen) and search.covered(conn) == whole


def test_what_someone_kept_out_wrote_is_counted_once(talks, conn):
    """Not again for each conversation: 24,000 messages by someone kept out, in 8,000 conversations. Postgres last counted its rows
    when there were a few, as on a server where an import has just ended (#739)."""
    conn.execute("ANALYZE")
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                    SELECT %s, 'many' || n || '-' || k, CASE WHEN k = 0 THEN %s ELSE %s END, false,
                           '2001-01-01'::timestamptz + n * interval '1 day' + k * interval '1 minute', 'hello'
                    FROM generate_series(1, 8000) n, generate_series(0, 3) k""", (talks.group, talks.ben, talks.ada))
    build_sessions(conn, talks.group, 3)
    conn.commit()
    before = search.covered(conn)
    by_ada = conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s AND sender_person_id = %s", (talks.group, talks.ada)).fetchone()[0]
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (talks.ada,))
    in_hers = conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (talks.with_ada,)).fetchone()[0]
    started = time.monotonic()
    now = search.covered(conn)
    assert now and by_ada > 24_000 and now.messages == before.messages - by_ada - in_hers
    assert time.monotonic() - started < search.COUNTING
    # one that is in no conversation yet isn't taken off
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body) VALUES (%s, 'new', %s, false, '2023-12-01', 'x')",
                 (talks.group, talks.ada))
    assert search.covered(conn).messages == now.messages


# ---------------------------------------------------------------- what is shown

def test_a_long_message_is_cut_around_the_word(talks):
    talks.talk(talks.with_ada, "start " + "blah " * 200 + "the pomegranate is here " + "blah " * 200 + "end")
    message = talks.find("pomegranate")["others"].conversations[0].messages[0]
    shown = text(message)
    assert len(shown) <= search.CUT + 2 and shown[0] == shown[-1] == "\u2026" and "the pomegranate is here" in shown
    assert ("pomegranate", True) in message.parts


@pytest.mark.parametrize("message, typed, words", [
    ("Café ZOË, ok", "cafe zoe", ["Café", "ZOË"]), ("我们周末去爬山吧", "周末爬山", ["周末", "爬山"]), ("I don’t know", "dont", ["don’t"]),
    ("مُحَمَّد هنا", "محمد", ["مُحَمَّد"]), ("a naïve\u00adly", "naively", ["naïve\u00adly"]), ("snake_case", "case", ["case"]),
    ("👍🏽 kayak🛶kayak", "kayak", ["kayak", "kayak"]), ("ｋａｙａｋ", "kayak", ["ｋａｙａｋ"])])
def test_the_words_are_marked_as_they_stand_in_the_message(talks, message, typed, words):
    talks.talk(talks.with_ada, message)
    found = talks.find(typed)["others"]
    assert marked(found) == words and text(found.conversations[0].messages[0]) == message


def test_a_small_word_is_not_marked(talks):
    talks.talk(talks.with_ada, "the kayak on the lake")
    assert marked(talks.find("the kayak on")["others"]) == ["kayak"]


# ---------------------------------------------------------------- the page

def client(conn, access="admin"):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    account = conn.execute("INSERT INTO accounts (provider, subject, username, access) VALUES ('builtin', %s, %s, %s) RETURNING id",
                           (access, access, access)).fetchone()[0]
    token = auth.start_session(conn, account, "a test")
    conn.commit()
    return TestClient(app, base_url="http://127.0.0.1", cookies={"tl_session": token})


@pytest.fixture()
def signed_in(talks, conn, tmp_path, monkeypatch, real_sign_in):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "admin_password").write_text("a password of a test")
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())  # Forget needs it (#596)
    return lambda access="admin": client(conn, access)


def flat(page) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page[page.index("<main"):]).split()))


def test_the_page_finds_and_links(talks, signed_in, conn):
    mid, = talks.talk(talks.with_ada, "bring the <b>kayak</b> tomorrow")
    in_group, = talks.talk(talks.group, (talks.ben, "which kayak?"))
    c = signed_in()
    before = c.get("/search")
    assert before.headers["cache-control"] == "no-store"  # as the words can come to stand in it
    assert "messages can be searched." in flat(before.text) and 'action="/search"' in before.text and 'method="post"' in before.text
    page = c.post("/search", data={"q": "kayak"})
    assert page.status_code == 200 and "Searched all 51 messages." in flat(page.text) and page.headers["cache-control"] == "no-store"
    assert "&lt;b&gt;<mark>kayak</mark>&lt;/b&gt;" in page.text and "Ada Example" in page.text
    assert f'href="/follow-ups/new?message={mid}"' in page.text and f"/new?message={in_group}" not in page.text  # a group has no follow-ups
    sid = conn.execute("SELECT id FROM sessions WHERE first_message_id = %s", (mid,)).fetchone()[0]
    read = re.search(rf'href="(/conversations/{sid}[^"]*)"', page.text)[1]
    assert c.get(html.unescape(read)).status_code == 200


def test_the_page_with_a_person_and_with_nothing_that_fits(talks, signed_in):
    talks.talk(talks.with_ben, "the blue kayak")
    c = signed_in()
    page = flat(c.post("/search", data={"q": "blue kayak", "person": str(talks.ada)}).text)
    assert "With Ada Example Nothing has these words." in page and "With other people Ben Example" in page
    assert f'<option value="{talks.ada}" selected>' in c.post("/search", data={"q": "x", "person": str(talks.ada)}).text
    assert "Nothing has these words. The closest are: Ben Example" in flat(c.post("/search", data={"q": "blue submarine canal"}).text)
    assert flat(c.post("/search", data={"q": "submarine"}).text).endswith("Conversations Nothing has these words.")


def test_the_page_while_the_index_is_being_made(talks, signed_in, conn):
    talks.talk(talks.with_ada, "the kayak")
    conn.execute("DELETE FROM passage_sessions WHERE session_id IN (SELECT id FROM sessions WHERE chat_id = %s)", (talks.with_ben,))
    conn.commit()
    page = flat(signed_in().post("/search", data={"q": "kayak"}).text)
    assert "Only 38 of 50 messages are ready so far. See Status ." in page and "Searched all" not in page


def test_the_page_before_there_are_messages(conn, tmp_path, monkeypatch, real_sign_in):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "admin_password").write_text("a password of a test")
    page = client(conn).get("/search").text
    assert "No messages have come in yet. Import chats" in flat(page) and "searchbox" not in page


def test_who_is_kept_out_is_not_among_the_people_and_not_a_hint(talks, signed_in, conn):
    c = signed_in()
    assert "Ada Example" in c.get("/search").text
    people_actions.act(conn, "exclude", [talks.ada])
    conn.commit()
    si.build(conn)
    page = c.post("/search", data={"q": "hello", "person": str(talks.ada)}).text
    assert "Ada Example" not in page and "Left out: 1 chat and 1 person." in flat(page)
    assert "searchbox" not in c.get(f"/people/{talks.ada}").text


def test_what_was_typed_stays_out_of_addresses_logs_and_errors(talks, signed_in, monkeypatch, caplog):
    """Also when the search fails (#280)."""
    secret = "zanzibarian"
    talks.talk(talks.with_ada, f"the {secret} kayak")
    c = signed_in()
    caplog.set_level(logging.DEBUG)
    page = c.post("/search", data={"q": secret, "person": str(talks.ada)})
    assert secret in page.text and str(page.url).endswith("/search") and not page.history
    assert not [a for a in re.findall(r'(?:href|action|src|title|content)="([^"]*)"', page.text) if secret in a]
    assert secret not in re.search("<title>(.*?)</title>", page.text)[1]
    assert secret not in c.get("/search?q=hello").text and "Ada" not in flat(c.get("/search?q=hello").text).split("Anyone")[0]  # an address with words searches nothing
    assert not c.post("/search", data={"q": "?!"}).history

    def broken(*a, **kw):
        a[1].execute("SELECT 1 / (SELECT count(*) FROM passages WHERE words @@ %s::tsquery AND false)", (secret,))
    monkeypatch.setattr(search, "_compared", broken)
    with pytest.raises(psycopg.errors.DivisionByZero) as failed:  # which the server logs
        c.post("/search", data={"q": secret})
    said = "".join(traceback.format_exception(failed.value)) + "\n".join(logging.Formatter().format(r) for r in caplog.records)
    assert "division by zero" in said and secret not in said


def test_without_a_word_the_page_says_what_to_do(signed_in):
    page = signed_in().post("/search", data={"q": "?! …"})
    assert page.status_code == 422 and "Type at least one word or number." in page.text and 'value="?! …"' in page.text


def test_a_read_only_account_can_search(talks, signed_in):
    mid, = talks.talk(talks.with_ada, "the kayak")
    page = signed_in("user").post("/search", data={"q": "kayak"})
    assert page.status_code == 200 and "<mark>kayak</mark>" in page.text and "Read the conversation" in page.text
    assert "/follow-ups/new" not in page.text  # which it can't write


def test_who_is_not_signed_in_can_not(signed_in):
    c = signed_in()
    c.cookies.clear()
    page = c.post("/search", data={"q": "hello"})
    assert "searchbox" not in page.text and str(page.url) == "http://127.0.0.1/sign-in"


@pytest.mark.no_model
def test_without_a_language_model(talks, signed_in):
    talks.talk(talks.with_ada, "the kayak")
    page = flat(signed_in().post("/search", data={"q": "kayak"}).text)
    assert "Ada Example" in page and page.count("model") == 1 and page.endswith("Add a search model to find close meanings too.")


def test_the_box_on_the_overview_and_on_a_persons_page(talks, signed_in):
    c = signed_in()
    assert 'action="/search"' in c.get("/").text and 'name="person"' not in c.get("/").text
    page = c.get(f"/people/{talks.ada}").text
    assert f'<input type="hidden" name="person" value="{talks.ada}">' in page and "Search your messages, starting with Ada Example" in page
    assert 'href="/search"' in c.get("/people").text


def test_a_follow_up_from_a_phrase_that_was_found(talks, signed_in, conn):
    talks.talk(talks.with_ada, "hello", "I will send the red folder", "bye")
    c = signed_in()
    page = c.post("/search", data={"q": '"the red folder"'}).text
    form = c.get(re.search(r'href="(/follow-ups/new\?message=(\d+))"', page)[1])
    assert "I will send the red folder" in form.text
    mid = re.search(r'message=(\d+)', page)[1]
    c.post("/follow-ups/new", data={"message": mid, "text": "Ask for the folder"}, headers={"origin": "http://127.0.0.1"})
    assert conn.execute("SELECT count(*) FROM follow_ups WHERE person_id = %s", (talks.ada,)).fetchone()[0] == 1


def test_the_demo_can_be_searched(seeded, conn, monkeypatch, tmp_path):
    """It has no worker and no model, and its index comes with its data."""
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    assert not si.due(conn)
    covered = search.covered(conn)
    assert covered.ready == covered.messages > 12_000 and not covered.coming
    assert [c.who for c in search.find(search.PAGE, conn, "noodles on the floor")["others"].conversations] == ["Mei Ling Tan"]


def test_a_demo_from_before_the_index_makes_it_at_its_start(seeded, conn, monkeypatch):
    from tealeaves import __main__ as cli, keys
    conn.execute("TRUNCATE passages, passage_vectors, passage_sessions, search_words, search_words_due CASCADE")
    conn.commit()
    monkeypatch.setattr(keys, "main", lambda *a, **kw: 0)
    cli.cmd_demo(None)
    assert si.due(conn)  # a server's own, which its worker makes
    conn.rollback()
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    cli.cmd_demo(None)
    assert not si.due(conn)
