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
    ("met Zorbina Quellmark today", "Zorbina", "Zorbina Quellmark", "met Person_001 [NAME] today"),
    ("met zorbina quellmark today", "zorbina", "zorbina quellmark", "met Person_001 [NAME] today"),
    ("with Hugo Quellmark, then", "Quellmark", "Hugo Quellmark", "with [NAME] Person_001, then"),
    ("ask old zorbina quellmark-lee.", "zorbina", "old zorbina quellmark-lee", "ask [NAME] Person_001 [NAME]."),
    ("昨天和陈小明明吃饭", "小明", "陈小明明", "昨天和[NAME] Person_001 [NAME]吃饭"),
    # never over a line's end; no word is left over; an owner's 's and an "and" stay
    ("Zorbina\nKit Moe: hi", "Zorbina", "Zorbina\nKit Moe", "Person_001\n[NAME]: hi"),
    ("Zorbina (Quellmark) hi", "Zorbina", "Zorbina (", "Person_001 (Quellmark) hi"),
    ("Zorbina's sister", "Zorbina", "Zorbina's", "Person_001's sister"),
    ("saw Zorbina and Kit", "Zorbina", "Zorbina and Kit", "saw Person_001 and [NAME]"),
    ("Zorbina Quellmark's sister", "Zorbina", "Zorbina Quellmark's", "Person_001 [NAME]'s sister"),
    ("Zorbina'll come", "Zorbina", "Zorbina'll", "Person_001'll come"),
    ("ZORBINA'S here", "ZORBINA", "ZORBINA'S", "Person_001'S here"),
    ("zorbina an came", "zorbina", "zorbina an", "Person_001 [NAME] came"),     # a surname too, and it was found
    ("zorbina in japan now", "zorbina", "zorbina in japan", "Person_001 in [NAME] now"),
    ("zorbina o'quell now", "zorbina", "zorbina o'quell", "Person_001 [NAME] now"),
    ("saw Kit and Zorbina", "Zorbina", "Kit and Zorbina", "saw [NAME] and Person_001"),
    ("Zorbina 'Jo' Quellmark", "Zorbina", "Zorbina 'Jo' Quellmark", "Person_001 '[NAME]"),
    ("Zorbina ‘Al’", "Zorbina", "Zorbina ‘Al’", "Person_001 ‘[NAME]’"),
    ("Zorbina 'D' came", "Zorbina", "Zorbina 'D'", "Person_001 '[NAME]' came"),
], ids=["inside", "lower case", "at the end", "both sides", "Chinese", "two lines", "no words over", "'s", "and", "surname's",
        "'ll", "'S", "a short surname", "in", "o'", "and before", "in quotes", "in curly quotes", "one letter in quotes"])
def test_a_known_part_of_a_longer_find(text, known, found, out):
    assert _apply(text, (known, "person", "Person_001", "known"), (found, "person", "Person_007", "name_model")) == out


@pytest.mark.parametrize("text,first,second,out", [
    ("Zorbina Quellmark Street", "Zorbina Quellmark", "Quellmark Street", "Person_007 [NAME]"),
    ("near zorbina quellmark street", "zorbina quellmark", "quellmark street", "near Person_007 [NAME]"),
    ("去陈小明路口", "陈小明", "小明路", "去Person_007 [NAME]口"),
])
def test_an_overlap_on_one_side_of_another_kind(text, first, second, out):
    """The place's own stand-in is for its whole name, and would be put back as that (#511)."""
    assert _apply(text, (first, "person", "Person_007", "name_model"), (second, "place", "Place_002", "presidio")) == out


def test_an_overlap_on_one_side_of_the_same_kind():
    assert _apply("saw zorbina quellmark lee", ("zorbina quellmark", "person", "Person_007", "name_model"),
                  ("quellmark lee", "person", "Person_008", "presidio")) == "saw Person_007 [NAME]"


@pytest.mark.parametrize("change", [str, str.lower])
def test_three_checks_at_once(change):
    text = change("Mail zor@example.com Zorbina Quellmark of Quellmark Lane")
    assert _apply(text, (change("zor@example.com"), "email", "[EMAIL]", "regex"), (change("Zorbina"), "person", "Person_001", "known"),
                  (change("zor@example.com Zorbina Quellmark"), "person", "Person_007", "name_model"),
                  (change("Zorbina Quellmark of Quellmark Lane"), "place", "Place_002", "presidio")) == \
        change("Mail ") + "[EMAIL] Person_001 [NAME]"


def test_two_people_in_one_find_stay_two():
    assert _apply("Ana van Ben came", ("Ana", "person", "Person_001", "known"), ("Ben", "person", "Person_002", "known"),
                  ("Ana van Ben", "person", "Person_007", "presidio")) == "Person_001 [NAME] Person_002 came"


def test_a_surname_that_anyone_could_have_gives_way_to_a_full_name():
    assert _apply("met Jun Tan", ("Tan", "person", "[NAME]", "known"), ("Jun Tan", "person", "Person_009", "presidio")) == \
        "met Person_009"


