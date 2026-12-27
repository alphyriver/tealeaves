"""Finds that overlap (#455): every word that any check found is replaced, and a known person keeps their stand-in.
Made-up names only. Needs DATABASE_URL (see conftest.py)."""
import os
import re

import pytest
from cryptography.fernet import Fernet

from tealeaves.privacy import anonymiser as an

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _apply(text: str, *finds) -> str:
    """finds: (words, kind, stand-in, which check)."""
    return an.Anonymiser._apply(text, [(text.index(w), text.index(w) + len(w), kind, rep, src)
                                       for w, kind, rep, src in finds])[0]


ONE_NAME, PART = "known_alone", "known"   # a contact saved under one name, and a part of a longer one


@pytest.mark.parametrize("text,known,found,alone,part", [
    ("met Zorbina Quellmark today", "Zorbina", "Zorbina Quellmark", "met Person_001 today", "met Person_001 [NAME] today"),
    ("met zorbina quellmark today", "zorbina", "zorbina quellmark", "met Person_001 today", "met Person_001 [NAME] today"),
    ("with Hugo Quellmark, then", "Quellmark", "Hugo Quellmark", "with Person_001, then", "with [NAME] Person_001, then"),
    ("ask old zorbina quellmark-lee.", "zorbina", "old zorbina quellmark-lee", "ask Person_001.",
     "ask [NAME] Person_001 [NAME]."),
    ("昨天和陈小明明吃饭", "小明", "陈小明明", "昨天和Person_001吃饭", "昨天和[NAME] Person_001 [NAME]吃饭"),
    # never over a line's end; no word is left over; and an owner's 's stays
    ("Zorbina\nKit Moe: hi", "Zorbina", "Zorbina\nKit Moe", "Person_001\n[NAME]: hi", "Person_001\n[NAME]: hi"),
    ("Zorbina (Quellmark) hi", "Zorbina", "Zorbina (", "Person_001 (Quellmark) hi", "Person_001 (Quellmark) hi"),
    ("Zorbina's sister", "Zorbina", "Zorbina's", "Person_001's sister", "Person_001's sister"),
], ids=["inside", "lower case", "at the end", "both sides", "Chinese", "two lines", "no words over", "'s"])
def test_a_known_part_of_a_longer_find(text, known, found, alone, part):
    """Someone with one name is that person, whatever their surname. Beside a part of a longer name it could be another."""
    for source, out in ((ONE_NAME, alone), (PART, part)):
        assert _apply(text, (known, "person", "Person_001", source), (found, "person", "Person_007", "name_model")) == out


@pytest.mark.parametrize("text,first,second,out", [
    ("Zorbina Quellmark Street", "Zorbina Quellmark", "Quellmark Street", "Person_007 Place_002"),
    ("near zorbina quellmark street", "zorbina quellmark", "quellmark street", "near Person_007 Place_002"),
    ("去陈小明路口", "陈小明", "小明路", "去Person_007 Place_002口"),
])
def test_an_overlap_on_one_side_of_another_kind(text, first, second, out):
    assert _apply(text, (first, "person", "Person_007", "name_model"), (second, "place", "Place_002", "presidio")) == out


def test_an_overlap_on_one_side_of_the_same_kind():
    assert _apply("saw zorbina quellmark lee", ("zorbina quellmark", "person", "Person_007", "name_model"),
                  ("quellmark lee", "person", "Person_008", "presidio")) == "saw Person_007 [NAME]"


@pytest.mark.parametrize("change", [str, str.lower])
def test_three_checks_at_once(change):
    text = change("Mail zor@example.com Zorbina Quellmark of Quellmark Lane")
    assert _apply(text, (change("zor@example.com"), "email", "[EMAIL]", "regex"), (change("Zorbina"), "person", "Person_001", PART),
                  (change("zor@example.com Zorbina Quellmark"), "person", "Person_007", "name_model"),
                  (change("Zorbina Quellmark of Quellmark Lane"), "place", "Place_002", "presidio")) == \
        change("Mail ") + "[EMAIL] Person_001 Place_002"


def test_two_people_in_one_find_stay_two():
    assert _apply("Ana van Ben came", ("Ana", "person", "Person_001", PART), ("Ben", "person", "Person_002", PART),
                  ("Ana van Ben", "person", "Person_007", "presidio")) == "Person_001 [NAME] Person_002 came"


def test_a_surname_that_anyone_could_have_gives_way_to_a_full_name():
    assert _apply("met Jun Tan", ("Tan", "person", "[NAME]", "known"), ("Jun Tan", "person", "Person_009", "presidio")) == \
        "met Person_009"


@pytest.mark.parametrize("text,out", [
    ("去小明Person_002家", "去Person_001 Person_002家"), ("去Person_002小明家", "去Person_002 Person_001家"),
    ("Person_002, 小明家", "Person_002, Person_001家"), ("小明家", "Person_001家")])
def test_stand_ins_side_by_side_stay_two(text, out):
    """One of them can be from an earlier pass."""
    assert _apply(text, ("小明", "person", "Person_001", "known")) == out


def _anon(conn, *full, kind="person", detector=True):
    from tealeaves import config as cfg

    class Finds:
        def find(self, texts):
            return [[(m.start(), m.end(), 0.9) for f in full for m in re.finditer(re.escape(f), t)] for t in texts]
    return an.Anonymiser(conn, cfg.Config.load(conn), keyring=KEYS, name_detector=Finds() if detector else None)


KEYS = an.Keyring(Fernet.generate_key().decode())


@needs_db
@pytest.mark.parametrize("name,full", [("Zorbina", "Zorbina Quellmark"), ("Zorbina", "zorbina quellmark"), ("小明", "陈小明")])
def test_a_known_person_keeps_their_stand_in_each_time(conn, name, full):
    """The full name is saved as a find the first time, and the person is still the known one the next."""
    conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (name,))
    for detector in (True, True, False):
        assert _anon(conn, full, detector=detector).clean_text(f"和 {full} 吃饭", False)[0] == "和 Person_001 吃饭"


@needs_db
def test_a_relative_isnt_taken_for_the_contact(conn):
    """Once found, someone who shares a part of a contact's name has a stand-in of their own."""
    conn.execute("INSERT INTO persons (display_name) VALUES ('Zorbina Quellmark')")
    text = "met Hugo Quellmark today"
    assert _anon(conn, "Hugo Quellmark").clean_text(text, False)[0] == "met [NAME] Person_001 today"
    own = _anon(conn, detector=False).clean_text(text, False)[0]
    assert re.fullmatch(r"met Person_00[2-9] today", own)


@needs_db
def test_a_saved_place_is_still_a_place(conn):
    a = _anon(conn, "Zorbina Quellmark")
    place = a.token_for("place", "Quellmark Street", "presidio")
    out = a.clean_text("saw Zorbina Quellmark Street", False)[0]
    assert out.endswith(place) and re.fullmatch(r"saw Person_\d{3} Place_\d{3}", out)
