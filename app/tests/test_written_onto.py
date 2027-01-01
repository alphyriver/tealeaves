"""What is written right onto a number or a name (#567), a find that takes in a stand-in (#525), and what is left of a place's
name beside a person (#511). Made-up names only. Needs DATABASE_URL (see conftest.py)."""
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_beside_other_scripts import _person  # noqa: E402
from test_check_jobs import keys  # noqa: E402, F401 - a fixture
from test_labels import _anon, _out  # noqa: E402

from tealeaves.privacy import anonymiser as an  # noqa: E402

CHECKS = ["presidio", "model", "sweep"]


@pytest.fixture()
def finds(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """An anonymiser in which only this check finds something, and only these words, with the patterns of Singapore on."""
    def make(check, *words):
        a = _anon(conn, monkeypatch, **{**dict.fromkeys(CHECKS, ()), check: words})
        a.loc = an.locale(("sg",))
        return a
    return make


def _saved(conn):
    return conn.execute("SELECT count(*) FROM pseudonyms WHERE source <> 'town'").fetchone()[0]


# ---------- letters on a number ----------

@pytest.mark.parametrize("around", ["{}", "ring {} now", "打{}给我", "({}, ok)", "{}.", "a\n{}\nb"])
@pytest.mark.parametrize("value,out", [
    ("hp91234567", "hp[PHONE]"), ("call91234567", "call[PHONE]"), ("hp6591234567", "hp[PHONE]"), ("hp+6591234567", "hp[PHONE]"),
    ("hp9123 4567", "hp[PHONE]"), ("hp9123-4567", "hp[PHONE]"), ("Tel:91234567", "Tel:[PHONE]"), ("TEL 91234567", "TEL [PHONE]"),
    ("ab91234567", "ab[PHONE]"), ("91234567hp", "[PHONE]hp"), ("6591234567ok", "[PHONE]ok"), ("hp91234567ok", "hp[PHONE]ok"),
    ("sg560123", "[POSTCODE]"), ("SG560123", "[POSTCODE]"), ("Sg 560123", "[POSTCODE]"),
])
def test_a_number_with_letters_on_it(finds, around, value, out):
    assert finds("model").clean_text(around.format(value), False)[0] == around.format(out)


@pytest.mark.parametrize("text", [
    "10min", "B2", "covid19", "bus560123", "order560123", "sgx560123", "xsg560123", "hp1234567", "hp912345678", "hp_91234567", "hp191234567",
    "hp12345678", "hp9123", "x6512345678", "91234567_1", "2026hp", "ver9.1.2345", "sg5601234",
])
def test_codes_and_words_with_digits_stay(finds, text):
    a = finds("model")
    for form in (text, f"the {text} ok", f"打{text}给我"):
        assert a.clean_text(form, False)[0] == form


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("caps", [False, True])
@pytest.mark.parametrize("text", ["Vex91234567", "ring vex91234567 now", "91234567vex", "hp6591234567Vex, ok", "打Vex91234567", "Quorlen91234567"])
def test_a_known_name_on_a_number(conn, finds, check, caps, text):
    _person(conn, "Vex Quorlen")
    a = finds(check, "lunch")
    vex = an.TOKEN_RE.search(a.clean_text("Quorlen", False)[0]).group(0)
    for t in (text, f"lunch, {text}"):
        out = a.clean_text(t, True, caps)[0]
        assert vex in out and "[PHONE]" in out and not {"vex", "quorlen"} & set(an.re.findall("[a-z]+", out.lower())), out
        assert not a.known_left(out)


# ---------- a digit beside a find ----------

@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("text,find,out", [
    ("quorlen3", "quorlen", "{} 3"), ("met quorlen3 today", "quorlen", "met {} 3 today"), ("met 3quorlen today", "quorlen", "met 3 {} today"),
    ("找quorlen3吃饭", "quorlen", "找{} 3吃饭"), ("Quorlen Vix2, ok", "Quorlen Vix", "{} 2, ok"),
])
def test_a_find_beside_a_digit_goes_and_is_saved(conn, finds, check, text, find, out):
    cleaned = finds(check, find).clean_text(text, True)[0]
    tok = an.TOKEN_RE.search(cleaned).group(0)
    assert cleaned == out.format(tok)
    assert finds("model").clean_text(f"{find.lower()}, {text}", False)[0] == f"{tok}, {cleaned}"  # found again without the check


@pytest.mark.parametrize("check", ["presidio", "model"])
def test_a_postal_code_on_a_find_goes_too(conn, finds, check):
    assert an.re.fullmatch(r"at Person_\d{3} \[POSTCODE\] now", finds(check, "quorlen").clean_text("at quorlen560123 now", True)[0])


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("text,find", [
    ("about 10min left", "min"), ("gate B2 now", "B"), ("the vex3 one", "vex"),      # as short as a unit
    ("haven't", "have"), ("quorlenish talk", "quorlen"), ("a quorlen3x1", "quorlen3x"),  # a piece of a longer word, or of a code
    ("call3 now", "call"), ("japan3 then", "japan"),                                   # refused without the digit too
])
def test_a_find_that_is_a_piece_stays(conn, finds, check, text, find):
    assert finds(check, find).clean_text(text, True)[0] == text and _saved(conn) == 0


# ---------- a find that takes in a stand-in ----------

@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("text,find,out", [
    ("Person_901 Quellmark", "Person_901 Quellmark", "Person_901 [NAME]"),
    ("saw Quellmark and Person_901", "Quellmark and Person_901", "saw [NAME] and Person_901"),
    ("met Person_901", "met Person_901", "met Person_901"), ("the Person_901 call", "the Person_901 call", "the Person_901 call"),
    ("uncle Person_901 came", "uncle Person_901", "[NAME] Person_901 came"),
    ("ask Zorb Person_901 Quellmark", "Zorb Person_901 Quellmark", "ask [NAME] Person_901 [NAME]"),
    ("Person_901 Quellmark Person_902", "Person_901 Quellmark Person_902", "Person_901 [NAME] Person_902"),
    ("去Person_901小明家", "Person_901小明", "去Person_901 [NAME]家"),
    ("Japan Person_901", "Japan Person_901", "Japan Person_901"), ("with the Quellmark of Person_901", "with the Quellmark of Person_901", "with the [NAME] Person_901"),
    ("Hugo Tan and May Person_901", "Hugo Tan and May Person_901", "[NAME] Person_901"),  # a name that is also a word goes
])
def test_the_words_beside_a_stand_in_go_and_are_not_saved(conn, finds, check, text, find, out):
    assert finds(check, find).clean_text(text, True)[0] == out and _saved(conn) == 0


@pytest.mark.parametrize("check", CHECKS)
def test_a_transcript_keeps_its_lines(finds, check):
    text = "[Day 3 Sun 18:00] Person_901: hi Quellmark\n[Day 3 Sun 18:01] Self: met Person_902 Vexlie"
    out = finds(check, "Person_901: hi Quellmark", "Person_902 Vexlie").clean_text(text, True)[0]
    assert an.structure_kept(text, out) and "Vexlie" not in out and "Quellmark" not in out


# ---------- a place's name beside a person ----------

@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("text", ["near Quellmark Street now", "near quellmark street now", "in Vex Quellmark Gardens"])
def test_what_is_left_of_a_place_is_put_back_once(conn, finds, check, text):
    """The stand-in of the place is for its whole name, so it can't be for the rest of it."""
    _person(conn, "Hugo Quellmark")
    a = finds(check, *(w for w in ("Quellmark Street", "quellmark street", "Vex Quellmark Gardens") if w in text))
    out = a.pseudonymise(text, "local:test", sweep=True, caps=True, numbered=True)
    assert "uellmark" not in out.payload and "Place_" not in out.payload
    assert a.detokenise(out.put_back(out.payload)).replace("Hugo Quellmark", "Quellmark").lower() == text.lower()
    if check != "sweep":  # it reads "Person_001 Street", in which there is nothing left to find
        assert not {"street", "gardens"} & set(_out(a, text).lower().split())