@pytest.mark.parametrize("text,out", [
    ("去小明Person_002家", "去Person_001 Person_002家"), ("去Person_002小明家", "去Person_002 Person_001家"),
    ("Person_002, 小明家", "Person_002, Person_001家"), ("小明家", "Person_001家"), ("去小明Name_004家", "去Person_001 Name_004家"),
    ("去Self小明家", "去Self Person_001家")])
def test_stand_ins_side_by_side_stay_two(text, out):
    """One of them can be from an earlier pass."""
    assert _apply(text, ("小明", "person", "Person_001", "known")) == out


def _anon(conn, *full, detector=True):
    from tealeaves import config as cfg

    class Finds:
        def find(self, texts):
            return [[(m.start(), m.end(), 0.9) for f in full for m in re.finditer(re.escape(f), t)] for t in texts]
    return an.Anonymiser(conn, cfg.Config.load(conn), keyring=KEYS, name_detector=Finds() if detector else None)


KEYS = an.Keyring(Fernet.generate_key().decode())


@needs_db
@pytest.mark.parametrize("name,full", [("Zorbina", "Zorbina Quellmark"), ("Zorbina", "zorbina quellmark"), ("小明", "陈小明")])
def test_a_known_person_keeps_their_stand_in(conn, name, full):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    a = _anon(conn, full)
    out = a.clean_text(f"met {full} today", False)[0]
    assert a.person_token(pid) in out and "[NAME]" in out and not re.search("(?i)zorb|quell|[陈小明]", out)


@needs_db
def test_the_rest_of_a_name_is_replaced_wherever_it_is(conn):
    """The words beside a known name go by the rules of the capitalised words: numbered for an outside model, and
    replaced in lower case too, also where no check found them."""
    conn.execute("INSERT INTO persons (display_name) VALUES ('Zorbina')")
    a = _anon(conn, "Zorbina Quellmark")
    texts = ["met Zorbina Quellmark", "quellmark is late"]
    words: dict[str, str] = {}
    out = a._clean_all(texts, False, True, set(), numbered=words)
    assert out[texts[0]][1].endswith(" [NAME_1]") and out[texts[1]][1] == "[NAME_1] is late" and words == {"[NAME_1]": "Quellmark"}
    conn.execute("DELETE FROM pseudonyms WHERE source = 'name_model'")
    a = _anon(conn, "Zorbina Quellmark")
    out = a._clean_all(texts, False, True, set())
    assert out[texts[0]][1].endswith(" [NAME]") and out[texts[1]][1] == "[NAME] is late"


@needs_db
def test_two_contacts_whose_names_overlap_both_stay(conn):
    ids = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()[0]
           for n in ("Mei Ling Tann", "Ling Tann Hockk")]
    a = _anon(conn, detector=False)
    first, second = map(a.person_token, ids)
    assert a.clean_text("Mei Ling Tann Hockk", False)[0] == f"{first} {second}"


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


@needs_db
def test_an_everyday_word_in_a_loose_find_stays_elsewhere(conn):
    conn.execute("INSERT INTO persons (display_name) VALUES ('Zorbina')")
    a = _anon(conn, "zorbina omg", "zorbina monday", "zorbina grandma", "zorbina quellmark")
    texts = ["zorbina omg", "zorbina monday", "zorbina grandma", "zorbina quellmark", "About Grandma", "omg quellmark, see grandma on monday"]
    out = a._clean_all(texts, False, True, set(), own={"About Grandma": frozenset({"Grandma"})})
    assert out["About Grandma"][1] == "About Grandma"
    assert out[texts[-1]][1] == "omg [NAME], see grandma on monday"


@needs_db
def test_your_own_model_reading_stand_ins_gets_the_word_back(conn):
    from tealeaves import config as cfg
    from tealeaves.analysis import llm_jobs
    conn.execute("INSERT INTO persons (display_name) VALUES ('Zorbina')")
    cfg.set_state(conn, "me_person_id", conn.execute(
        "INSERT INTO persons (display_name) VALUES ('Moe') RETURNING id").fetchone()[0])
    said = []

    class Reader:
        local_alias, slow = "local-reader", []

        def complete_json(self, job_type, messages, *a, **k):
            said.append(messages[1]["content"])
            return {"summary": messages[1]["content"]}
    cfg.set_ui_setting(conn, "analysis.own_model_reads", "stand_ins")
    ctx = llm_jobs.Ctx(conn, cfg.Config.load(conn), Reader(), None)
    ctx._anon = _anon(conn, "Zorbina Quellmark")
    res, _route, _model = ctx.run("session_summary", "Sum it up.", "met Zorbina Quellmark", [])
    assert re.fullmatch(r"met Person_\d{3} \[NAME_1\]", said[0]) and res == {"summary": "met Zorbina Quellmark"}
