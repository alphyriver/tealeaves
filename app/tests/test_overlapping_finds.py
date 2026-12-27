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


@pytest.mark.parametrize("text,known,found,out", [
    ("met Zorbina Quellmark today", "Zorbina", "Zorbina Quellmark", "met Person_001 today"),
    ("met zorbina quellmark today", "zorbina", "zorbina quellmark", "met Person_001 today"),
    ("with Dr Quellmark, then", "Quellmark", "Dr Quellmark", "with Person_001, then"),
    ("ask old zorbina quellmark-lee.", "zorbina", "old zorbina quellmark-lee", "ask Person_001."),
    ("昨天和陈小明明吃饭", "小明", "陈小明明", "昨天和Person_001吃饭"),
    ("Zorbina\nKit Moe: hi", "Zorbina", "Zorbina\nKit Moe", "Person_001\nPerson_007: hi"),    # never over a line's end
    ("Zorbina (Quellmark) hi", "Zorbina", "Zorbina (", "Person_001 (Quellmark) hi"),           # no word is left over
], ids=["inside", "lower case", "at the end", "both sides", "Chinese", "two lines", "no words over"])
def test_a_known_part_of_a_longer_find(text, known, found, out):
    assert _apply(text, (known, "person", "Person_001", "known"), (found, "person", "Person_007", "name_model")) == out


@pytest.mark.parametrize("text,first,second,out", [
    ("Zorbina Quellmark Street", "Zorbina Quellmark", "Quellmark Street", "Person_007 Place_002"),
    ("near zorbina quellmark street", "zorbina quellmark", "quellmark street", "near Person_007 Place_002"),
    ("去陈小明路口", "陈小明", "小明路", "去Person_007Place_002口"),
])
def test_an_overlap_on_one_side_of_another_kind(text, first, second, out):
    assert _apply(text, (first, "person", "Person_007", "name_model"), (second, "place", "Place_002", "presidio")) == out


def test_an_overlap_on_one_side_of_the_same_kind():
    assert _apply("saw zorbina quellmark lee", ("zorbina quellmark", "person", "Person_007", "name_model"),
                  ("quellmark lee", "person", "Person_008", "presidio")) == "saw Person_007"


@pytest.mark.parametrize("change", [str, str.lower])
def test_three_checks_at_once(change):
    text = change("Mail zor@example.com Zorbina Quellmark of Quellmark Lane")
    assert _apply(text, (change("zor@example.com"), "email", "[EMAIL]", "regex"), (change("Zorbina"), "person", "Person_001", "known"),
                  (change("zor@example.com Zorbina Quellmark"), "person", "Person_007", "name_model"),
                  (change("Zorbina Quellmark of Quellmark Lane"), "place", "Place_002", "presidio")) == \
        change("Mail ") + "[EMAIL] Person_001 Place_002"


def test_two_people_in_one_find_stay_two():
    text = "Ana van Ben came"
    assert _apply(text, ("Ana", "person", "Person_001", "known"), ("Ben", "person", "Person_002", "known"),
                  ("Ana van Ben", "person", "Person_007", "presidio")) == "Person_001 Person_002 came"


@needs_db
@pytest.mark.parametrize("name,full", [("Zorbina", "Zorbina Quellmark"), ("zorbina", "zorbina quellmark"), ("小明", "陈小明")])
def test_a_known_person_keeps_their_stand_in_each_time(conn, name, full):
    """The full name is saved as a find the first time, and the person is still the known one the next."""
    from tealeaves import config as cfg
    keyring = an.Keyring(Fernet.generate_key().decode())
    conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (name.title(),))

    class Finds:
        def find(self, texts):
            return [[(m.start(), m.end(), 0.9) for m in re.finditer(full, t)] for t in texts]
    for detector in (Finds(), Finds(), None):
        a = an.Anonymiser(conn, cfg.Config.load(conn), keyring=keyring, name_detector=detector)
        assert a.clean_text(f"和{full}吃饭" if full[0] > "z" else f"met {full} today", False)[0] in (
            "和Person_001吃饭", "met Person_001 today")
